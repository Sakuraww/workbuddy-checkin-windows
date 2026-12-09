#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""纯标准库 AES-128-CBC 解密（替代 macOS 的 /usr/bin/openssl）。

Trae 客户端把登录态AES加密后放进 storage.json，原版调用本机 openssl 解密。
Windows 默认没有 openssl，所以这里内置一份最小实现，只做解密、不做加密，
零第三方依赖。解密后仍由 trae_auth.py 做 SHA-512 校验，结果不可信就拒绝。
"""

from __future__ import annotations

_SBOX_HEX = """
63 7c 77 7b f2 6b 6f c5 30 01 67 2b fe d7 ab 76
ca 82 c9 7d fa 59 47 f0 ad d4 a2 af 9c a4 72 c0
b7 fd 93 26 36 3f f7 cc 34 a5 e5 f1 71 d8 31 15
04 c7 23 c3 18 96 05 9a 07 12 80 e2 eb 27 b2 75
09 83 2c 1a 1b 6e 5a a0 52 3b d6 b3 29 e3 2f 84
53 d1 00 ed 20 fc b1 5b 6a cb be 39 4a 4c 58 cf
d0 ef aa fb 43 4d 33 85 45 f9 02 7f 50 3c 9f a8
51 a3 40 8f 92 9d 38 f5 bc b6 da 21 10 ff f3 d2
cd 0c 13 ec 5f 97 44 17 c4 a7 7e 3d 64 5d 19 73
60 81 4f dc 22 2a 90 88 46 ee b8 14 de 5e 0b db
e0 32 3a 0a 49 06 24 5c c2 d3 ac 62 91 95 e4 79
e7 c8 37 6d 8d d5 4e a9 6c 56 f4 ea 65 7a ae 08
ba 78 25 2e 1c a6 b4 c6 e8 dd 74 1f 4b bd 8b 8a
70 3e b5 66 48 03 f6 0e 61 35 57 b9 86 c1 1d 9e
e1 f8 98 11 69 d9 8e 94 9b 1e 87 e9 ce 55 28 df
8c a1 89 0d bf e6 42 68 41 99 2d 0f b0 54 bb 16
"""
SBOX = bytes(int(x, 16) for x in _SBOX_HEX.split())
INV_SBOX = bytearray(256)
for _i, _v in enumerate(SBOX):
    INV_SBOX[_v] = _i
INV_SBOX = bytes(INV_SBOX)

RCON = (0x01, 0x02, 0x04, 0x08, 0x10, 0x20, 0x40, 0x80, 0x1B, 0x36)


def _xtime(a: int) -> int:
    a <<= 1
    if a & 0x100:
        a ^= 0x11B
    return a & 0xFF


def _gmul(a: int, b: int) -> int:
    out = 0
    for _ in range(8):
        if b & 1:
            out ^= a
        a = _xtime(a)
        b >>= 1
    return out & 0xFF


def _expand_key(key: bytes) -> list[list[int]]:
    if len(key) != 16:
        raise ValueError("AES-128 需要 16 字节密钥")
    words = [list(key[i:i + 4]) for i in range(0, 16, 4)]
    for i in range(4, 44):
        t = list(words[i - 1])
        if i % 4 == 0:
            t = t[1:] + t[:1]                     # RotWord
            t = [SBOX[b] for b in t]              # SubWord
            t[0] ^= RCON[i // 4 - 1]
        words.append([words[i - 4][j] ^ t[j] for j in range(4)])
    return words


def _inv_shift_rows(s: list[list[int]]) -> None:
    for r in range(1, 4):
        s[r] = [s[r][(c - r) % 4] for c in range(4)]


def _inv_sub_bytes(s: list[list[int]]) -> None:
    for r in range(4):
        for c in range(4):
            s[r][c] = INV_SBOX[s[r][c]]


def _add_round_key(s: list[list[int]], words, base: int) -> None:
    for c in range(4):
        w = words[base + c]
        for r in range(4):
            s[r][c] ^= w[r]


def _inv_mix_columns(s: list[list[int]]) -> None:
    for c in range(4):
        col = [s[r][c] for r in range(4)]
        for r, coeffs in enumerate((
            (14, 11, 13, 9),
            (9, 14, 11, 13),
            (13, 9, 14, 11),
            (11, 13, 9, 14),
        )):
            s[r][c] = (_gmul(col[0], coeffs[0]) ^ _gmul(col[1], coeffs[1])
                       ^ _gmul(col[2], coeffs[2]) ^ _gmul(col[3], coeffs[3]))


def decrypt_block(block: bytes, words) -> bytes:
    if len(block) != 16:
        raise ValueError("密文块长度必须是 16")
    # AES 状态是列优先：state[r][c] = block[r + 4*c]
    s = [[block[r + 4 * c] for c in range(4)] for r in range(4)]
    _add_round_key(s, words, 40)
    for rnd in range(9, 0, -1):
        _inv_shift_rows(s)
        _inv_sub_bytes(s)
        _add_round_key(s, words, rnd * 4)
        _inv_mix_columns(s)
    _inv_shift_rows(s)
    _inv_sub_bytes(s)
    _add_round_key(s, words, 0)
    return bytes(s[r][c] for c in range(4) for r in range(4))


def decrypt_cbc(ciphertext: bytes, key: bytes, iv: bytes,
                keep_padding: bool = True) -> bytes:
    """AES-128-CBC 解密。keep_padding=True 时保留 PKCS#7 填充字节（原版行为）。"""
    if len(ciphertext) % 16:
        raise ValueError("密文长度必须是 16 的倍数")
    words = _expand_key(key)
    prev = iv
    out = bytearray()
    for i in range(0, len(ciphertext), 16):
        block = ciphertext[i:i + 16]
        plain = decrypt_block(block, words)
        out.extend(a ^ b for a, b in zip(plain, prev))
        prev = block
    if keep_padding:
        return bytes(out)
    pad = out[-1] if out else 0
    return bytes(out[:-pad]) if 1 <= pad <= 16 else bytes(out)


if __name__ == "__main__":
    # NIST SP 800-38A AES-128-CBC 前两块，验证实现正确
    k = bytes.fromhex("2b7e151628aed2a6abf7158809cf4f3c")
    v = bytes.fromhex("000102030405060708090a0b0c0d0e0f")
    c = bytes.fromhex("7649abac8119b246cee98e9b12e9197d"
                      "5086cb9b507219ee95db113a917678b2")
    p = bytes.fromhex("6bc1bee22e409f96e93d7e117393172a"
                      "ae2d8a571e03ac9c9eb76fac45af8e51")
    assert decrypt_cbc(c, k, v) == p, "AES self-test FAILED"
    print("AES-128-CBC self-test OK")
