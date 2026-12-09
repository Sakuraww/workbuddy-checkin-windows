#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""WorkBuddy AI 国际版（www.workbuddy.ai）设备授权登录，零第三方依赖。

国际版账号是 Google / GitHub / X 授权的，没有手机号绑定，所以国内版那套
「send-sms → 输入验证码 → 换令牌」走不通。官方客户端用的是 ExternalLink
授权流程，这里按同样的三步实现：

  1. POST /v2/plugin/auth/state?platform=workbuddy-ai  → {state, authUrl}
  2. 浏览器打开 authUrl，用 Google 账号登录并授权（要换账号就在授权页切换）
  3. 轮询 GET /v2/plugin/auth/token?state=…            → accessToken + refreshToken
     再 GET /v2/plugin/login/account 取 uid / nickname

拿到的 AT / RT / uid 直接写进 accounts.json（0600），终端和界面都不回显令牌。
重复运行可为多个 Google 账号依次添加，按 platform + uid 去重更新。

与本项目其它模块一样只用标准库，且默认保留 TLS 证书校验；
如遇企业代理证书链问题，可显式加 --insecure，不要默认关校验。

用法：
  python3 workbuddy_intl_login.py                         # 写入本项目 accounts.json
  python3 workbuddy_intl_login.py --append /path/to.json
  python3 workbuddy_intl_login.py --no-open --timeout 600
"""

from __future__ import annotations

import argparse
import base64
import json
import os
import ssl
import subprocess
import sys
import time
import urllib.error
import urllib.request
import webbrowser
from pathlib import Path

BASE = "https://www.workbuddy.ai"
DOMAIN = "www.workbuddy.ai"
PLATFORM = "workbuddy-ai"
STATE_PATH = "/v2/plugin/auth/state"
TOKEN_PATH = "/v2/plugin/auth/token"
ACCOUNT_PATH = "/v2/plugin/login/account"
CLIENT_VERSION = "5.4.2"
UA = "WorkBuddy/%s" % CLIENT_VERSION
RETRY_CODE = 11217          # 服务端「还在等用户授权」

HERE = Path(__file__).resolve().parent
DATA_DIR = Path(os.environ.get("CHECKIN_DATA_DIR", str(HERE)))
DEFAULT_CONFIG = DATA_DIR / "accounts.json"


def anon_headers() -> dict:
    """匿名头：明确告诉网关这次不带任何既有凭证。"""
    return {
        "User-Agent": UA,
        "Accept": "application/json",
        "Content-Type": "application/json",
        "X-Domain": DOMAIN,
        "X-No-Authorization": "true",
        "X-No-User-Id": "true",
        "X-No-Enterprise-Id": "true",
        "X-No-Department-Info": "true",
    }


def make_context(insecure: bool):
    if not insecure:
        return ssl.create_default_context()
    ctx = ssl.create_default_context()
    ctx.check_hostname = False
    ctx.verify_mode = ssl.CERT_NONE
    return ctx


def request_json(method: str, url: str, headers: dict, body=None,
                 context=None, timeout: int = 25) -> tuple:
    """返回 (http_status, dict)。status=0 表示网络层失败。"""
    data = None if body is None else json.dumps(body).encode("utf-8")
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=timeout, context=context) as resp:
            return resp.status, _as_json(resp.read())
    except urllib.error.HTTPError as exc:
        return exc.code, _as_json(exc.read())
    except (urllib.error.URLError, OSError) as exc:
        return 0, {"code": -1, "msg": str(exc)[:140]}


def _as_json(raw: bytes) -> dict:
    try:
        data = json.loads(raw.decode("utf-8", "replace"))
        return data if isinstance(data, dict) else {"code": -1, "msg": "响应不是对象"}
    except (ValueError, UnicodeError):
        return {"code": -1, "msg": "响应不是 JSON"}


def uid_of(token: str) -> str:
    """从 JWT 的 sub 取账号标识；取不到返回空串。"""
    try:
        part = token.split(".")[1]
        part += "=" * (-len(part) % 4)
        return str(json.loads(base64.urlsafe_b64decode(part)).get("sub") or "")
    except Exception:
        return ""


def start_login(context) -> tuple:
    """申请一次授权会话，返回 (state, authUrl)。"""
    status, payload = request_json(
        "POST", BASE + STATE_PATH + "?platform=" + PLATFORM,
        anon_headers(), {}, context, 25,
    )
    data = payload.get("data") if isinstance(payload.get("data"), dict) else {}
    if status != 200 or not data.get("state") or not data.get("authUrl"):
        raise RuntimeError("授权会话申请失败（http=%s code=%s msg=%s）" % (
            status, payload.get("code"), str(payload.get("msg") or "")[:80]))
    return str(data["state"]), str(data["authUrl"])


def poll_token(state: str, context, timeout_s: int = 300, on_tick=None) -> dict:
    """每秒轮询，直到浏览器里完成授权或超时。"""
    deadline = time.time() + timeout_s
    url = BASE + TOKEN_PATH + "?state=" + state
    last = ""
    while time.time() < deadline:
        status, payload = request_json("GET", url, anon_headers(), None, context, 20)
        data = payload.get("data") if isinstance(payload.get("data"), dict) else {}
        if data.get("accessToken"):
            return data
        code = payload.get("code")
        if status == 200 and code not in (RETRY_CODE, 0, None):
            last = str(payload.get("msg") or payload.get("message") or code)[:100]
            raise RuntimeError("轮询被拒：%s" % last)
        if on_tick:
            on_tick()
        time.sleep(1.0)
    raise TimeoutError("等待授权超时（%d 秒）。请重新运行并尽快在浏览器完成登录。" % timeout_s)


def fetch_account(state: str, access_token: str, context) -> dict:
    """用新令牌取 uid / 昵称；失败只影响显示名，不影响登录。"""
    headers = {
        "User-Agent": UA,
        "Accept": "application/json",
        "Authorization": "Bearer " + access_token,
        "X-Domain": DOMAIN,
        "X-No-User-Id": "true",
        "X-No-Enterprise-Id": "true",
        "X-No-Department-Info": "true",
    }
    url = BASE + ACCOUNT_PATH + "?state=" + state
    deadline = time.time() + 30
    while time.time() < deadline:
        status, payload = request_json("GET", url, headers, None, context, 15)
        data = payload.get("data") if isinstance(payload.get("data"), dict) else {}
        if status == 200 and data.get("uid"):
            return data
        time.sleep(1.0)
    return {}


def login(timeout_s: int = 300, open_browser: bool = True, insecure: bool = False,
          on_status=None, on_url=None) -> dict:
    """走完整授权流程，返回可直接写入 accounts.json 的账号字典。"""
    def say(text):
        if on_status:
            on_status(text)

    context = make_context(insecure)
    say("[1/3] 申请授权会话 ...")
    state, auth_url = start_login(context)
    if on_url:
        on_url(auth_url)
    if open_browser:
        try:
            webbrowser.open(auth_url, new=2)
            say("[2/3] 已在浏览器打开授权页，请用 Google 登录 ...")
        except Exception:
            say("[2/3] 无法自动打开浏览器，请手动粘贴已复制的授权链接 ...")
    else:
        say("[2/3] 请手动打开已复制的授权链接并用 Google 登录 ...")

    ticks = {"n": 0}

    def tick():
        ticks["n"] += 1
        if ticks["n"] % 10 == 0:
            say("[2/3] 仍在等待浏览器授权（%d 秒）..." % ticks["n"])

    auth = poll_token(state, context, timeout_s, on_tick=tick)
    at = str(auth.get("accessToken") or "")
    rt = str(auth.get("refreshToken") or "")
    if not at.startswith("eyJ"):
        raise RuntimeError("授权结果里没有有效的 accessToken")

    say("[3/3] 获取账号信息 ...")
    info = fetch_account(state, at, context)
    uid = str(info.get("uid") or uid_of(at) or "")
    name = str(info.get("nickname") or "").strip() or (uid[:8] if uid else at[-6:])
    return {
        "platform": "workbuddy_intl",
        "name": name,
        "access_token": at,
        "refresh_token": rt,
        "uid": uid,
        "base_url": BASE,
        "source": "oauth",
    }


def save_account(config_path: Path, account: dict) -> bool:
    """按 platform + uid 去重写入；返回是否为新增账号。文件强制 0600。"""
    path = Path(config_path).expanduser().resolve()
    config = {}
    if path.is_file():
        try:
            config = json.loads(path.read_text(encoding="utf-8"))
        except (ValueError, OSError):
            config = {}
    accounts = config.get("accounts") or []
    for existing in accounts:
        if (str(existing.get("platform")) == account["platform"]
                and str(existing.get("uid") or "") == str(account.get("uid") or "")
                and account.get("uid")):
            existing.update(account)
            added = False
            break
    else:
        accounts.append(account)
        added = True
    config["accounts"] = accounts

    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(config, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    os.chmod(tmp, 0o600)
    os.replace(tmp, path)
    return added


def main() -> int:
    parser = argparse.ArgumentParser(description="WorkBuddy AI 国际版设备授权登录")
    parser.add_argument("--append", metavar="FILE", default=str(DEFAULT_CONFIG),
                        help="账号配置文件（默认本项目 accounts.json）")
    parser.add_argument("--no-open", action="store_true", help="不自动打开浏览器")
    parser.add_argument("--timeout", type=int, default=300, help="等待授权秒数（默认 300）")
    parser.add_argument("--insecure", action="store_true", help="关闭 TLS 校验（不推荐）")
    args = parser.parse_args()

    if args.insecure:
        print("⚠️  已关闭 TLS 证书校验，仅在确认网络环境可信时使用")
    print("=== WorkBuddy AI 国际版 · Google 授权登录 ===")
    print("目标：%s（仅此官方域名）" % BASE)
    print("提示：浏览器会用当前登录的 Google 账号；要换账号请在授权页切换，或用无痕窗口。")
    print()

    def on_status(text):
        print(text)

    def on_url(url):
        copied = False
        try:                                    # macOS：顺手放进剪贴板，链接很长
            copied = subprocess.run(["pbcopy"], input=url.encode("utf-8"),
                                    timeout=3).returncode == 0
        except Exception:
            pass
        print("授权链接（%s）：" % ("已复制到剪贴板，也可在下方手动复制"
                                if copied else "请在下方手动复制"))
        print("  " + url)
        print()

    try:
        account = login(timeout_s=args.timeout, open_browser=not args.no_open,
                        insecure=args.insecure, on_status=on_status, on_url=on_url)
        target = Path(args.append).expanduser().resolve()
        added = save_account(target, account)
        print()
        print("已%s账号 %s（uid=%s，令牌未回显）" % (
            "添加" if added else "更新", account["name"], account["uid"] or "?"))
        print("配置：%s（权限 0600）" % target)
        print("继续运行本工具可添加下一个 Google 账号；国际版每天会自动用免费模型发一次 hello。")
        return 0
    except (RuntimeError, TimeoutError, OSError) as exc:
        print("登录失败：%s" % exc)
        return 1
    except KeyboardInterrupt:
        print("\n已取消")
        return 130


if __name__ == "__main__":
    sys.exit(main())
