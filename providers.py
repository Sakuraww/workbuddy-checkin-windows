#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""平台适配层：把「查状态 / 签到 / 续期」按平台拆开。

新增平台只要实现一个 provider 并注册到 PROVIDERS，checkin.py 与界面都不用改。

约定（三个方法都返回 dict，不抛异常给上层）：
  status(account, base_url) -> {"active","checked","streak","credit","bonus",
                                "token_expired","error"}
  checkin(account, base_url) -> {"ok","already","token_expired","credit","streak",
                                 "bonus","detail","error"}
  refresh(account, base_url) -> bool   # 成功时直接把新令牌写回 account
可选 expiry(account, base_url) -> {"at":"YYYY-MM-DD","credits":float,"count":int}
  # 只有能查积分包明细的平台实现：最近一批要过期的积分（哪天、多少分）。
可选 keepalive(account, base_url, config) -> dict
  # 只有国际版实现：当天发一次免费模型对话；checkin.py 会为它单独编排，
  # 即使签到已完成/活动未开，每天也要跑一次。
"""

from __future__ import annotations

import json
import os
import platform as _platform
import sys
import urllib.error
import urllib.request
import uuid
from datetime import datetime

WORKBUDDY = "workbuddy"
WORKBUDDY_INTL = "workbuddy_intl"
TRAE = "trae"

class NoRedirect(urllib.request.HTTPRedirectHandler):
    """不跟随 3xx：官方网关对失效令牌会先重定向，原样返回更好判断。"""
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


# 默认强制直连，避免系统代理污染；企业代理环境可设 WB_USE_SYSTEM_PROXY=1
_handlers = ([] if os.environ.get("WB_USE_SYSTEM_PROXY") == "1"
             else [urllib.request.ProxyHandler({})])
_handlers.append(NoRedirect())
OPENER = urllib.request.build_opener(*_handlers)

# 原版写死了 macOS UA；Windows 版按系统给出对应的浏览器标识
MAC_UA = ("Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
          "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36")
WIN_UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
          "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36")
PLATFORM_UA = WIN_UA if sys.platform == "win32" else MAC_UA


def http_post(url: str, headers: dict, body: bytes = b"{}", timeout: int = 30):
    """返回 (status, text)。status=0 表示网络层失败。"""
    req = urllib.request.Request(url, data=body, headers=headers, method="POST")
    try:
        with OPENER.open(req, timeout=timeout) as resp:
            return resp.status, resp.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as exc:
        return exc.code, exc.read().decode("utf-8", "replace")
    except urllib.error.URLError as exc:
        return 0, "network: %s" % exc.reason
    except OSError as exc:
        return 0, "network: %s" % exc


def http_stream_ok(url: str, headers: dict, body: bytes, timeout: int = 60):
    """发起一次流式请求，只看 HTTP 状态就尽早断开，不把整段 SSE 读完。

    保活只需要上游记录「今天有过一次模型调用」；响应体是无限流，
    用 http_post 的 resp.read() 会一直等到生成结束，所以单独走这里。
    """
    req = urllib.request.Request(url, data=body, headers=headers, method="POST")
    try:
        with OPENER.open(req, timeout=timeout) as resp:
            status = resp.status
            try:
                resp.read(1)          # 等第一个字节，确认服务端真的开始产出
            except Exception:
                pass                  # 断开/超时都不影响「请求已被接受」
            return status, ""
    except urllib.error.HTTPError as exc:
        return exc.code, ""
    except urllib.error.URLError as exc:
        return 0, "network: %s" % exc.reason
    except OSError as exc:
        return 0, "network: %s" % exc


def as_bool(value, default=False):
    if value is None:
        return default
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return value != 0
    return str(value).strip().lower() in ("true", "1", "yes")


def as_int(value):
    if isinstance(value, bool) or value is None:
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def as_float(value):
    """积分字段有时是字符串（"434.31000133"），统一转成 float 并抹掉浮点噪声。"""
    if isinstance(value, bool) or value is None:
        return None
    try:
        return round(float(value), 2)
    except (TypeError, ValueError):
        return None


# ══════════════ 积分到期 ══════════════
def _parse_stamp(value):
    """到期时间有两种写法：毫秒时间戳（DeductionEndTime）或 "2026-11-30 23:59:59"。"""
    if value in (None, "", 0, "0"):
        return None
    text = str(value).strip()
    if text.isdigit():
        number = float(text)
        if number > 1e11:              # 毫秒 → 秒
            number /= 1000.0
        return number if number > 1e9 else None   # 明显无效的值直接丢掉
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%dT%H:%M:%S", "%Y-%m-%d"):
        try:
            return datetime.strptime(text, fmt).timestamp()
        except ValueError:
            continue
    return None


def _remain_of(package) -> float:
    """单个积分包还剩多少分（优先用带小数的精确字段）。"""
    for key in ("CycleCapacityRemainPrecise", "CycleCapacityRemain"):
        value = package.get(key)
        if value not in (None, ""):
            remain = as_float(value)
            if remain is not None:
                return remain
    return 0.0


def earliest_expiry(packages) -> dict | None:
    """从积分包明细里挑「最早到期的那一批」，返回 {"at","credits","count"}。

    一个积分包就是一批有独立到期时间的额度。界面上只需要回答两个问题：
    哪天最早过期、那天会过期多少分。所以按到期日聚合后只保留最早的一天。
    """
    by_day: dict[str, dict] = {}
    for item in packages or []:
        status = as_int(item.get("Status"))
        if status not in (0, None):        # 0=有效，3=已用完
            continue
        remain = _remain_of(item)
        if remain <= 0.005:
            continue
        stamps = [t for t in (_parse_stamp(item.get("DeductionEndTime")),
                              _parse_stamp(item.get("CycleEndTime"))) if t]
        if not stamps:
            continue
        # 套餐积分按月重置：CycleEndTime 才是真正「清零」的时刻，
        # 而 DeductionEndTime 可能被写成很远的兜底值，所以取两者更早的。
        day = datetime.fromtimestamp(min(stamps)).strftime("%Y-%m-%d")
        bucket = by_day.setdefault(day, {"credits": 0.0, "count": 0})
        bucket["credits"] += remain
        bucket["count"] += 1
    if not by_day:
        return None
    day = min(by_day)
    return {"at": day, "credits": round(by_day[day]["credits"], 2),
            "count": by_day[day]["count"]}


def fetch_packages(base_url: str, path: str, headers: dict, codes, timeout: int = 30):
    """按积分包 code 查明细（每个包带额度、到期时间）。失败返回空列表。

    这两个接口必须显式传 PackageCodes，而 code 只能从 resource-summary 里拿，
    所以调用方要先查 summary；任何一步失败都只是「没有到期信息」，不影响签到。
    """
    codes = [str(c) for c in (codes or []) if c]
    if not codes:
        return []
    body = json.dumps({"PageNumber": 1, "PageSize": 200,
                       "PackageCodes": codes}).encode("utf-8")
    status, text = http_post(base_url + path, headers, body, timeout)
    if status != 200:
        return []
    try:
        payload = json.loads(text)
    except ValueError:
        return []
    data = payload.get("data") or {}
    return data.get("Accounts") or []


# ══════════════════════ WorkBuddy ══════════════════════
class WorkBuddy:
    key = WORKBUDDY
    label = "WorkBuddy"
    bonus_label = "连签奖励"
    has_balance = True
    default_base = "https://www.codebuddy.cn"
    status_paths = ("/v2/billing/meter/checkin-activity-status",
                    "/v2/billing/meter/checkin-status")
    checkin_path = "/v2/billing/meter/daily-checkin"
    # 余额：注意国内版这个接口没有 /v2 前缀（带 /v2 会 404），已实测
    summary_path = "/billing/meter/get-user-resource-summary"
    # 积分包明细：每个包的剩余额度与到期时间，用来算「最早哪天过期多少分」
    free_packages_path = "/billing/meter/get-user-resource-free-packages"
    paid_packages_path = "/billing/meter/get-user-resource-paid-packages"
    refresh_path = "/v2/plugin/auth/token/refresh"
    already_code = 10001
    ua = PLATFORM_UA

    def _headers(self, account, bearer=None, omit_auth=False):
        headers = {"Accept": "application/json", "Content-Type": "application/json",
                   "User-Agent": self.ua}
        if not omit_auth:
            token = account.get("access_token") if bearer is None else bearer
            headers["Authorization"] = "Bearer " + str(token or "")
        if account.get("uid"):
            headers["X-User-Id"] = str(account["uid"])
        if account.get("enterprise_id"):
            headers["X-Enterprise-Id"] = str(account["enterprise_id"])
            headers["X-Tenant-Id"] = str(account["enterprise_id"])
        if account.get("domain"):
            headers["X-Domain"] = str(account["domain"])
        return headers

    def _post(self, path, account, base_url, bearer=None, omit_auth=False):
        status, text = http_post(base_url + path,
                                 self._headers(account, bearer, omit_auth))
        if status == 0:
            return {"ok": False, "error": text[:120], "http": 0}
        if status == 401:
            # 网关对失效令牌直接回 HTML 401，必须优先判断
            return {"ok": False, "token_expired": True, "error": "令牌已失效 (http=401)",
                    "http": status, "code": 401}
        if 300 <= status < 400:
            return {"ok": False, "http": status,
                    "error": "接口重定向(http=%d)，请把 base_url 改成 https://copilot.tencent.com" % status}
        try:
            body = json.loads(text)
        except ValueError:
            return {"ok": False, "error": "响应不是 JSON (http=%d)" % status, "http": status}

        code = body.get("code", -1)
        message = str(body.get("message") or body.get("msg") or "")[:120]
        if code == 401:
            return {"ok": False, "token_expired": True, "error": "令牌已失效",
                    "http": status, "code": code}
        if code == self.already_code:
            return {"ok": False, "already": True, "code": code,
                    "error": message or "今日已签到", "http": status}
        if status >= 400 or code != 0:
            return {"ok": False, "code": code, "http": status,
                    "error": message or "http=%d code=%s" % (status, code)}
        return {"ok": True, "code": code, "http": status, "data": body.get("data") or {}}

    def status(self, account, base_url):
        last = None
        for path in self.status_paths:
            result = self._post(path, account, base_url)
            if result["ok"]:
                data = result["data"]
                return {
                    "active": as_bool(data.get("active", data.get("Active")), True),
                    "checked": as_bool(data.get("today_checked_in", data.get("todayCheckedIn"))),
                    "streak": as_int(data.get("streak_days", data.get("streakDays"))) or 0,
                    "bonus": as_int(data.get("streak_bonus_credit", data.get("streakBonusCredit"))),
                    "credit": None,
                }, None
            last = result
            if result.get("token_expired"):
                break
        return None, last or {"error": "unknown"}

    def checkin(self, account, base_url):
        result = self._post(self.checkin_path, account, base_url)
        if result.get("token_expired"):
            return result
        if result.get("already"):
            return {"ok": False, "already": True, "error": result.get("error")}
        if not result["ok"]:
            return {"ok": False, "error": result.get("error", "unknown"), "token_expired": False}
        data = result["data"]
        return {
            "ok": True,
            "credit": as_int(data.get("credit", data.get("todayCredit"))),
            "streak": as_int(data.get("streak_days", data.get("streakDays"))),
            "bonus": True if (as_bool(data.get("is_streak_day", data.get("isStreakDay")))
                              or data.get("reward")) else False,
        }

    def balance(self, account, base_url):
        """当前剩余总积分（credits）。失败返回 None，绝不影响签到主流程。"""
        result = self._post(self.summary_path, account, base_url)
        if not result.get("ok"):
            return None
        return as_float((result["data"] or {}).get("TotalCredits"))

    def expiry(self, account, base_url):
        """最近一批要过期的积分：{"at": 日期, "credits": 分数, "count": 包数}。

        先查 summary 拿 PackageCodes，再分别查免费/付费积分包明细。
        两条链任一失败都只返回 None，不影响余额与签到。
        """
        result = self._post(self.summary_path, account, base_url)
        if not result.get("ok"):
            return None
        data = result["data"] or {}
        codes = [p.get("PackageCode") for p in data.get("Packages") or []]
        headers = self._headers(account)
        packages = []
        for path in (self.free_packages_path, self.paid_packages_path):
            packages.extend(fetch_packages(base_url, path, headers, codes))
        return earliest_expiry(packages)

    def refresh(self, account, base_url):
        value = account.get("refresh_token")
        if not value:
            return False
        # 续期不能带已过期的 AT：网关会在边缘直接 401
        for omit_auth in (False, True):
            result = self._post(self.refresh_path, account, base_url,
                                bearer=str(value), omit_auth=omit_auth)
            if result.get("token_expired"):
                continue
            if not result["ok"]:
                return False
            data = result["data"]
            new_access = data.get("accessToken") or data.get("access_token")
            if not new_access:
                continue
            account["access_token"] = new_access
            account["refresh_token"] = (data.get("refreshToken") or data.get("refresh_token")
                                        or value)
            if data.get("domain"):
                account["domain"] = data["domain"]
            return True
        return False


# ══════════════════ WorkBuddy AI 国际版 ══════════════════
class WorkBuddyIntl:
    """国际版（www.workbuddy.ai）签到 + 免费模型活跃保活。

    与国内版的区别（登录态互不通用，国内 token 在这里会 401）：
      · 账号是 Google / GitHub / X 授权，无手机号，短信登录不适用；
      · 状态接口没有 /v2 前缀，且只接受 POST；必须带 X-IDE-Type 等客户端头；
      · active=false / code 10001 表示「当前没有活动档期」，不是账号故障；
      · 每日 30（Free）/ 50（Pro）积分的活跃奖励，条件是当天有过一次模型调用，
        次日发放。所以「签到领取」和「保活对话」是两件事，保活每天都要跑一次，
        哪怕今天没有签到活动、或奖励已经领过。

    保活只调用配置里显式列出的 0.00x 限免模型，逐个试到第一个 HTTP 200 为止，
    **绝不自动降级到计费模型**。限免名单是官方活动、随时会变，请在客户端模型
    选择器里确认 0.00x 后更新 accounts.json 的 intl_keepalive_models。
    """
    key = WORKBUDDY_INTL
    label = "WorkBuddy AI"
    bonus_label = "连签奖励"
    has_balance = True
    default_base = "https://www.workbuddy.ai"
    status_path = "/billing/meter/checkin-activity-status"
    checkin_path = "/v2/billing/meter/daily-checkin"
    refresh_path = "/v2/plugin/auth/token/refresh"
    chat_path = "/v2/chat/completions"
    summary_path = "/billing/meter/get-user-resource-summary"
    free_packages_path = "/billing/meter/get-user-resource-free-packages"
    paid_packages_path = "/billing/meter/get-user-resource-paid-packages"
    client_version = "5.5.2"
    ua = "WorkBuddy/5.5.2 WorkBuddy AI/5.5.2 CLI/2.137.1"
    domain = "www.workbuddy.ai"
    default_models = ("deepseek-v4.1-flash", "hy3", "hy4-preview", "hy4-preview-f")
    default_message = "hello"
    no_activity_codes = (10001, 41000, 40901)
    auth_codes = (401, 40100)

    def _headers(self, account) -> dict:
        headers = {
            "Accept": "application/json",
            "Content-Type": "application/json",
            "Authorization": "Bearer " + str(account.get("access_token") or ""),
            "User-Agent": self.ua,
            "X-IDE-Type": "WorkBuddy",
            "X-IDE-Name": "WorkBuddy AI",
            "X-IDE-Version": self.client_version,
            "X-Product": "WorkBuddy AI",
            "X-Domain": self.domain,
        }
        if account.get("uid"):
            headers["X-User-Id"] = str(account["uid"])
        return headers

    def _post(self, path, account, base_url, headers=None, body=b"{}"):
        status, text = http_post(base_url + path, headers or self._headers(account), body)
        if status == 0:
            return {"ok": False, "error": text[:120], "http": 0}
        if status == 401:
            return {"ok": False, "token_expired": True, "http": status,
                    "error": "令牌已失效 (http=401)", "code": 401}
        if 300 <= status < 400:
            return {"ok": False, "http": status,
                    "error": "接口重定向(http=%d)，请检查 base_url" % status}
        try:
            payload = json.loads(text)
        except ValueError:
            return {"ok": False, "error": "响应不是 JSON (http=%d)" % status, "http": status}
        code = payload.get("code", -1)
        message = str(payload.get("msg") or payload.get("message") or "")[:120]
        if code in self.auth_codes:
            return {"ok": False, "token_expired": True, "code": code, "http": status,
                    "error": message or "令牌已失效"}
        if status >= 400 or code != 0:
            return {"ok": False, "code": code, "http": status,
                    "error": message or "http=%d code=%s" % (status, code)}
        return {"ok": True, "code": code, "http": status,
                "data": payload.get("data") or {}}

    def status(self, account, base_url):
        result = self._post(self.status_path, account, base_url)
        if not result["ok"]:
            return None, result
        data = result["data"]
        return {
            "active": as_bool(data.get("active")),
            "checked": as_bool(data.get("today_checked_in", data.get("todayCheckedIn"))),
            "streak": as_int(data.get("streak_days", data.get("streakDays"))) or 0,
            "credit": None,          # 无活动档期时 daily_credit 只是展示值，别当成已到账
            "bonus": None,
        }, None

    def checkin(self, account, base_url):
        result = self._post(self.checkin_path, account, base_url)
        if result.get("token_expired"):
            return result
        if result.get("code") in self.no_activity_codes:
            return {"ok": False, "already": True, "no_activity": True,
                    "error": "当前没有进行中的签到活动"}
        if not result["ok"]:
            message = result.get("error", "")
            if "已签" in message or "已领" in message or "already" in message.lower():
                return {"ok": False, "already": True, "error": message or "今日已签到"}
            return {"ok": False, "error": message or "unknown"}
        data = result["data"]
        return {
            "ok": True,
            "credit": as_int(data.get("credit", data.get("credits", data.get("todayCredit")))),
            "streak": as_int(data.get("streak_days", data.get("streakDays"))),
            "bonus": False,
        }

    def refresh(self, account, base_url):
        """国际版用 X-Refresh-Token 头续期（不是把它塞进 Authorization）。"""
        rt = account.get("refresh_token")
        if not rt:
            return False
        headers = {
            "Accept": "application/json",
            "Content-Type": "application/json",
            "User-Agent": self.ua,
            "X-Domain": self.domain,
            "X-Refresh-Token": str(rt),
            "X-Auth-Refresh-Source": "plugin",
            "Authorization": "Bearer " + str(account.get("access_token") or ""),
        }
        status, text = http_post(base_url + self.refresh_path, headers)
        if status != 200:
            return False
        try:
            payload = json.loads(text)
        except ValueError:
            return False
        data = payload.get("data") or {}
        new_access = data.get("accessToken") or data.get("access_token")
        if payload.get("code") != 0 or not new_access:
            return False
        account["access_token"] = new_access
        account["refresh_token"] = (data.get("refreshToken")
                                    or data.get("refresh_token") or rt)
        return True

    def credit_summary(self, account, base_url):
        """读总积分，供可选的「保活是否扣分」校验使用。

        接口变动 / 网络异常都返回 None，绝不让余额查询影响保活与签到结果。
        """
        result = self._post(self.summary_path, account, base_url)
        if not result["ok"]:
            return None
        data = result["data"]
        try:
            return float(data.get("TotalCredits") or data.get("totalCredits") or 0)
        except (TypeError, ValueError):
            return None

    def balance(self, account, base_url):
        """当前总积分。与 credit_summary 同一个接口，这里只做语义别名。"""
        return as_float(self.credit_summary(account, base_url))

    def expiry(self, account, base_url):
        """最近一批要过期的积分；接口链与国内版一致，只是域名不同。"""
        result = self._post(self.summary_path, account, base_url)
        if not result.get("ok"):
            return None
        data = result["data"] or {}
        codes = [p.get("PackageCode") for p in data.get("Packages") or []]
        headers = self._headers(account)
        packages = []
        for path in (self.free_packages_path, self.paid_packages_path):
            packages.extend(fetch_packages(base_url, path, headers, codes))
        return earliest_expiry(packages)

    def keepalive(self, account, base_url, options=None) -> dict:
        """用 0 积分模型发一次最小流式对话，让当天算「活跃」。

        options 一般就是 accounts.json 整个配置；也支持账号级覆盖：
          intl_keepalive_models   逗号分隔字符串或列表，默认 default_models
          intl_keepalive_message  发给模型的文本，默认 "hello"
        返回 {"ok", "model", "message", "error", "token_expired", "tried"}。
        """
        opts = options or {}
        raw = (opts.get("intl_keepalive_models")
               or account.get("keepalive_models") or self.default_models)
        if isinstance(raw, str):
            models = [m.strip() for m in raw.split(",") if m.strip()]
        else:
            models = [str(m).strip() for m in raw if str(m).strip()]
        message = str(opts.get("intl_keepalive_message")
                      or account.get("keepalive_message") or self.default_message)[:200]
        if not models:
            return {"ok": False, "error": "没有配置免费模型，拒绝降级到计费模型", "tried": []}

        # 可选保险：保活前后对比总积分，确认这次对话真的没有扣分。
        verify = as_bool(opts.get("intl_verify_no_charge"), False)
        before = self.credit_summary(account, base_url) if verify else None
        last = ""
        tried = []
        for model in models:
            tried.append(model)
            rid = str(uuid.uuid4())
            headers = self._headers(account)
            headers.update({
                "Accept": "text/event-stream",
                "X-Request-ID": rid,
                "X-Conversation-Request-ID": rid,
                "X-Conversation-ID": rid,
                "X-Session-ID": rid,
                "X-Agent-Purpose": "conversation",
                "X-Conversation-Message-ID": rid,
                "X-Root-Request-ID": rid,
                "Origin": base_url.rstrip("/"),
                "Referer": base_url.rstrip("/") + "/",
                "X-Requested-With": "XMLHttpRequest",
            })
            body = json.dumps({
                "model": model,
                "stream": True,
                "max_tokens": 16,
                "messages": [
                    {"role": "system", "content": "You are a helpful assistant."},
                    {"role": "user", "content": message},
                ],
            }, ensure_ascii=False).encode("utf-8")
            status, error = http_stream_ok(base_url + self.chat_path, headers, body)
            if status == 200:
                result = {"ok": True, "model": model, "message": message, "tried": tried}
                if before is not None:
                    after = self.credit_summary(account, base_url)
                    if after is not None and after < before - 0.01:
                        result["charged_delta"] = round(before - after, 4)
                        result["warning"] = ("保活后总积分下降 %.4f，%s 可能已结束限免；"
                                             "请在客户端确认 0.00x 后更新 intl_keepalive_models"
                                             % (before - after, model))
                return result
            if status in (401, 403):
                return {"ok": False, "token_expired": True, "tried": tried,
                        "error": "令牌失效 (http=%d)" % status}
            last = error or ("HTTP %d" % status)
        return {"ok": False, "error": last or "未知错误", "tried": tried}


# ══════════════════════ Trae ══════════════════════
class Trae:
    key = TRAE
    label = "Trae"
    bonus_label = "额外积分"
    has_balance = False      # 无公开余额接口，界面显示「—」
    default_base = "https://api.trae.cn"
    status_path = "/trae/api/v2/ug/checkin_credits/status"
    claim_path = "/trae/api/v2/ug/checkin_credits/claim"
    client_version = "1.107.1"
    already_codes = (9004, 9095)      # 本设备今日已签
    ratelimit_code = 9074             # 设备号不对 / 排队限流
    auth_codes = (1001, 1002, 401, 403)
    body = b'{"req_source": 1}'       # 客户端固定带这个，空体会被拒成 9074

    def _headers(self, account):
        headers = {
            "Authorization": "Cloud-IDE-JWT " + str(account.get("access_token") or ""),
            "X-User-Region": str(account.get("region") or "CN"),
            "User-Agent": "Trae/%s" % self.client_version,
            "Content-Type": "application/json",
            "x-device-type": _platform.system() or "Darwin",
            "x-os-version": _platform.version() or "14.0",
            "x-app-version": self.client_version,
        }
        if account.get("device_id"):
            # 只发一个小写头：同时发大小写两个会被风控判成异常客户端
            headers["x-device-id"] = str(account["device_id"])
        return headers

    def _post(self, path, account, base_url):
        status, text = http_post(base_url + path, self._headers(account), self.body)
        if status == 0:
            return {"ok": False, "error": text[:120], "http": 0}
        try:
            body = json.loads(text)
        except ValueError:
            return {"ok": False, "error": "响应不是 JSON (http=%d)" % status, "http": status}

        code = body.get("code", -1)
        message = str(body.get("message") or body.get("msg") or "")[:120]
        if code in self.auth_codes or status in (401, 403):
            return {"ok": False, "token_expired": True, "code": code, "http": status,
                    "error": message or "令牌失效 (code=%s)" % code}
        if code in self.already_codes:
            return {"ok": False, "already": True, "code": code, "http": status,
                    "error": "本设备今日已签到"}
        if code == self.ratelimit_code:
            return {"ok": False, "code": code, "http": status,
                    "error": "设备号被拒或排队限流（9074）。设备号必须是这台客户端注册过的真号"}
        if status >= 400 or code != 0:
            return {"ok": False, "code": code, "http": status,
                    "error": message or "http=%d code=%s" % (status, code)}
        return {"ok": True, "code": code, "http": status, "data": body}

    def status(self, account, base_url):
        result = self._post(self.status_path, account, base_url)
        if not result["ok"]:
            return None, result
        data = result["data"]
        return {
            "active": as_bool(data.get("enable"), True),
            "checked": as_bool(data.get("checked_in", data.get("did_checked_in"))),
            "streak": None,
            "bonus": as_int(data.get("extra_credits")),
            "credit": as_int(data.get("credits")),
        }, None

    def checkin(self, account, base_url):
        result = self._post(self.claim_path, account, base_url)
        if result.get("token_expired"):
            return result
        if result.get("already"):
            return {"ok": False, "already": True, "error": result.get("error")}
        if not result["ok"]:
            return {"ok": False, "error": result.get("error", "unknown")}
        data = result["data"]
        return {
            "ok": True,
            "credit": as_int(data.get("credits") or data.get("reward_credits")),
            "streak": None,
            "bonus": bool(as_int(data.get("extra_credits"))),
        }

    def balance(self, account, base_url):
        """Trae 没有公开的积分余额接口。

        实测 /trae/api/v2/ug/credit/*、/user/credit、/quota 全部 404，客户端余额走
        另一套私有签名接口，本脚本不复刻。签到奖励金额可以从 status 的 credits 拿到，
        但「总余额」只能显示为「—」。
        """
        return None

    def expiry(self, account, base_url):
        """Trae 同样没有积分包接口，到期信息一律显示「—」。"""
        return None

    def refresh(self, account, base_url):
        """Trae 续期要么带 ECDSA 设备证明、要么靠客户端轮换。

        本机装了 Trae 客户端时，最稳的做法是重新读一次 storage.json ——
        客户端自己也一直在轮换，重新解密拿到的就是最新令牌。
        """
        if account.get("source") != "local" or not account.get("storage_path"):
            return False
        try:
            import trae_auth
            fresh = trae_auth.load(account["storage_path"])
        except Exception:
            return False
        new_token = fresh.get("access_token") or ""
        if not new_token or new_token == account.get("access_token"):
            return False
        account.update({k: fresh[k] for k in
                        ("access_token", "refresh_token", "device_id", "expires_at")
                        if fresh.get(k)})
        return True


PROVIDERS = {WORKBUDDY: WorkBuddy(),
             WORKBUDDY_INTL: WorkBuddyIntl(),
             TRAE: Trae()}
LABELS = {k: v.label for k, v in PROVIDERS.items()}


def key_of(account) -> str:
    key = str(account.get("platform") or WORKBUDDY).lower()
    return key if key in PROVIDERS else WORKBUDDY


def provider_for(account):
    return PROVIDERS[key_of(account)]


def base_url_for(account, config=None) -> str:
    prov = provider_for(account)
    if account.get("base_url"):
        return account["base_url"]
    # 顶层 base_url 是国内版遗留配置，不能套到国际版 / Trae 的账号上
    global_base = (config or {}).get("base_url")
    if global_base and prov.key == WORKBUDDY:
        return global_base
    return prov.default_base
