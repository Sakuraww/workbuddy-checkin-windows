#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Windows 兼容层：UTF-8 控制台、无黑框子进程、剪贴板。

原版是 macOS 专用：默认终端 UTF-8、有 /usr/bin/openssl、有 pbcopy。
Windows 上这三点都不成立，所以统一在这里补齐，其它模块只依赖本文件。
"""

from __future__ import annotations

import locale
import os
import subprocess
import sys

IS_WINDOWS = sys.platform == "win32"

# pythonw.exe 启动的子进程不该弹黑色控制台窗口
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0) if IS_WINDOWS else 0


def ensure_utf8_stdio() -> None:
    """把 stdout/stderr 强制成 UTF-8，避免中文日志在 cp936 下乱码/报错。"""
    for stream in (sys.stdout, sys.stderr):
        if stream is None:
            continue
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except (AttributeError, ValueError, OSError):
            pass


def child_env(extra: dict | None = None) -> dict:
    """给子进程用的环境：强制 UTF-8，避免管道里中文被 cp936 编码。"""
    env = dict(os.environ)
    env["PYTHONUTF8"] = "1"
    env["PYTHONIOENCODING"] = "utf-8"
    if extra:
        env.update(extra)
    return env


def python_exe() -> str:
    """返回带控制台的 python.exe；从 pythonw.exe 启动时也能正确定位。"""
    exe = sys.executable or "python"
    if IS_WINDOWS and exe.lower().endswith("pythonw.exe"):
        candidate = exe[:-len("pythonw.exe")] + "python.exe"
        if os.path.isfile(candidate):
            return candidate
    return exe


def decode_cmd_output(data: bytes) -> str:
    """解码 schtasks / clip 等 Windows 命令的输出（中文系统是 GBK）。"""
    if not data:
        return ""
    for enc in ("utf-8", locale.getpreferredencoding(False) or "gbk", "gbk", "cp1252"):
        try:
            return data.decode(enc)
        except (UnicodeDecodeError, LookupError):
            continue
    return data.decode("utf-8", "replace")


def copy_to_clipboard(text: str) -> bool:
    """跨平台复制文本。macOS 用 pbcopy，Windows 用 clip.exe。"""
    try:
        if IS_WINDOWS:
            proc = subprocess.run(["clip"], input=text.encode("utf-8"),
                                  stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                  timeout=3, creationflags=NO_WINDOW)
        else:
            proc = subprocess.run(["pbcopy"], input=text.encode("utf-8"),
                                  stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                  timeout=3)
        return proc.returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False


def run_schtasks(args: list[str], timeout: int = 25):
    """执行 schtasks 并返回 (returncode, 解码后的 stdout+stderr)。"""
    try:
        proc = subprocess.run(["schtasks"] + args, capture_output=True,
                              timeout=timeout, creationflags=NO_WINDOW)
        text = decode_cmd_output((proc.stdout or b"") + (proc.stderr or b""))
        return proc.returncode, text.strip()
    except (OSError, subprocess.SubprocessError) as exc:
        return -1, str(exc)
