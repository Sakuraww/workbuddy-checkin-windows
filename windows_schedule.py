#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Windows 定时签到：计划任务优先，常驻定时兜底。

每天 09:05 / 12:05 / 15:05 / 18:05 / 21:05 各跑一次 checkin.py：
当天已完成的账号零请求跳过，失败的自动补签（逻辑在 checkin.py）。

两种模式：
  1) task     —— Windows 计划任务。关掉控制台也照常运行，不需要管理员权限。
                 用 schtasks.exe 创建；如果系统策略禁止调用它，自动降级到模式 2。
  2) resident —— 控制台进程内的常驻定时器 + 开机自启的隐藏后台实例。
                 不依赖任何系统命令，登录 Windows 后即可全天生效。
"""

from __future__ import annotations

import datetime
import json
import os
import sys
import time
from pathlib import Path
from xml.sax.saxutils import escape

import win_compat

TASK_NAME = "WorkBuddyDailyCheckin"
TIMES = ("09:05", "12:05", "15:05", "18:05", "21:05")
DESCRIPTION = "WorkBuddy 每日签到（09:05/12:05/15:05/18:05/21:05）"

HERE = Path(__file__).resolve().parent
RESIDENT_FLAG = HERE / ".resident_schedule.json"
SLOTS_FILE = HERE / ".resident_slots.json"
STARTUP_NAME = "WorkBuddyCheckin.vbs"

_TASK_CACHE = {
    "at": 0.0,
    "value": False,
    # 有些环境禁止调用 schtasks.exe；设 WB_DISABLE_SCHTASKS=1 可显式只用常驻模式
    "available": not (os.environ.get("WB_DISABLE_SCHTASKS") == "1"
                      or not win_compat.IS_WINDOWS),
}


# ────────────────────────── 计划任务（schtasks） ──────────────────────────
def pythonw_exe() -> str:
    """优先用 pythonw.exe，定时任务运行时不弹黑色控制台。"""
    exe = sys.executable or ""
    if exe.lower().endswith("python.exe"):
        candidate = exe[:-len("python.exe")] + "pythonw.exe"
        if os.path.isfile(candidate):
            return candidate
    return exe


def task_enabled() -> bool:
    """带 60 秒缓存；schtasks 被系统策略禁用后不再反复尝试。"""
    if not win_compat.IS_WINDOWS or not _TASK_CACHE["available"]:
        return False
    now = time.time()
    if now - _TASK_CACHE["at"] < 60.0:
        return _TASK_CACHE["value"]
    code, _ = win_compat.run_schtasks(["/Query", "/TN", TASK_NAME])
    _TASK_CACHE["at"] = now
    if code == -1:                       # 程序被安全策略拦截 / 不存在
        _TASK_CACHE["available"] = False
        _TASK_CACHE["value"] = False
    else:
        _TASK_CACHE["value"] = code == 0
    return _TASK_CACHE["value"]


def create_task(workdir: Path, runner: Path) -> tuple[bool, str]:
    if not win_compat.IS_WINDOWS or not _TASK_CACHE["available"]:
        return False, "计划任务命令不可用"
    workdir, runner = Path(workdir).resolve(), Path(runner).resolve()
    pyw = pythonw_exe()
    today = datetime.date.today().isoformat()
    triggers = "\n".join(
        """      <TimeTrigger>
        <StartBoundary>%sT%s:00</StartBoundary>
        <Enabled>true</Enabled>
        <ScheduleByDay><DaysInterval>1</DaysInterval></ScheduleByDay>
      </TimeTrigger>""" % (today, t)
        for t in TIMES
    )
    xml = """<?xml version="1.0" encoding="UTF-16"?>
<Task version="1.2" xmlns="http://schemas.microsoft.com/windows/2004/02/mit/task">
  <RegistrationInfo>
    <Description>%s</Description>
    <Author>WorkBuddy Checkin (Windows port)</Author>
  </RegistrationInfo>
  <Triggers>
%s
  </Triggers>
  <Principals>
    <Principal id="Author">
      <LogonType>InteractiveToken</LogonType>
      <RunLevel>LeastPrivilege</RunLevel>
    </Principal>
  </Principals>
  <Settings>
    <MultipleInstancesPolicy>IgnoreNew</MultipleInstancesPolicy>
    <DisallowStartIfOnBatteries>false</DisallowStartIfOnBatteries>
    <StopIfGoingOnBatteries>false</StopIfGoingOnBatteries>
    <AllowHardTerminate>true</AllowHardTerminate>
    <StartWhenAvailable>true</StartWhenAvailable>
    <RunOnlyIfNetworkAvailable>false</RunOnlyIfNetworkAvailable>
    <AllowStartOnDemand>true</AllowStartOnDemand>
    <Enabled>true</Enabled>
    <Hidden>false</Hidden>
    <WakeToRun>false</WakeToRun>
    <ExecutionTimeLimit>PT1H</ExecutionTimeLimit>
    <Priority>7</Priority>
  </Settings>
  <Actions Context="Author">
    <Exec>
      <Command>%s</Command>
      <Arguments>"%s"</Arguments>
      <WorkingDirectory>%s</WorkingDirectory>
    </Exec>
  </Actions>
</Task>
""" % (escape(DESCRIPTION), triggers, escape(pyw), escape(str(runner)), escape(str(workdir)))

    xml_path = workdir / "_scheduled_task.xml"
    xml_path.write_text(xml, encoding="utf-16")   # schtasks /XML 要求 UTF-16
    code, out = win_compat.run_schtasks(["/Create", "/TN", TASK_NAME,
                                         "/XML", str(xml_path), "/F"])
    try:
        xml_path.unlink()
    except OSError:
        pass
    if code == -1:
        _TASK_CACHE["available"] = False
    if code == 0:
        _TASK_CACHE.update(at=time.time(), value=True, available=True)
        return True, "已创建计划任务"
    return False, out[-200:] or "创建失败"


def delete_task() -> tuple[bool, str]:
    if not win_compat.IS_WINDOWS or not _TASK_CACHE["available"]:
        return True, "无需删除"
    if not task_enabled():
        return True, "没有计划任务"
    code, out = win_compat.run_schtasks(["/Delete", "/TN", TASK_NAME, "/F"])
    _TASK_CACHE.update(at=0.0, value=False)
    if code == 0:
        return True, "计划任务已删除"
    return False, out[-200:] or "删除失败"


# ────────────────────────── 常驻定时（兜底） ──────────────────────────
def resident_enabled() -> bool:
    try:
        return bool(json.loads(RESIDENT_FLAG.read_text(encoding="utf-8")).get("enabled"))
    except (OSError, ValueError):
        return False


def set_resident(enabled: bool) -> None:
    try:
        RESIDENT_FLAG.write_text(json.dumps({"enabled": bool(enabled)}), encoding="utf-8")
    except OSError:
        pass


def last_slot() -> str:
    try:
        return str(json.loads(SLOTS_FILE.read_text(encoding="utf-8")).get("last") or "")
    except (OSError, ValueError):
        return ""


def mark_slot(slot: str) -> None:
    try:
        SLOTS_FILE.write_text(json.dumps({"last": slot}), encoding="utf-8")
    except OSError:
        pass


def startup_path() -> Path | None:
    root = os.environ.get("APPDATA")
    if not root:
        return None
    return (Path(root) / "Microsoft" / "Windows" / "Start Menu" / "Programs"
            / "Startup" / STARTUP_NAME)


def install_startup() -> bool:
    """开机静默启动一个后台控制台实例，让常驻定时全天有效。

    .vbs 用 UTF-16 写，避免中文路径在 ANSI 脚本里乱码；窗口样式 0 = 完全隐藏。
    """
    path = startup_path()
    if not path:
        return False
    script = ('Set sh = CreateObject("WScript.Shell")\r\n'
              'sh.Run """%s"" ""%s"" --no-browser --resident", 0, False\r\n'
              % (pythonw_exe(), HERE / "server.py"))
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(script, encoding="utf-16")
        return True
    except OSError:
        return False


def remove_startup() -> None:
    path = startup_path()
    if path:
        try:
            path.unlink()
        except OSError:
            pass


# ────────────────────────── 对外统一接口 ──────────────────────────
def mode() -> str:
    if task_enabled():
        return "task"
    if resident_enabled():
        return "resident"
    return "off"


def is_enabled() -> bool:
    return mode() != "off"


def enable() -> tuple[bool, str, str]:
    """返回 (成功, 提示, 模式)。计划任务不可用就自动降级。"""
    ok, msg = create_task(HERE, HERE / "scheduled_run.pyw")
    if ok:
        set_resident(False)
        remove_startup()
        return True, "已启用定时（Windows 计划任务）：每天 " + " / ".join(TIMES) + " 自动检查", "task"
    set_resident(True)
    startup = install_startup()
    extra = "；已设置开机后台自启" if startup else "；请保持签到中心窗口打开"
    return True, ("计划任务不可用，已启用常驻定时：每天 " + " / ".join(TIMES)
                  + " 自动检查" + extra), "resident"


def disable() -> tuple[bool, str]:
    ok, msg = delete_task()
    set_resident(False)
    remove_startup()
    return ok, "已停用定时"


if __name__ == "__main__":
    win_compat.ensure_utf8_stdio()
    import argparse
    ap = argparse.ArgumentParser(description="Windows 定时签到开关")
    ap.add_argument("action", choices=("status", "enable", "disable"))
    args = ap.parse_args()
    if args.action == "status":
        print("定时：%s（模式 %s）" % ("已启用" if is_enabled() else "未启用", mode()))
    elif args.action == "enable":
        ok, msg, _ = enable()
        print(msg)
        sys.exit(0 if ok else 1)
    else:
        ok, msg = disable()
        print(msg)
        sys.exit(0 if ok else 1)
