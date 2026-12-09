#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""从本机 Trae 客户端读取登录态（只读，不修改客户端任何文件）。

Trae 把凭据加密放在 storage.json 的 iCubeAuthInfo://icube.cloudide 里：
  base64( 6 字节头 + 32 字节随机 + AES-128-CBC( sha512(明文) || 明文 ) )
密钥 = sha512( sha512(随机) + SALT )，前 16 字节做 key、后 16 字节做 IV。

Windows 版移除了对 /usr/bin/openssl 的依赖，改用内置的纯标准库
AES-128-CBC 实现（aes_cbc.py），并在解密后校验 SHA-512——
校验不过就当失败，绝不用未经验证的明文。

取到的字段：
  token            → accessToken（JWT）
  refreshToken     → 续期用
  expiredAt        → AT 过期时间
  account.username → 显示名
  iCubeAuthInfo://icube-dc:<数字> → 客户端真实设备号（签到必需）
"""

from __future__ import annotations

import base64
import hashlib
import json
import os
from pathlib import Path

import aes_cbc
import win_compat

SALT_A = bytes([82, 9, 106, 213, 48, 54, 165, 56, 191, 64, 163, 158, 129, 243, 215, 251,
                124, 227, 57, 130, 155, 47, 255, 135, 52, 142, 67, 68, 196, 222, 233, 203,
                84, 123, 148, 50, 166, 194, 35, 61, 238, 76, 149, 11, 66, 250, 195, 78,
                8, 46, 161, 102, 40, 217, 36, 178, 118, 91, 162, 73, 109, 139, 209, 37])
SALT_B = bytes([31, 221, 168, 51, 136, 7, 199, 49, 177, 18, 16, 89, 39, 128, 236, 95,
                96, 81, 127, 169, 25, 181, 74, 13, 45, 229, 122, 159, 147, 201, 156, 239,
                160, 224, 59, 77, 174, 42, 245, 176, 200, 235, 187, 60, 131, 83, 153, 97,
                23, 43, 4, 126, 186, 119, 214, 38, 225, 105, 20, 99, 85, 33, 12, 125])
SALT_C = bytes([191, 192, 216, 250, 122, 246, 220, 97, 31, 254, 98, 27, 8, 72, 71, 176,
                135, 99, 96, 18, 127, 101, 203, 104, 211, 102, 191, 125, 37, 72, 150, 156,
                51, 229, 121, 35, 17, 153, 141, 177, 110, 131, 150, 128, 172, 255, 254, 6,
                18, 140, 55, 62, 236, 249, 135, 64, 135, 12, 117, 4, 89, 149, 168, 209])
SALT_D = bytes([246, 204, 26, 232, 232, 70, 129, 109, 223, 146, 169, 242, 23, 241, 105, 145,
                50, 196, 165, 42, 254, 120, 3, 54, 244, 207, 209, 85, 53, 6, 138, 106,
                175, 148, 31, 204, 186, 186, 165, 182, 87, 142, 49, 10, 39, 110, 26, 154,
                86, 56, 173, 125, 18, 64, 198, 225, 99, 99, 83, 82, 191, 134, 76, 170])

SALTS = {
    "AES": bytes(a ^ b for a, b in zip(SALT_A, SALT_B)),
    "AES_PRIVATE": bytes(a ^ b for a, b in zip(SALT_C, SALT_D)),
}
HEADERS = {
    bytes([0x74, 0x63, 0x05, 0x10, 0x00, 0x00]): "AES",
    bytes([18, 57, 32, 32, 2, 3]): "AES_PRIVATE",
}
STORAGE_KEY = "iCubeAuthInfo://icube.cloudide"
APP_NAMES = ("Trae CN", "TRAE SOLO CN", "TRAE SOLO", "Trae")


def candidate_paths():
    home = Path.home()
    out = []
    lib = home / "Library" / "Application Support"
    for n in APP_NAMES:
        out.append(lib / n / "User" / "globalStorage" / "storage.json")
    # Windows 客户端：%APPDATA% / %LOCALAPPDATA% / 各版本 Code 兼容目录
    for var in ("APPDATA", "LOCALAPPDATA"):
        root = os.environ.get(var)
        if not root:
            continue
        for n in APP_NAMES:
            out.append(Path(root) / n / "User" / "globalStorage" / "storage.json")
            out.append(Path(root) / ("%s-data" % n) / "User" / "globalStorage" / "storage.json")
    for base in (home / ".config", home):
        for n in (".trae-cn", ".trae", "Trae CN", "TRAE SOLO CN"):
            out.append(base / n / "User" / "globalStorage" / "storage.json")
    return out


def find_storage():
    for p in candidate_paths():
        if p.is_file():
            return p
    return None


def _decrypt(blob_b64: str) -> str:
    raw = base64.b64decode(blob_b64.strip())
    header = raw[0:6]
    kind = HEADERS.get(header)
    if not kind:
        raise ValueError("未知加密头 %s（Trae 版本可能变了）" % header.hex())
    digest = hashlib.sha512(hashlib.sha512(raw[6:38]).digest() + SALTS[kind]).digest()
    key, iv = digest[0:16], digest[16:32]

    # 原版调用 /usr/bin/openssl；Windows 默认没有，改用内置纯 Python 实现。
    plain = aes_cbc.decrypt_cbc(raw[38:], key, iv)
    stored_hash, body = plain[0:64], plain[64:]
    pad = body[-1] if body else 0
    body = body[:-pad] if 1 <= pad <= 16 else body.rstrip(b"\x00").rstrip()
    if stored_hash != hashlib.sha512(body).digest():
        raise ValueError("SHA-512 校验失败，解密结果不可信")
    return body.decode("utf-8")


def device_id_of(storage: dict) -> str:
    for key, value in storage.items():
        if key.startswith("iCubeAuthInfo://icube-dc:"):
            candidate = key.split(":")[-1].strip()
            if candidate.isdigit() and 12 <= len(candidate) <= 20:
                return candidate
        elif key.rstrip(":") == "iCubeAuthInfo://icube-dc":
            text = str(value).strip()
            if text.isdigit():
                return text
    return ""


def load(storage_path=None) -> dict:
    """返回可直接写进 accounts.json 的 Trae 账号信息。"""
    path = Path(storage_path) if storage_path else find_storage()
    if not path or not Path(path).is_file():
        raise FileNotFoundError(
            "没找到 Trae 客户端的 storage.json。请先打开一次 Trae CN 并登录，"
            "或手动指定路径。"
        )
    storage = json.loads(Path(path).read_text(encoding="utf-8"))
    blob = (storage.get(STORAGE_KEY) or "").strip()
    if not blob:
        raise ValueError("storage.json 里没有登录凭据，请先在 Trae 客户端里登录")
    cred = json.loads(blob) if blob.startswith("{") else json.loads(_decrypt(blob))

    token = cred.get("token") or ""
    if not token:
        raise ValueError("解密后没有 accessToken")
    account = cred.get("account") or {}
    return {
        "platform": "trae",
        "name": account.get("username") or ("Trae-%s" % cred.get("userId", "")[-6:]),
        "access_token": token,
        "refresh_token": cred.get("refreshToken") or "",
        "device_id": device_id_of(storage),
        "uid": str(cred.get("userId") or ""),
        "region": (cred.get("userRegion") or {}).get("region") or "CN",
        "base_url": cred.get("host") or "https://api.trae.cn",
        "expires_at": cred.get("expiredAt") or "",
        "source": "local",
        "storage_path": str(path),
    }


if __name__ == "__main__":
    win_compat.ensure_utf8_stdio()
    try:
        info = load()
    except Exception as exc:
        print("读取 Trae 登录态失败：%s" % exc)
        print("请先安装并登录 Trae CN；或在签到中心点「导入本机 Trae 账号」。")
        raise SystemExit(1)
    safe = {k: ("<%d 字符>" % len(str(v)) if k in ("access_token", "refresh_token") else v)
            for k, v in info.items()}
    print(json.dumps(safe, ensure_ascii=False, indent=2))
