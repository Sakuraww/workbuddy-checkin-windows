#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""计划任务的入口：无窗口运行一次签到，并把输出写进 checkin.log。

pythonw.exe 没有 stdout，所以这里先把 sys.stdout / sys.stderr 重定向到日志文件，
再用 runpy 执行原版的 checkin.py（业务逻辑一行没改）。
"""

from __future__ import annotations

import datetime
import runpy
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
LOG = HERE / "checkin.log"


def _trim_log() -> None:
    """日志超过 1 MB 时只保留尾部，避免常年运行后无限膨胀。"""
    try:
        if LOG.stat().st_size > 1024 * 1024:
            tail = LOG.read_bytes()[-256 * 1024:]
            LOG.write_bytes("...（已截断旧日志）...\n".encode("utf-8") + tail)
    except OSError:
        pass


def main() -> int:
    _trim_log()
    sys.path.insert(0, str(HERE))
    with LOG.open("a", encoding="utf-8", buffering=1) as handle:
        handle.write("\n===== %s 定时签到 =====\n" %
                     datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S"))
        handle.flush()
        sys.stdout = handle
        sys.stderr = handle
        sys.argv = [str(HERE / "checkin.py"), "--no-jitter"]
        try:
            runpy.run_path(str(HERE / "checkin.py"), run_name="__main__")
        except SystemExit as exc:
            return int(exc.code or 0)
        except Exception as exc:  # 计划任务里出异常也要留痕
            handle.write("未预期异常：%s: %s\n" % (type(exc).__name__, exc))
            return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
