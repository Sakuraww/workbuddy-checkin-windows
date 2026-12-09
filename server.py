#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""WorkBuddy 签到中心 v1.9 · Windows 版本地控制台。

原版是 macOS 的 tkinter 窗口；这台 Windows 机器的 Python 不带 tkinter，
所以界面改成「只监听 127.0.0.1 的本地网页」。业务逻辑（签到 / 登录 /
续期 / 保活 / 状态缓存）全部复用原版模块，没有重写。

安全边界：
  · 只绑定回环地址，外部机器访问不到；
  · 每次启动生成随机 token，页面里的所有 API 请求都要带 X-WB-Token；
  · 校验 Host，挡住 DNS rebinding；
  · 界面/日志从不回显 access_token / refresh_token。
"""

from __future__ import annotations

import datetime
import json
import os
import secrets
import subprocess
import sys
import threading
import time
import traceback
import urllib.request
import webbrowser
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

import providers
import trae_auth
import win_compat
import windows_schedule
import workbuddy_intl_login as wil
import workbuddy_login as wl

# 余额缓存与积分格式化只在 checkin.py 里维护一份，界面直接复用，避免两套口径
import checkin as checkin_core

CONFIG = HERE / "accounts.json"
TOKENS = HERE / "tokens.txt"
STATE_FILE = HERE / ".checkin_state.json"
WEB = HERE / "web"
LOG_FILE = HERE / "server.log"
URL_FILE = HERE / "打开控制台.url"

TOKEN = secrets.token_urlsafe(24)
BASE_PORT = 8765

DEFAULTS = {
    "base_url": "https://www.codebuddy.cn",
    "start_jitter_seconds": 180,
    "account_gap_min": 5,
    "account_gap_max": 10,
    "intl_keepalive_models": ["deepseek-v4.1-flash", "hy3", "hy4-preview", "hy4-preview-f"],
    "intl_keepalive_message": "hello",
    "accounts": [],
}


# ────────────────────────── 日志与任务状态 ──────────────────────────
class Console:
    """界面右下角的运行日志；所有动作都往这里追加。"""

    def __init__(self):
        self.lock = threading.Lock()
        self.lines: list[str] = []
        self.seq = 0

    def say(self, text: str) -> None:
        stamp = datetime.now().strftime("%H:%M:%S")
        with self.lock:
            for line in str(text).rstrip("\n").splitlines() or [""]:
                self.lines.append("[%s] %s" % (stamp, line))
                self.seq += 1
            if len(self.lines) > 1500:
                del self.lines[:-800]

    def clear(self) -> None:
        with self.lock:
            self.lines = []
            self.seq += 1

    def since(self, index: int) -> tuple[list[str], int]:
        with self.lock:
            return self.lines[index:], self.seq


CONSOLE = Console()
JOB_LOCK = threading.Lock()
JOB = {"running": False, "kind": "", "rc": None,
       "url": "", "error": "", "status": ""}
SCHEDULE_CACHE = {"at": 0.0, "value": False}


def file_log(text: str) -> None:
    try:
        with LOG_FILE.open("a", encoding="utf-8") as f:
            f.write("%s %s\n" % (datetime.now().strftime("%Y-%m-%d %H:%M:%S"), text))
    except OSError:
        pass


def set_job(**kw) -> None:
    with JOB_LOCK:
        JOB.update(kw)


def get_job() -> dict:
    with JOB_LOCK:
        return dict(JOB)


def start_job(kind: str, fn) -> bool:
    """同一时间只允许一个后台任务，避免并发写 accounts.json。"""
    with JOB_LOCK:
        if JOB["running"]:
            return False
        JOB.update(running=True, kind=kind, rc=None, url="", error="", status="")
    CONSOLE.say("开始执行：%s" % kind)

    def worker():
        try:
            fn()
        except Exception as exc:
            CONSOLE.say("错误：%s: %s" % (type(exc).__name__, exc))
            set_job(error=str(exc))
            file_log(traceback.format_exc())
        finally:
            set_job(running=False)

    threading.Thread(target=worker, daemon=True).start()
    return True


# ────────────────────────── 配置与状态 ──────────────────────────
def load_config() -> dict:
    if not CONFIG.exists():
        return dict(DEFAULTS, accounts=[])
    try:
        data = json.loads(CONFIG.read_text(encoding="utf-8"))
        data.setdefault("accounts", [])
        return data
    except (ValueError, OSError):
        return dict(DEFAULTS, accounts=[])


def save_config(config: dict) -> None:
    tmp = CONFIG.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(config, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    try:
        os.chmod(tmp, 0o600)
    except OSError:
        pass
    os.replace(tmp, CONFIG)


def beijing_today() -> str:
    return (datetime.now(timezone.utc) + timedelta(hours=8)).date().isoformat()


def load_state() -> dict:
    try:
        data = json.loads(STATE_FILE.read_text(encoding="utf-8"))
        if data.get("date") == beijing_today():
            return data.get("done") or {}
    except (ValueError, OSError):
        pass
    return {}


def schedule_enabled() -> bool:
    import time
    now = time.time()
    if now - SCHEDULE_CACHE["at"] < 5.0:
        return SCHEDULE_CACHE["value"]
    value = windows_schedule.is_enabled()
    SCHEDULE_CACHE.update(at=now, value=value)
    return value


def assign_seq(config: dict, accounts: list) -> int:
    """给还没编号的账号分配固定序号，写进 accounts.json。

    序号只增不复用：排序只改显示顺序，账号永远带着第一次分到的号；删号留下的
    空号不再分给别人，避免同一个号前后指到不同账号。只在新账号出现时写盘。
    """
    used = [a["seq"] for a in accounts if isinstance(a.get("seq"), int)]
    next_seq = max(used, default=0) + 1
    assigned = 0
    for account in accounts:
        if not isinstance(account.get("seq"), int):
            account["seq"] = next_seq
            next_seq += 1
            assigned += 1
    if assigned:
        config["accounts"] = accounts
        save_config(config)
    return assigned


def days_until(day) -> int:
    """距离某天还有几天；日期缺失或格式不对返回 999（不告警）。"""
    if not day:
        return 999
    try:
        target = datetime.strptime(str(day), "%Y-%m-%d").date()
    except ValueError:
        return 999
    return (target - datetime.now().date()).days


def balances_stale() -> bool:
    """缓存超过 20 分钟就算旧，界面会自动查一次，免得一打开全是旧数字。"""
    try:
        stamp = datetime.strptime(str(checkin_core.load_balances().get("updated") or ""),
                                  "%Y-%m-%d %H:%M:%S")
        return (datetime.now() - stamp) >= timedelta(minutes=20)
    except (ValueError, TypeError):
        return True


def state_payload() -> dict:
    config = load_config()
    state = load_state()
    balances = checkin_core.load_balances()
    cache = balances.get("accounts") or {}
    today = beijing_today()
    accounts_cfg = config.get("accounts") or []
    assign_seq(config, accounts_cfg)

    rows = []
    totals = {}          # 平台 -> 余额合计（不同平台积分不能相加）
    missing = {}         # 平台 -> 查不到余额的账号数
    gain_total = 0.0
    for account in accounts_cfg:
        name = account.get("name") or "(未命名)"
        pkey = providers.key_of(account)
        label = providers.LABELS[pkey]
        key = "%s:%s" % (pkey, name)
        record = state.get(key)
        entry = cache.get(key) or {}
        balance = entry.get("balance")
        # 增量只在「今天记的」才展示，跨天的 +100 不能算成今天涨的
        gain = entry.get("gain") if entry.get("gain_date") == today else None

        if balance is None:
            missing[label] = missing.get(label, 0) + 1
        else:
            totals[label] = round(totals.get(label, 0) + float(balance), 2)
        if gain:
            gain_total += gain

        # 上次签到：只认签到成功时写下的时间；老状态只有 at（当天时间），
        # 就用今天的北京日期拼回去。没有记录就留空，界面显示「—」，不猜。
        checkin_stamp = (record or {}).get("updated_at")
        if not checkin_stamp and record and record.get("at"):
            checkin_stamp = "%s %s" % (today, record["at"])

        expire_at = entry.get("expire_at") or ""
        rows.append({
            "seq": account.get("seq"),
            "platform": pkey,
            "platformLabel": label,
            "name": name,
            "alias": account.get("alias") or "",
            "tokenOk": str(account.get("access_token") or "").startswith("eyJ"),
            "today": bool(record),
            "keepalive": bool((record or {}).get("keepalive")),
            "streak": (record or {}).get("streak") or None,
            "balance": balance,
            "gain": gain,
            "gainInferred": bool(entry.get("gain_inferred")),
            "expireAt": expire_at,
            "expireCredits": entry.get("expire_credits"),
            "expireDays": days_until(expire_at),
            "checkinAt": checkin_stamp or "",
        })

    done = sum(1 for row in rows if row["today"])
    enabled = schedule_enabled()
    return {
        "accounts": rows,
        "count": len(rows),
        "done": done,
        "totals": totals,
        "totalAll": round(sum(totals.values()), 2) if totals else None,
        "gainTotal": round(gain_total, 2) if gain_total else None,
        "missing": sum(missing.values()),
        "balancesUpdated": balances.get("updated") or "",
        "balancesStale": balances_stale(),
        "schedule": enabled,
        "settings": {
            "jitter": config.get("start_jitter_seconds", 180),
            "gapMin": config.get("account_gap_min", 5),
            "gapMax": config.get("account_gap_max", 10),
        },
        "configExists": CONFIG.exists(),
        "busy": get_job()["running"],
        "scheduleTimes": list(windows_schedule.TIMES),
        "scheduleMode": windows_schedule.mode(),
    }


# ────────────────────────── 具体动作 ──────────────────────────
def stream_checkin(args: list, headline: str) -> None:
    """跑一次 checkin.py，把输出逐行喂给界面日志。"""
    CONSOLE.say(headline)
    try:
        proc = subprocess.Popen(
            [win_compat.python_exe(), str(HERE / "checkin.py")] + list(args),
            cwd=str(HERE), stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
            text=True, encoding="utf-8", errors="replace", bufsize=1,
            env=win_compat.child_env(), creationflags=win_compat.NO_WINDOW,
        )
        for line in proc.stdout:
            text = line.rstrip()
            # checkin.py 自带时间戳，去掉一个避免重复
            if text.startswith("[") and "]" in text:
                head, _, rest = text.partition("] ")
                if len(head) == 20 and head.count("-") == 2 and head.count(":") == 2:
                    text = rest
            if text:
                CONSOLE.say(text)
        proc.wait()
        set_job(rc=proc.returncode)
        CONSOLE.say("结束，退出码 %d（0 = 全部成功）" % proc.returncode)
    except OSError as exc:
        set_job(rc=1, error=str(exc))
        CONSOLE.say("无法启动签到进程：%s" % exc)


def run_checkin() -> None:
    stream_checkin(["--no-start-jitter"], "开始签到（仅签到 + 连签奖励 / 国际版保活）...")


def run_balance_only() -> None:
    """只查积分余额，不签到、不保活。界面的「刷新积分」走这里。"""
    stream_checkin(["--balance-only"], "刷新积分（只查余额，不签到）...")


SMS_CONTEXT = wl.make_context(False)


def sms_send(phone: str) -> dict:
    phone = (phone or "").strip()
    if not phone:
        return {"ok": False, "msg": "请先填手机号"}
    result = wl.post(wl.SEND_SMS_URL, {"phone": phone}, SMS_CONTEXT)
    if result.get("code") == 0:
        CONSOLE.say("验证码已发送到 %s（约 300 秒内有效）" % phone)
        return {"ok": True, "msg": "验证码已发送（约 300 秒内有效）"}
    msg = "发送失败：%s" % wl.friendly(result.get("msg")).splitlines()[0]
    CONSOLE.say(msg)
    return {"ok": False, "msg": msg}


def sms_verify(phone: str, code: str) -> dict:
    phone, code = (phone or "").strip(), (code or "").strip()
    if not phone or not code:
        return {"ok": False, "msg": "手机号和验证码都要填"}
    result = wl.post(wl.LOGIN_URL,
                     {"login_method": "phone", "phone": phone, "sms_code": code},
                     SMS_CONTEXT)
    if result.get("code") != 0:
        msg = "登录失败：%s" % wl.friendly(result.get("msg")).splitlines()[0]
        CONSOLE.say(msg)
        return {"ok": False, "msg": msg}
    data = result.get("data") or {}
    at = data.get("accessToken") or data.get("access_token") or ""
    rt = data.get("refreshToken") or data.get("refresh_token") or ""
    if not (at.startswith("eyJ") and rt.startswith("eyJ")):
        return {"ok": False, "msg": "响应缺少有效令牌"}
    wl.append_line(TOKENS, "%s:%s:%s" % (phone, at, rt))
    try:
        imported = subprocess.run(
            [win_compat.python_exe(), str(HERE / "add_account.py"), "--file", str(TOKENS)],
            cwd=str(HERE), capture_output=True, text=True, encoding="utf-8",
            errors="replace", timeout=30, env=win_compat.child_env(),
            creationflags=win_compat.NO_WINDOW,
        )
        for line in (imported.stdout or "").splitlines():
            CONSOLE.say(line)
        if imported.returncode != 0:
            CONSOLE.say((imported.stderr or "写入配置失败")[:200])
            return {"ok": False, "msg": "写入配置失败，请看运行日志"}
    except (OSError, subprocess.SubprocessError) as exc:
        return {"ok": False, "msg": "写入配置失败：%s" % exc}
    CONSOLE.say("已添加 WorkBuddy 账号 %s（令牌未显示）" % phone)
    return {"ok": True, "msg": "已添加账号 %s" % phone}


def run_intl_login() -> None:
    def on_status(text):
        CONSOLE.say(text)
        set_job(status=str(text))

    def on_url(url):
        set_job(url=url)
        CONSOLE.say("授权链接已生成（见下方输入框，可复制或点「打开授权页」）")

    try:
        account = wil.login(timeout_s=300, on_status=on_status, on_url=on_url)
        wil.save_account(CONFIG, account)
        CONSOLE.say("已添加国际版账号 %s（令牌未显示）" % account["name"])
        set_job(rc=0, status="登录完成")
    except Exception as exc:
        CONSOLE.say("登录失败：%s" % exc)
        set_job(rc=1, error=str(exc), status="登录失败")


def run_trae_import() -> None:
    try:
        account = trae_auth.load()
        config = load_config()
        accounts = config.get("accounts") or []
        for existing in accounts:
            if existing.get("platform") == "trae" and existing.get("uid") == account.get("uid"):
                existing.update(account)
                break
        else:
            accounts.append(account)
        config["accounts"] = accounts
        save_config(config)
        CONSOLE.say("已导入 Trae 账号 %s（设备号 %s，令牌不入日志）"
                    % (account.get("name"), account.get("device_id") or "缺失"))
        set_job(rc=0)
    except Exception as exc:
        CONSOLE.say("导入 Trae 失败：%s" % exc)
        set_job(rc=1, error=str(exc))


def run_schedule_toggle(enable: bool) -> None:
    if enable:
        config = load_config()
        valid = [a for a in (config.get("accounts") or [])
                 if str(a.get("access_token") or "").startswith("eyJ")]
        if not valid:
            CONSOLE.say("请先添加至少一个有效账号，再启用定时。")
            set_job(rc=1, error="还没有有效账号")
            return
        ok, msg, _mode = windows_schedule.enable()
    else:
        ok, msg = windows_schedule.disable()
    SCHEDULE_CACHE["at"] = 0.0
    CONSOLE.say(msg)
    set_job(rc=0 if ok else 1, error="" if ok else msg)


def resident_loop() -> None:
    """兜底定时器：计划任务不可用时，在控制台进程里按点触发签到。"""
    while True:
        try:
            time.sleep(20)
            if not windows_schedule.resident_enabled():
                continue
            now = datetime.datetime.now()
            slot = now.strftime("%H:%M")
            if slot not in windows_schedule.TIMES:
                continue
            key = now.strftime("%Y-%m-%d") + " " + slot
            if windows_schedule.last_slot() == key:
                continue
            if get_job()["running"]:
                continue                       # 有任务在跑就下一轮再试
            windows_schedule.mark_slot(key)
            CONSOLE.say("定时触发（%s）..." % slot)
            start_job("定时签到", run_checkin)
        except Exception as exc:
            file_log("resident_loop: %s" % exc)


def remove_account(platform_label: str, name: str) -> dict:
    config = load_config()
    before = len(config.get("accounts") or [])
    config["accounts"] = [
        a for a in (config.get("accounts") or [])
        if not (providers.LABELS[providers.key_of(a)] == platform_label
                and (a.get("name") or "(未命名)") == name)
    ]
    save_config(config)
    if TOKENS.exists():
        try:
            lines = [line for line in TOKENS.read_text(encoding="utf-8").splitlines()
                     if not line.startswith(name + ":")]
            TOKENS.write_text("\n".join(lines) + ("\n" if lines else ""), encoding="utf-8")
        except OSError:
            pass
    changed = before - len(config["accounts"])
    CONSOLE.say("已移除账号 %s / %s" % (platform_label, name))
    return {"ok": True, "removed": changed}


def rename_account(platform_label: str, name: str, alias: str) -> dict:
    """给账号设备注名。留空即清除；只改本地显示，不动令牌与账号本体。"""
    alias = (alias or "").strip()[:24]
    config = load_config()
    for account in config.get("accounts") or []:
        if (providers.LABELS[providers.key_of(account)] == platform_label
                and (account.get("name") or "(未命名)") == name):
            if alias:
                account["alias"] = alias
            else:
                account.pop("alias", None)
            save_config(config)
            CONSOLE.say("备注名已更新：%s → %s" % (name, alias or "（已清除）"))
            return {"ok": True, "alias": alias}
    CONSOLE.say("没找到对应账号，配置可能已被外部改动，请刷新。")
    return {"ok": False, "msg": "没找到对应账号，请刷新后重试"}


def save_settings(payload: dict) -> dict:
    try:
        jitter = int(float(payload.get("jitter")))
        gap_min = int(float(payload.get("gapMin")))
        gap_max = int(float(payload.get("gapMax")))
        if min(jitter, gap_min, gap_max) < 0 or gap_max < gap_min:
            raise ValueError
    except (ValueError, TypeError):
        return {"ok": False, "msg": "请填非负整数，且「间隔止」不小于「间隔起」"}
    config = load_config()
    config.update({"start_jitter_seconds": jitter,
                   "account_gap_min": gap_min, "account_gap_max": gap_max})
    save_config(config)
    CONSOLE.say("设置已保存：启动错峰 %ds，账号间隔 %d~%ds" % (jitter, gap_min, gap_max))
    return {"ok": True}


# ────────────────────────── HTTP ──────────────────────────
class Handler(BaseHTTPRequestHandler):
    server_version = "WorkBuddyCheckin/1.9"

    def log_message(self, fmt, *args):
        # 访问日志不写文件，避免泄露 URL 里的调试信息
        pass

    def _send(self, code: int, body: bytes, ctype: str) -> None:
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.end_headers()
        try:
            self.wfile.write(body)
        except (BrokenPipeError, ConnectionResetError):
            pass

    def _json(self, obj, code: int = 200) -> None:
        self._send(code, json.dumps(obj, ensure_ascii=False).encode("utf-8"),
                   "application/json; charset=utf-8")

    def _authorized(self) -> bool:
        host = (self.headers.get("Host") or "").split(":")[0]
        if host not in ("127.0.0.1", "localhost", "::1"):
            return False
        return self.headers.get("X-WB-Token") == TOKEN

    def _body(self) -> dict:
        try:
            length = int(self.headers.get("Content-Length") or 0)
            if not length:
                return {}
            return json.loads(self.rfile.read(length).decode("utf-8"))
        except (ValueError, UnicodeError):
            return {}

    def do_GET(self) -> None:
        path = self.path.split("?", 1)[0]
        if path == "/api/health":
            return self._json({"ok": True, "app": "workbuddy-checkin"})
        if path.startswith("/api/"):
            if not self._authorized():
                return self._json({"ok": False, "msg": "未授权"}, 403)
            if path == "/api/state":
                return self._json(state_payload())
            if path == "/api/job":
                since = 0
                if "?" in self.path:
                    try:
                        since = int(self.path.split("since=", 1)[1].split("&", 1)[0])
                    except ValueError:
                        since = 0
                lines, seq = CONSOLE.since(since)
                job = get_job()
                job.update(lines=lines, seq=seq)
                return self._json(job)
            return self._json({"ok": False, "msg": "未知接口"}, 404)

        if path == "/":
            html = (WEB / "index.html").read_text(encoding="utf-8")
            html = html.replace("__WB_TOKEN__", TOKEN)
            return self._send(200, html.encode("utf-8"), "text/html; charset=utf-8")
        if path in ("/app.css", "/app.js"):
            name = path.lstrip("/")
            ctype = "text/css; charset=utf-8" if name.endswith(".css") else \
                    "application/javascript; charset=utf-8"
            return self._send(200, (WEB / name).read_bytes(), ctype)
        if path == "/favicon.ico":
            ico = HERE / "assets" / "icon.ico"
            if ico.exists():
                return self._send(200, ico.read_bytes(), "image/x-icon")
            return self._send(404, b"", "text/plain")
        return self._send(404, b"Not Found", "text/plain; charset=utf-8")

    def do_POST(self) -> None:
        path = self.path.split("?", 1)[0]
        if not path.startswith("/api/") or not self._authorized():
            return self._json({"ok": False, "msg": "未授权"}, 403)
        payload = self._body()
        action = path[len("/api/"):]

        if action == "checkin":
            started = start_job("立即签到", run_checkin)
            return self._json({"ok": started, "msg": "" if started else "已有任务在运行"})
        if action == "points":
            started = start_job("刷新积分", run_balance_only)
            return self._json({"ok": started, "msg": "" if started else "已有任务在运行"})
        if action == "sms/send":
            return self._json(sms_send(payload.get("phone", "")))
        if action == "sms/verify":
            return self._json(sms_verify(payload.get("phone", ""), payload.get("code", "")))
        if action == "intl/login":
            started = start_job("国际版授权登录", run_intl_login)
            return self._json({"ok": started, "msg": "" if started else "已有任务在运行"})
        if action == "trae/import":
            started = start_job("导入 Trae 账号", run_trae_import)
            return self._json({"ok": started, "msg": "" if started else "已有任务在运行"})
        if action == "schedule":
            enable = bool(payload.get("enable"))
            started = start_job("启用定时" if enable else "停用定时",
                                lambda: run_schedule_toggle(enable))
            return self._json({"ok": started, "msg": "" if started else "已有任务在运行"})
        if action == "settings":
            return self._json(save_settings(payload))
        if action == "account/delete":
            return self._json(remove_account(payload.get("platformLabel", ""),
                                             payload.get("name", "")))
        if action == "account/rename":
            return self._json(rename_account(payload.get("platformLabel", ""),
                                             payload.get("name", ""),
                                             payload.get("alias", "")))
        if action == "log/clear":
            CONSOLE.clear()
            return self._json({"ok": True})
        return self._json({"ok": False, "msg": "未知接口"}, 404)


def probe(port: int) -> bool:
    """已有实例在跑就直接打开那个，不再起第二个服务。"""
    try:
        with urllib.request.urlopen("http://127.0.0.1:%d/api/health" % port,
                                    timeout=0.5) as resp:
            return resp.status == 200
    except Exception:
        return False


def open_console(url: str) -> None:
    if os.environ.get("WB_NO_BROWSER") == "1":
        return
    edges = [
        r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
        r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
        r"C:\Program Files\Google\Chrome\Application\chrome.exe",
        r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
    ]
    for exe in edges:
        if os.path.isfile(exe):
            try:
                subprocess.Popen([exe, "--app=" + url, "--window-size=1120,860"],
                                 stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                 creationflags=win_compat.NO_WINDOW)
                return
            except OSError:
                break
    try:
        webbrowser.open(url)
    except Exception:
        pass


def main() -> int:
    win_compat.ensure_utf8_stdio()
    args = sys.argv[1:]
    if "--no-browser" in args or "--resident" in args:
        os.environ["WB_NO_BROWSER"] = "1"
    if not (WEB / "index.html").exists():
        file_log("缺少 web/index.html")
        return 2

    port = None
    httpd = None
    for candidate in range(BASE_PORT, BASE_PORT + 20):
        if probe(candidate):
            url = "http://127.0.0.1:%d/" % candidate
            file_log("复用已运行的实例 %s" % url)
            open_console(url)
            return 0
        try:
            httpd = ThreadingHTTPServer(("127.0.0.1", candidate), Handler)
            port = candidate
            break
        except OSError:
            continue
    if httpd is None:
        file_log("8765-8784 端口都被占用，无法启动")
        return 1

    url = "http://127.0.0.1:%d/" % port
    try:
        URL_FILE.write_text("[InternetShortcut]\nURL=%s\nIconIndex=0\n" % url,
                            encoding="ascii")
    except OSError:
        pass
    CONSOLE.say("控制台已启动：%s（仅本机可访问）" % url)
    CONSOLE.say("首次使用请先点「添加账号」，再点「立即签到」验证，最后启用定时。")
    file_log("started on %s" % url)
    open_console(url)
    threading.Thread(target=resident_loop, daemon=True).start()
    try:
        httpd.serve_forever(poll_interval=0.3)
    except KeyboardInterrupt:
        pass
    finally:
        httpd.server_close()
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except SystemExit:
        raise
    except Exception:
        file_log("FATAL\n" + traceback.format_exc())
        raise
