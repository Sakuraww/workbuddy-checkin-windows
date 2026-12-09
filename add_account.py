#!/usr/bin/env python3
"""批量导入多个 WorkBuddy 账号到 accounts.json（全程不打印任何令牌）。

每个账号先用 workbuddy_login.py 短信登录，得到一行 手机号:AT:RT；
把所有行存进一个文本文件，再一条命令批量导入：

    python3 add_account.py --file tokens.txt
    # 或从管道/粘贴：
    cat tokens.txt | python3 add_account.py

也可省略备注，写成 AT:RT，会自动命名为 账号N。
按 name 去重：同名再次导入只更新令牌，不产生重复账号。
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

import win_compat

HERE = Path(__file__).resolve().parent
DATA_DIR = Path(os.environ.get("CHECKIN_DATA_DIR", str(HERE)))
DEFAULT_CONFIG = {
    "base_url": "https://www.codebuddy.cn",
    "start_jitter_seconds": 180,
    "account_gap_min": 5,
    "account_gap_max": 10,
    "accounts": [],
}


def write_config(path: Path, config: dict) -> None:
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(config, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    os.chmod(tmp, 0o600)
    os.replace(tmp, path)


def parse_line(line: str, seq: int):
    """返回 (account, error)。error 里绝不包含原始行内容，避免令牌回显。"""
    parts = [p.strip() for p in line.strip().split(":")]
    if len(parts) == 3:
        name, at, rt = parts
    elif len(parts) == 2:
        at, rt = parts
        name = "账号%d" % seq
    else:
        return None, "列数不对，应为 备注:AT:RT 或 AT:RT"
    if not name:
        name = "账号%d" % seq
    if not at.startswith("eyJ") or not rt.startswith("eyJ"):
        return None, "AT/RT 必须是 eyJ 开头的明文 JWT（可能是 $wbEncrypted 加密信封、被截断或粘了整段 JSON）"
    return {
        "platform": "workbuddy",
        "name": name,
        "access_token": at,
        "refresh_token": rt,
        "uid": "",
        "enterprise_id": "",
        "domain": "",
    }, None


def main() -> int:
    win_compat.ensure_utf8_stdio()
    parser = argparse.ArgumentParser(description="批量导入 WorkBuddy 多账号令牌")
    parser.add_argument("--config", default=str(DATA_DIR / "accounts.json"), help="账号配置文件路径")
    parser.add_argument("--file", help="令牌文本文件路径；不传则从标准输入读取")
    parser.add_argument("--dry-run", action="store_true", help="只校验格式，不写入配置")
    args = parser.parse_args()

    if args.file:
        try:
            text = Path(args.file).expanduser().read_text(encoding="utf-8")
        except OSError as exc:
            print("读取令牌文件失败：%s" % exc)
            return 2
    else:
        if sys.stdin.isatty():
            print("请粘贴令牌行（每行 备注:AT:RT），结束后按 Ctrl-D：")
        text = sys.stdin.read()

    lines = [line for line in text.splitlines() if line.strip() and not line.strip().startswith("#")]
    if not lines:
        print("没有读到任何令牌行")
        return 2

    parsed, bad = [], 0
    for i, line in enumerate(lines, 1):
        account, error = parse_line(line, i)
        if error:
            print("  第 %d 行跳过：%s" % (i, error))
            bad += 1
        else:
            parsed.append(account)
    if not parsed:
        print("没有有效账号，未写入配置")
        return 2

    if args.dry_run:
        for account in parsed:
            print("  校验通过：%s" % account["name"])
        print("共 %d 个有效账号（dry-run，未写入）" % len(parsed))
        return 0

    config_path = Path(args.config).expanduser().resolve()
    if config_path.exists():
        try:
            config = json.loads(config_path.read_text(encoding="utf-8"))
        except (ValueError, OSError) as exc:
            print("配置读取失败：%s" % exc)
            return 2
    else:
        config = dict(DEFAULT_CONFIG)
        config["accounts"] = []
    config.setdefault("accounts", [])

    # 按 (平台, 备注名) 去重：不同平台同名账号互不覆盖
    by_key = {(a.get("platform") or "workbuddy", a.get("name")): a
              for a in config["accounts"] if a.get("name")}
    for account in parsed:
        key = (account["platform"], account["name"])
        if key in by_key:
            by_key[key]["access_token"] = account["access_token"]
            by_key[key]["refresh_token"] = account["refresh_token"]
            print("  更新 %s" % account["name"])
        else:
            config["accounts"].append(account)
            by_key[key] = account
            print("  新增 %s" % account["name"])

    write_config(config_path, config)
    print("完成：配置共 %d 个账号，已写入 %s（权限 0600），跳过 %d 行" %
          (len(config["accounts"]), config_path, bad))
    return 0


if __name__ == "__main__":
    sys.exit(main())
