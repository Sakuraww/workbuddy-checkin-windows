#!/usr/bin/env python3
"""多平台每日签到（WorkBuddy / WorkBuddy AI 国际版 / Trae），零第三方依赖。

平台差异全部收在 providers.py；这里只负责：读配置、按平台派发、幂等缓存、
多账号错峰、令牌写回。

连签奖励不需要单独领：WorkBuddy 连续第 7 天的积分由 daily-checkin 在签到时下发。

国际版多一条「每日活跃」链：用 0 积分模型发一次 hello，当天才算活跃、次日才发
30/50 积分。所以它每天必须跑一次保活，即使签到活动没开或奖励已经领过；
本地缓存因此分两层（签到已处理 / 保活已完成），保活没成的账号会留到下次重试。

用法：
  python3 checkin.py [--dry-run] [--no-jitter] [--no-start-jitter] [--force] [--config PATH]
  python3 checkin.py --list-platforms
"""

from __future__ import annotations

import argparse
import json
import os
import random
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

import providers
import win_compat

HERE = Path(__file__).resolve().parent
DATA_DIR = Path(os.environ.get("CHECKIN_DATA_DIR", str(HERE)))
DATA_DIR.mkdir(parents=True, exist_ok=True)
STATE_FILE = DATA_DIR / ".checkin_state.json"
# 积分缓存单独一个文件：签到状态每天清空，余额要跨天保留才有意义
BALANCE_FILE = DATA_DIR / ".checkin_balance.json"


def save_config(path: Path, config: dict) -> None:
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(config, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    os.chmod(tmp, 0o600)
    os.replace(tmp, path)


def beijing_today() -> str:
    """服务端按 UTC+8 自然日判定「今天」，避免 UTC 机器上算错一天。"""
    return (datetime.now(timezone.utc) + timedelta(hours=8)).date().isoformat()


def load_state(force: bool = False) -> dict:
    empty = {"date": beijing_today(), "done": {}}
    if force:
        return empty
    try:
        data = json.loads(STATE_FILE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return empty
    if data.get("date") != beijing_today():
        return empty
    data.setdefault("done", {})
    return data


def mark_done(state: dict, key: str, credit=None, streak=None, platform=None, **extra) -> None:
    """记录当天进度。已存在的记录只刷新时间与 extra 字段，不抹掉之前的积分等信息。

    国际版会在「签到完成」和「保活完成」两个时点各写一次，所以用合并语义。
    """
    state["date"] = beijing_today()
    now = datetime.now()
    entry = state.setdefault("done", {}).setdefault(key, {
        "credit": credit,
        "streak": streak,
        "platform": platform,
        "at": now.strftime("%H:%M:%S"),
    })
    entry["at"] = now.strftime("%H:%M:%S")
    entry["updated_at"] = now.strftime("%Y-%m-%d %H:%M:%S")   # 界面「上次签到」用
    entry.update(extra)
    tmp = STATE_FILE.with_suffix(STATE_FILE.suffix + ".tmp")
    tmp.write_text(json.dumps(state, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    os.chmod(tmp, 0o600)
    os.replace(tmp, STATE_FILE)


def load_balances() -> dict:
    """积分缓存：{"updated": ..., "accounts": {key: {balance, gain, date, ...}}}"""
    try:
        data = json.loads(BALANCE_FILE.read_text(encoding="utf-8"))
        if isinstance(data.get("accounts"), dict):
            return data
    except (OSError, ValueError):
        pass
    return {"accounts": {}}


def save_balances(data: dict) -> None:
    data["updated"] = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    tmp = BALANCE_FILE.with_suffix(BALANCE_FILE.suffix + ".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    os.chmod(tmp, 0o600)
    os.replace(tmp, BALANCE_FILE)


def record_balance(account, index, config, gain=None) -> None:
    """查一次余额写进缓存，顺便记下今天到账的积分。

    余额只是展示用：任何异常都吞掉，绝不能让一次查询失败影响签到结果。
    gain 用「覆盖」而不是累加，重复跑同一天不会把 +100 记成 +300。
    """
    if not account.get("access_token"):
        return
    key = state_key(account, index)
    prov = providers.provider_for(account)
    value = None
    try:
        value = prov.balance(account, providers.base_url_for(account, config))
    except Exception:
        value = None

    data = load_balances()
    entry = data["accounts"].setdefault(key, {})
    entry["platform"] = prov.key
    today = beijing_today()
    if value is not None:
        prev = entry.get("balance")
        prev_date = entry.get("date")
        # 换天时把上一次的余额留作基准，用来推算今天到账了多少
        if prev is not None and prev_date and prev_date != today:
            entry["prev_balance"] = prev
            entry["prev_date"] = prev_date
        entry["balance"] = value
        entry["date"] = today
        entry["at"] = datetime.now().strftime("%H:%M:%S")
        # 顺手记下「最近一批积分哪天过期、过期多少分」，界面表格要用。
        # 平台没有积分包接口（Trae）或查询失败时留空，下次刷新再补。
        try:
            expiry = prov.expiry(account, providers.base_url_for(account, config))
        except Exception:
            expiry = None
        if expiry:
            entry["expire_at"] = expiry.get("at")
            entry["expire_credits"] = expiry.get("credits")
            entry["expire_count"] = expiry.get("count")
        else:
            entry.pop("expire_at", None)
            entry.pop("expire_credits", None)
            entry.pop("expire_count", None)
        # 平台不返回到账金额时（国际版次日发放、Trae 无接口），
        # 用「今天余额 − 上次余额」兜底，否则界面「今日+」永远是「—」。
        # 每天只推一次，避免中途用掉积分把数字越刷越小。
        if (gain is None and entry.get("gain_date") != today
                and entry.get("prev_date") not in (None, today)):
            delta = round(value - float(entry.get("prev_balance") or 0), 2)
            if abs(delta) >= 0.005:
                entry["gain"] = delta
                entry["gain_date"] = today
                entry["gain_inferred"] = True
    if gain is not None:
        entry["gain"] = round(float(gain), 2)
        entry["gain_date"] = today
        entry.pop("gain_inferred", None)
    save_balances(data)


def balance_only(config, config_path, accounts) -> int:
    """只查余额，不签到。界面的「刷新积分」走这里。

    顺带把当天已记录的到账积分回填进缓存，这样即使今天已经签过，
    打开界面也能看到「今日 +100」而不是空白。
    """
    failures = 0
    totals = {}
    state = load_state()
    for i, account in enumerate(accounts, 1):
        prov = providers.provider_for(account)
        label = label_of(account, i)
        if not account.get("access_token"):
            print("  [%s/%s] 跳过：缺少令牌" % (prov.label, label))
            failures += 1
            continue
        done = state.get("done", {}).get(state_key(account, i)) or {}
        record_balance(account, i, config, gain=done.get("credit"))
        entry = load_balances()["accounts"].get(state_key(account, i)) or {}
        value = entry.get("balance")
        gain = entry.get("gain") if entry.get("gain_date") == beijing_today() else None
        suffix = ""
        if gain:
            suffix = "，今日 %s%s%s" % (
                "+" if gain > 0 else "−", fmt_credits(abs(gain)),
                "（按余额变化推算）" if entry.get("gain_inferred") else "")
        if entry.get("expire_at"):
            suffix += "，最近 %s 过期 %s 分" % (entry["expire_at"][5:],
                                              fmt_credits(entry.get("expire_credits")))
        if value is None:
            if prov.has_balance:
                print("  [%s/%s] 余额查询失败（令牌可能已失效）%s" % (prov.label, label, suffix))
                failures += 1
            else:
                print("  [%s/%s] 该平台无公开余额接口，只记录到账%s"
                      % (prov.label, label, suffix or "（今日暂无）"))
            continue
        totals[prov.label] = round(totals.get(prov.label, 0) + value, 2)
        print("  [%s/%s] 当前积分 %s%s" % (prov.label, label, fmt_credits(value), suffix))

    if totals:
        print("积分合计：" + " · ".join("%s %s" % (k, fmt_credits(v))
                                        for k, v in totals.items()))
    return 1 if failures else 0


def fmt_credits(value) -> str:
    """整数不带小数点，小数保留两位——积分通常整数，但限免模型会扣出零头。"""
    if value is None:
        return "—"
    number = float(value)
    if abs(number - round(number)) < 0.005:
        return "%d" % round(number)
    return "%.2f" % number


def label_of(account, index: int) -> str:
    return account.get("name") or "%s-%d" % (providers.LABELS[providers.key_of(account)], index)


def state_key(account, index: int) -> str:
    return "%s:%s" % (providers.key_of(account), label_of(account, index))


def process(account, index, config, config_path, state, force=False) -> bool:
    """按平台派发：国际版走「领取 + 每日保活」编排，其余走标准签到。"""
    if hasattr(providers.provider_for(account), "keepalive"):
        return _process_with_keepalive(account, index, config, config_path, state, force)
    return _process(account, index, config, config_path, state, force)


def _process(account, index, config, config_path, state, force=False) -> bool:
    label = label_of(account, index)
    key = state_key(account, index)
    prov = providers.provider_for(account)
    base_url = providers.base_url_for(account, config)
    tag = "%s/%s" % (prov.label, label)

    if not account.get("access_token"):
        print("  [%s] 跳过：缺少 access_token" % tag)
        return False

    if not force and key in state.get("done", {}):
        print("  [%s] 今日已完成（本地记录，零请求跳过）" % tag)
        return True

    status, error = prov.status(account, base_url)
    refreshed = False
    if error and error.get("token_expired"):
        print("  [%s] 令牌过期，尝试自动续期..." % tag)
        if prov.refresh(account, base_url):
            refreshed = True
            status, error = prov.status(account, base_url)
        else:
            print("  [%s] 续期失败：请重新登录取令牌" % tag)
            return False

    if error:
        print("  [%s] 查询状态失败：%s" % (tag, error.get("error", "unknown")))
        return False

    if not status["active"]:
        print("  [%s] 活动未开启，跳过" % tag)
        return True

    if status["checked"]:
        extra = ""
        if status.get("bonus"):
            extra = "，%s %s 分" % (prov.bonus_label, status["bonus"])
        streak = "，连续 %d 天" % status["streak"] if status.get("streak") else ""
        print("  [%s] 今日已签到%s%s" % (tag, streak, extra))
        # Trae 的 status 会带回今天的奖励额度，顺手记成「今日到账」，别丢
        mark_done(state, key, credit=status.get("credit"),
                  streak=status.get("streak"), platform=prov.key)
        if refreshed:
            save_config(config_path, config)
        return True

    result = prov.checkin(account, base_url)
    if result.get("token_expired"):
        if prov.refresh(account, base_url):
            refreshed = True
            result = prov.checkin(account, base_url)
        else:
            print("  [%s] 签到失败：令牌失效且续期失败" % tag)
            return False

    if result.get("already"):
        print("  [%s] 今日已签到（服务端判定）" % tag)
        mark_done(state, key, platform=prov.key)
        if refreshed:
            save_config(config_path, config)
        return True

    if not result.get("ok"):
        print("  [%s] 签到失败：%s" % (tag, result.get("error", "unknown")))
        return False

    detail = []
    if result.get("credit") is not None:
        detail.append("+%s 积分" % result["credit"])
    if result.get("streak"):
        detail.append("连续 %d 天" % result["streak"])
    bonus = "  ← %s" % prov.bonus_label if result.get("bonus") else ""
    print("  [%s] 签到成功：%s%s" % (tag, "，".join(detail) or "完成", bonus))
    mark_done(state, key, credit=result.get("credit"),
              streak=result.get("streak"), platform=prov.key)

    if refreshed:
        save_config(config_path, config)
        print("  [%s] 新令牌已写回配置" % tag)
    return True


def _process_with_keepalive(account, index, config, config_path, state, force=False) -> bool:
    """国际版：有活动档期才领取 + 每天一次免费模型保活（两者分开报告）。

    key in done 表示「签到环节已处理」，done[key]["keepalive"] 表示「今天的模型
    调用已完成」。后者没完成时，即使奖励已领过也要继续跑保活并让定时任务重试。
    """
    label = label_of(account, index)
    key = state_key(account, index)
    prov = providers.provider_for(account)
    base_url = providers.base_url_for(account, config)
    tag = "%s/%s" % (prov.label, label)

    if not account.get("access_token"):
        print("  [%s] 跳过：缺少 access_token" % tag)
        return False

    done = state.get("done", {}).get(key) or {}
    claim_done = key in state.get("done", {}) and not force
    keep_done = bool(done.get("keepalive"))

    if claim_done and keep_done and not force:
        print("  [%s] 今日已完成（签到 + 保活，本地记录，零请求跳过）" % tag)
        return True

    refreshed = False
    ok = True

    if not claim_done:
        status, error = prov.status(account, base_url)
        if error and error.get("token_expired"):
            print("  [%s] 令牌过期，尝试自动续期..." % tag)
            if prov.refresh(account, base_url):
                refreshed = True
                status, error = prov.status(account, base_url)
            else:
                print("  [%s] 续期失败：请重新用 Google 授权登录取令牌" % tag)
                return False
        if error:
            print("  [%s] 查询状态失败：%s" % (tag, error.get("error", "unknown")))
            return False

        if not status["active"]:
            note = "当前无进行中的签到活动"
            print("  [%s] %s（保活照常执行）" % (tag, note))
            mark_done(state, key, platform=prov.key, note=note, keepalive=False)
        elif status["checked"]:
            note = "今日已签到"
            print("  [%s] %s（保活照常执行）" % (tag, note))
            mark_done(state, key, streak=status.get("streak"), platform=prov.key,
                      note=note, keepalive=False)
        else:
            result = prov.checkin(account, base_url)
            if result.get("token_expired"):
                if prov.refresh(account, base_url):
                    refreshed = True
                    result = prov.checkin(account, base_url)
                else:
                    print("  [%s] 签到失败：令牌失效且续期失败" % tag)
                    return False
            if result.get("ok"):
                credit = result.get("credit")
                note = "签到成功%s" % (" +%s 积分" % credit if credit is not None else "")
                print("  [%s] %s" % (tag, note))
                mark_done(state, key, credit=credit, streak=result.get("streak"),
                          platform=prov.key, note=note, keepalive=False)
            elif result.get("already"):
                note = result.get("error") or "今日已签到"
                print("  [%s] %s（服务端判定）" % (tag, note))
                mark_done(state, key, platform=prov.key, note=note, keepalive=False)
            else:
                note = "签到失败：%s" % result.get("error", "unknown")
                print("  [%s] %s（继续尝试保活）" % (tag, note))
                mark_done(state, key, platform=prov.key, note=note, keepalive=False)
                ok = False

    if force or not keep_done:
        result = prov.keepalive(account, base_url, config)
        if result.get("token_expired") and prov.refresh(account, base_url):
            refreshed = True
            result = prov.keepalive(account, base_url, config)
        if result.get("ok"):
            print("  [%s] 保活成功：%s 模型收到「%s」（0 积分）"
                  % (tag, result.get("model"), result.get("message")))
            if result.get("warning"):
                print("  [%s] 警告：%s" % (tag, result["warning"]))
            mark_done(state, key, platform=prov.key, keepalive=True,
                      keepalive_model=result.get("model"))
        else:
            print("  [%s] 保活失败：%s（已试模型：%s），下次定时任务会重试"
                  % (tag, result.get("error"), ", ".join(result.get("tried") or [])))
            mark_done(state, key, platform=prov.key, keepalive=False)
            ok = False
    else:
        print("  [%s] 保活今日已完成（%s）" % (tag, done.get("keepalive_model") or "本地记录"))

    if refreshed:
        save_config(config_path, config)
        print("  [%s] 新令牌已写回配置" % tag)
    return ok


def main() -> int:
    win_compat.ensure_utf8_stdio()
    parser = argparse.ArgumentParser(description="多平台每日签到（WorkBuddy / WorkBuddy AI / Trae）")
    parser.add_argument("--config", default=str(DATA_DIR / "accounts.json"), help="账号配置文件路径")
    parser.add_argument("--dry-run", action="store_true", help="只检查配置，不联网、不签到")
    parser.add_argument("--no-jitter", action="store_true", help="关闭启动错峰与账号间随机间隔")
    parser.add_argument("--no-start-jitter", action="store_true",
                        help="只跳过启动错峰，保留账号间随机间隔（手动运行用）")
    parser.add_argument("--force", action="store_true", help="忽略当日缓存，强制重新检查")
    parser.add_argument("--balance-only", action="store_true",
                        help="只查询当前积分（不签到、不保活），供界面刷新积分用")
    parser.add_argument("--list-platforms", action="store_true", help="列出已支持平台")
    args = parser.parse_args()

    if args.list_platforms:
        for key, prov in providers.PROVIDERS.items():
            print("%-16s %s（默认域名 %s）" % (key, prov.label, prov.default_base))
        return 0

    config_path = Path(args.config).expanduser().resolve()
    if not config_path.exists():
        print("找不到配置文件：%s" % config_path)
        print("请在「WorkBuddy 签到中心」里添加账号，或用 add_account.py 批量导入")
        return 2

    try:
        config = json.loads(config_path.read_text(encoding="utf-8"))
    except (ValueError, OSError) as exc:
        print("配置文件读取失败：%s" % exc)
        return 2

    accounts = config.get("accounts") or []
    if not accounts:
        print("配置里没有账号")
        return 2

    if args.balance_only:
        print("[%s] 刷新积分 · %d 个账号" % (datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                                            len(accounts)))
        return balance_only(config, config_path, accounts)

    state = load_state(args.force)
    keys = [state_key(a, i) for i, a in enumerate(accounts, 1)]

    print("[%s] 签到 · %d 个账号" % (datetime.now().strftime("%Y-%m-%d %H:%M:%S"), len(accounts)))
    if args.dry_run:
        for i, (account, key) in enumerate(zip(accounts, keys), 1):
            tag = "%s/%s" % (providers.LABELS[providers.key_of(account)],
                             label_of(account, i))
            if key in state.get("done", {}) and not args.force:
                text = "今日已完成（本地记录）"
            elif account.get("access_token"):
                text = "已配置令牌"
            else:
                text = "缺少 access_token"
            print("  [%s] %s（dry-run，未联网）" % (tag, text))
        return 0

    def fully_done(account, key) -> bool:
        if key not in state.get("done", {}):
            return False
        # 国际版还要求当天的保活对话已完成，否则不能零请求退出
        if hasattr(providers.provider_for(account), "keepalive"):
            return bool(state["done"][key].get("keepalive"))
        return True

    if not args.force and all(fully_done(a, k) for a, k in zip(accounts, keys)):
        print("今日 %d 个账号均已完成（本地记录），零请求退出" % len(accounts))
        return 0

    if not args.no_jitter and not args.no_start_jitter:
        jitter = float(config.get("start_jitter_seconds", 180) or 0)
        if jitter > 0:
            delay = random.uniform(0, jitter)
            print("错峰等待 %.0f 秒（多账号避开请求高峰）..." % delay)
            time.sleep(delay)

    failures = 0
    for i, account in enumerate(accounts, 1):
        try:
            if not process(account, i, config, config_path, state, args.force):
                failures += 1
            # 签到后顺带记一次余额与今日到账，界面才有「当前积分 / 最新增加」可显示
            entry = state.get("done", {}).get(state_key(account, i)) or {}
            record_balance(account, i, config, gain=entry.get("credit"))
        except Exception as exc:  # 单个账号异常不影响其余账号
            print("  [账号%d] 未预期异常：%s: %s" % (i, type(exc).__name__, exc))
            failures += 1
        if i < len(accounts) and not args.no_jitter:
            gap_min = float(config.get("account_gap_min", 5) or 0)
            gap_max = float(config.get("account_gap_max", 10) or 0)
            if gap_max < gap_min:
                gap_max = gap_min
            if gap_max > 0:
                time.sleep(random.uniform(gap_min, gap_max))

    print("完成：成功 %d / 共 %d" % (len(accounts) - failures, len(accounts)))
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
