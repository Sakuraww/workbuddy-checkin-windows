#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""WorkBuddy 短信登录取令牌（零依赖加固版）。

基于 L0NE-6/WorkBuddy-Daily 的 workbuddy_login.py 改写，官方接口与输出格式一致：
  POST https://www.workbuddy.cn/v2/plugin/login/send-sms
  POST https://www.workbuddy.cn/v2/plugin/login/token

相对原版的本地加固（2026-11-07）：
  · 只用 Python 标准库，不再依赖 requests（本机 /usr/bin/python3 没装）
  · 默认恢复 TLS 证书校验；原版 verify=False + 屏蔽告警会让验证码和令牌可被中间人截获
  · 结果不再默认明文落盘；--append 写入的文件强制 0600，且终端不回显令牌
  · 不读取、不上传任何本机文件，只跟上面两个官方域名通信

用法：
  python3 workbuddy_login.py
  python3 workbuddy_login.py 13800000000
  python3 workbuddy_login.py --append tokens.txt          # 多账号推荐
  python3 workbuddy_login.py 13800000000 123456 --append tokens.txt

输出/追加一行：手机号:AT:RT
如遇证书链报错（企业代理等），可显式加 --insecure，不要默认关闭校验。
"""

from __future__ import annotations

import argparse
import base64
import datetime
import json
import os
import ssl
import sys
import urllib.error
import urllib.request
from pathlib import Path

import win_compat

BASE = "https://www.workbuddy.cn"
SEND_SMS_URL = BASE + "/v2/plugin/login/send-sms"
LOGIN_URL = BASE + "/v2/plugin/login/token"
USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/138.0.7204.251 Safari/537.36"
)


def make_context(insecure: bool):
    if not insecure:
        return ssl.create_default_context()
    ctx = ssl.create_default_context()
    ctx.check_hostname = False
    ctx.verify_mode = ssl.CERT_NONE
    return ctx


def post(url: str, payload: dict, context, extra_headers: dict | None = None) -> dict:
    headers = {
        "Content-Type": "application/json",
        "Accept": "application/json, text/plain, */*",
        "Origin": BASE,
        "Referer": BASE + "/",
        "User-Agent": USER_AGENT,
    }
    if extra_headers:
        headers.update(extra_headers)
    req = urllib.request.Request(
        url, data=json.dumps(payload).encode("utf-8"), headers=headers, method="POST"
    )
    try:
        with urllib.request.urlopen(req, timeout=30, context=context) as resp:
            return json.loads(resp.read().decode("utf-8", "replace"))
    except urllib.error.HTTPError as exc:
        raw = exc.read().decode("utf-8", "replace")
        try:
            return json.loads(raw)
        except ValueError:
            return {"code": -1, "msg": "HTTP %d（响应非 JSON）" % exc.code}
    except urllib.error.URLError as exc:
        hint = ""
        if "CERTIFICATE_VERIFY_FAILED" in str(exc.reason):
            hint = "  ← 证书校验失败；确认网络可信后才可加 --insecure"
        return {"code": -1, "msg": "网络/证书错误: %s%s" % (str(exc.reason)[:80], hint)}
    except (ValueError, OSError) as exc:
        return {"code": -1, "msg": str(exc)[:80]}


def jwt_payload(token: str) -> dict:
    try:
        part = token.split(".")[1]
        part += "=" * (4 - len(part) % 4)
        return json.loads(base64.urlsafe_b64decode(part))
    except Exception:
        return {}


def append_line(path: Path, line: str) -> None:
    with open(path, "a", encoding="utf-8") as handle:
        handle.write(line + "\n")
    os.chmod(path, 0o600)


# 官方返回的错误码对人几乎没有信息量，翻成能照着做的提示
ERROR_HINTS = (
    ("invalid_phone", "手机号格式不正确"),
    ("14705", "手机号格式不正确（请输入 11 位大陆手机号）"),
    ("10000", "验证码没发出去：号码格式不对，或该号码今天发送次数过多"),
    ("invalid_sms", "验证码不对或已过期，重新发一次"),
    ("expired", "验证码已过期，重新发一次"),
)


def friendly(message) -> str:
    text = str(message or "未知错误")
    for key, hint in ERROR_HINTS:
        if key in text:
            return "%s\n       原始返回：%s" % (hint, text[:80])
    return text[:120]


def main() -> int:
    win_compat.ensure_utf8_stdio()
    parser = argparse.ArgumentParser(description="WorkBuddy 短信登录取令牌")
    parser.add_argument("phone", nargs="?", help="手机号")
    parser.add_argument("sms_code", nargs="?", help="短信验证码")
    parser.add_argument("--append", metavar="FILE", help="把结果追加到文件（0600），终端不回显令牌")
    parser.add_argument("--insecure", action="store_true", help="关闭 TLS 证书校验（不推荐）")
    args = parser.parse_args()

    if args.insecure:
        print("⚠️  已关闭 TLS 证书校验，仅在确认网络环境可信时使用")
    context = make_context(args.insecure)

    print("=== WorkBuddy 短信登录取令牌 ===")
    print("目标：%s（仅此官方域名）" % BASE)
    phone = (args.phone or input("手机号: ")).strip()
    if not phone:
        print("手机号不能为空")
        return 1

    code = args.sms_code
    if not code:
        print("[1/3] 发送短信验证码 ...")
        result = post(SEND_SMS_URL, {"phone": phone}, context)
        if result.get("code") != 0:
            print("发送失败：%s" % friendly(result.get("msg")))
            return 1
        print("      已发送（有效期约 300 秒）")
        code = input("[2/3] 输入收到的验证码: ").strip()
        if not code:
            print("验证码不能为空")
            return 1
    else:
        print("[1/3] 使用命令行提供的验证码")

    print("[3/3] 提交登录 ...")
    result = post(LOGIN_URL, {"login_method": "phone", "phone": phone, "sms_code": code}, context)
    if result.get("code") != 0:
        print("登录失败：%s" % friendly(result.get("msg")))
        return 1

    data = result.get("data") or {}
    at = data.get("accessToken") or data.get("access_token") or ""
    rt = data.get("refreshToken") or data.get("refresh_token") or ""
    if not (at.startswith("eyJ") and rt.startswith("eyJ")):
        print("响应缺少有效的 accessToken / refreshToken")
        return 1

    payload = jwt_payload(at)
    exp = payload.get("exp", 0)
    exp_text = datetime.datetime.fromtimestamp(exp).strftime("%Y-%m-%d %H:%M") if exp else "?"
    print("登录成功：%s（AT 过期 %s）" % (payload.get("preferred_username") or phone, exp_text))

    line = "%s:%s:%s" % (phone, at, rt)
    if args.append:
        target = Path(args.append).expanduser()
        append_line(target, line)
        print("已追加到 %s（权限 0600，令牌未回显）" % target)
        print("提示：本工具不会轮换 refresh token，可继续为下一个账号运行。")
    else:
        print("\n" + "=" * 60)
        print(line)
        print("=" * 60)
        print("注意：上面这行含账号令牌，会留在终端回滚缓冲里，用完请清屏。")
    return 0


if __name__ == "__main__":
    sys.exit(main())
