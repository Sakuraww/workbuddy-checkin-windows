#!/usr/bin/env python3
"""签到中心图形控制台（tkinter 备用界面，零第三方依赖）。

一个窗口内完成：账号管理（短信登录 / Google 授权 / 本机 Trae 导入）、
立即签到、定时开关、运行状态与日志。
不显示、不记录、不回显任何 access_token / refresh_token。

启动：双击 签到中心.app，或 /usr/bin/python3 app.py
"""

from __future__ import annotations

import json
import os
import plistlib

os.environ.setdefault("TK_SILENCE_DEPRECATION", "1")

import queue
import subprocess
import sys
import threading
import tkinter as tk
import tkinter.font as tkfont
from datetime import datetime, timedelta, timezone
from pathlib import Path
from tkinter import messagebox, ttk

try:                      # 液态玻璃背景要用 PIL 画模糊壁纸，没装就自动退回纯色
    from PIL import Image, ImageDraw, ImageFilter, ImageTk
    HAS_PIL = True
except Exception:         # pragma: no cover - 环境缺 Pillow 时的兜底
    HAS_PIL = False

import providers
import trae_auth
import workbuddy_intl_login as wil
import workbuddy_login as wl

# 余额缓存与积分格式化只在 checkin.py 里维护一份，界面直接复用，避免两套口径
import checkin as checkin_core

HERE = Path(__file__).resolve().parent
# 数据写在用户目录，保证应用装入 /Applications 后仍可读写
DATA_DIR = Path(os.environ.get("CHECKIN_DATA_DIR", str(HERE)))
DATA_DIR.mkdir(parents=True, exist_ok=True)
CONFIG = DATA_DIR / "accounts.json"
TOKENS = DATA_DIR / "tokens.txt"
STATE_FILE = DATA_DIR / ".checkin_state.json"
PLIST_SRC = HERE / "local.checkin-center.daily.plist.example"
PLIST_DST = Path.home() / "Library/LaunchAgents" / "local.checkin-center.daily.plist"
LABEL = "local.checkin-center.daily"
# 用当前解释器跑子进程：系统自带 Tk 8.5 已损坏，但 checkin/add_account 是无界面脚本，
# 交给同一个解释器可避免两套环境混用。
PYTHON = sys.executable or "/usr/bin/python3"

# 显式配色：系统自带 Tk 只有 8.5，aqua 主题在 macOS 深色模式下会把控件
# 画成黑底黑字（整窗空白），因此统一用 clam 主题 + 自带配色，与系统外观解耦。
BG = "#f2f2f5"
CARD = "#ffffff"
FG = "#1d1d1f"
MUTED = "#6b6b70"
LINE = "#d5d5dc"
ACCENT = "#1a6df0"
OK_GREEN = "#0a6b3d"
DANGER = "#b3261e"

# 三档外观。Tk 没有 NSVisualEffectView，做不出真正的背景模糊，
# 所以「玻璃 / 磨砂」= 窗口整体 alpha（让桌面透出来）+ 极浅冷色面板 + 发丝边框：
#   玻璃：alpha 低、面板纯白、边框更浅，透出来的桌面能看见轮廓 → 通透
#   磨砂：alpha 高、面板灰白、边框更实，几乎不透 → 哑光
#   纯色：不透明，最稳，适合接投影或截图
THEMES = {
    "liquid": {
        "label": "液态玻璃",
        "alpha": 1.0,
        "bg": "#efe9f4",
        "surface": "#fcfafd",
        "card": "#ffffff",
        "fg": "#191527",
        "muted": "#6d6579",
        "line": "#e8e1ef",
        "head": "#f7f3fb",
        "head_active": "#efe8f7",
        "accent": "#5b5bf5",
        "accent_active": "#7a7af7",
        "accent_press": "#4444d6",
        "accent_off": "#c9c9f7",
        "select": "#ddd8fb",
        "scroll": "#e4dded",
        "stripe": "#f6f1fa",
        "wallpaper": True,
        "veil": None,
        "card_rgba": (255, 255, 255, 172),
        "edge_rgba": (255, 255, 255, 205),
        "shadow": 55,
        "bg_rgba": (239, 233, 244, 255),
    },
    "glass": {
        "label": "玻璃",
        "alpha": 0.95,
        "bg": "#e9f0fb",
        "card": "#ffffff",
        "fg": "#0d1526",
        "muted": "#5b6779",
        "line": "#dde6f3",
        "head": "#eef3fd",
        "head_active": "#e3ebf9",
        "accent": "#0a84ff",
        "accent_active": "#3d9bff",
        "accent_press": "#0068d6",
        "accent_off": "#b9d4f7",
        "select": "#cfe4ff",
        "scroll": "#dbe3f0",
        "stripe": "#f7faff",
        "surface": "#fdfdff",
        "wallpaper": True,
        "veil": (250, 251, 255, 120),
        "card_rgba": (255, 255, 255, 196),
        "edge_rgba": (255, 255, 255, 220),
        "shadow": 34,
        "bg_rgba": (233, 240, 251, 255),
    },
    "frost": {
        "label": "磨砂",
        "alpha": 0.99,
        "bg": "#e7e9ef",
        "card": "#f7f8fb",
        "fg": "#151a24",
        "muted": "#5c6373",
        "line": "#ced3de",
        "head": "#e9ebf2",
        "head_active": "#dee1ea",
        "accent": "#3f6bd0",
        "accent_active": "#5a83dd",
        "accent_press": "#3056ad",
        "accent_off": "#c3d0ea",
        "select": "#d7e0f4",
        "scroll": "#d3d7e0",
        "stripe": "#f2f3f8",
        "surface": "#fbfbfd",
        "wallpaper": True,
        "veil": (246, 247, 250, 178),
        "card_rgba": (255, 255, 255, 232),
        "edge_rgba": (255, 255, 255, 238),
        "shadow": 26,
        "bg_rgba": (231, 233, 239, 255),
    },
    "night": {
        "label": "深空",
        "alpha": 0.95,
        "bg": "#141922",
        "card": "#1b2130",
        "fg": "#e9eef7",
        "muted": "#8d97a9",
        "line": "#2a3242",
        "head": "#232a3a",
        "head_active": "#2b3346",
        "accent": "#4c8dff",
        "accent_active": "#6ba0ff",
        "accent_press": "#3a76e0",
        "accent_off": "#2f4670",
        "select": "#2a3a58",
        "scroll": "#2a3242",
        "stripe": "#1f2634",
        "surface": "#1b2130",
        "wallpaper": True,
        "veil": (8, 10, 18, 205),
        "card_rgba": (24, 30, 42, 224),
        "edge_rgba": (255, 255, 255, 26),
        "shadow": 90,
        "bg_rgba": (18, 22, 30, 255),
    },
    "solid": {
        "label": "极简",
        "alpha": 1.0,
        "bg": "#f5f5f7",
        "card": "#ffffff",
        "fg": "#1d1d1f",
        "muted": "#86868b",
        "line": "#e6e6eb",
        "head": "#fbfbfd",
        "head_active": "#f2f2f5",
        "accent": ACCENT,
        "accent_active": "#2a7bf5",
        "accent_press": "#1458c8",
        "accent_off": "#b9cdf2",
        "select": "#dce9ff",
        "scroll": "#e2e2e7",
        "stripe": "#fafafc",
        "surface": "#ffffff",
        "wallpaper": False,
        "veil": None,
        "card_rgba": (255, 255, 255, 255),
        "edge_rgba": (228, 228, 233, 255),
        "shadow": 16,
        "bg_rgba": (245, 245, 247, 255),
    },
}

DEFAULTS = {
    "base_url": "https://www.codebuddy.cn",
    "start_jitter_seconds": 180,
    "account_gap_min": 5,
    "account_gap_max": 10,
    # 国际版保活：只调用这里的 0.00x 限免模型，绝不降级到计费模型。
    # 限免名单会随官方活动变化，请在客户端模型选择器确认后更新。
    "intl_keepalive_models": ["deepseek-v4.1-flash", "hy3", "hy4-preview", "hy4-preview-f"],
    "intl_keepalive_message": "hello",
    "accounts": [],
}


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
    os.chmod(tmp, 0o600)
    os.replace(tmp, CONFIG)


def beijing_today() -> str:
    return (datetime.now(timezone.utc) + timedelta(hours=8)).date().isoformat()


def _num(value) -> str:
    """积分展示：整数不带小数、带零头保留两位，统一加千分位。"""
    if value is None:
        return "—"
    if abs(float(value) - round(float(value))) < 0.005:
        return "{:,}".format(int(round(float(value))))
    return "{:,.2f}".format(float(value))


def load_state() -> dict:
    try:
        data = json.loads(STATE_FILE.read_text(encoding="utf-8"))
        if data.get("date") == beijing_today():
            return data.get("done") or {}
    except (ValueError, OSError):
        pass
    return {}


def schedule_enabled() -> bool:
    try:
        out = subprocess.check_output(["launchctl", "list"], text=True,
                                      stderr=subprocess.DEVNULL, timeout=5)
        return LABEL in out
    except (subprocess.SubprocessError, OSError):
        return False


def uid() -> str:
    return str(os.getuid())



# ══════════════ 液态玻璃布局常量 ══════════════
PAD = 16          # 窗口外边距
GAP = 14          # 卡片间距
HEAD_H = 88       # 顶部卡片高度
OPS_W = 204       # 操作卡片宽度
LOG_W = 286       # 日志卡片宽度
INSET = 14        # 卡片内边距（控件与卡片边缘的距离，圆角靠它露出来）
RADIUS = 18       # 卡片圆角

F_TITLE = ("TkDefaultFont", 20, "bold")
F_POINTS = ("TkDefaultFont", 13, "bold")
F_CARD = ("TkDefaultFont", 12, "bold")
F_LABEL = ("TkDefaultFont", 12)
F_SMALL = ("TkDefaultFont", 11)


def compute_rects(w: int, h: int) -> dict:
    """四张卡片的矩形：头部通栏，下面三栏（表 / 操作 / 日志）。"""
    body_y = PAD + HEAD_H + GAP
    body_h = max(240, h - body_y - PAD)
    table_w = max(420, w - 2 * PAD - 2 * GAP - OPS_W - LOG_W)
    ops_x = PAD + table_w + GAP
    log_x = ops_x + OPS_W + GAP
    return {
        "head": (PAD, PAD, w - 2 * PAD, HEAD_H),
        "table": (PAD, body_y, table_w, body_h),
        "ops": (ops_x, body_y, OPS_W, body_h),
        "log": (log_x, body_y, LOG_W, body_h),
    }


def _wallpaper(w: int, h: int):
    """彩色模糊底：先画几个大色块，再整体高斯模糊，最后压一层白纱变柔和。"""
    scale = 1.35
    W, H = max(2, int(w * scale)), max(2, int(h * scale))
    img = Image.new("RGB", (W, H), (242, 240, 249))
    draw = ImageDraw.Draw(img)
    blobs = (
        (0.02, 0.94, 0.62, (233, 66, 124)),
        (0.26, 1.04, 0.52, (255, 140, 66)),
        (0.60, 0.98, 0.50, (255, 116, 158)),
        (0.86, 0.80, 0.50, (124, 96, 240)),
        (1.02, 0.28, 0.42, (96, 160, 255)),
        (0.16, 0.10, 0.40, (158, 140, 250)),
        (0.52, 0.16, 0.34, (255, 198, 222)),
    )
    unit = min(W, H)
    for cx, cy, r, color in blobs:
        x, y, rr = cx * W, cy * H, r * unit
        draw.ellipse((x - rr, y - rr, x + rr, y + rr), fill=color)
    img = img.filter(ImageFilter.GaussianBlur(unit * 0.11))
    veil = Image.new("RGB", (W, H), (252, 250, 253))
    img = Image.blend(img, veil, 0.30)
    return img.resize((w, h), Image.LANCZOS)     # 缩回窗口尺寸


def render_backdrop(w: int, h: int, palette: dict, rects: dict):
    """把壁纸 + 卡片 + 投影合成一张背景图。返回 None 表示当前外观不用图片。"""
    if not HAS_PIL:
        return None
    if palette.get("wallpaper"):
        base = _wallpaper(w, h).convert("RGBA")
        veil = palette.get("veil")
        if veil:
            base = Image.alpha_composite(base, Image.new("RGBA", (w, h), veil))
    else:
        base = Image.new("RGBA", (w, h), palette["bg_rgba"])

    shadow_alpha = palette.get("shadow", 0)
    if shadow_alpha and rects:
        shadow = Image.new("RGBA", (w, h), (0, 0, 0, 0))
        sd = ImageDraw.Draw(shadow)
        for x, y, cw, ch in rects.values():
            sd.rounded_rectangle((x, y + 8, x + cw, y + ch + 8), radius=RADIUS,
                                 fill=(28, 24, 56, shadow_alpha))
        base = Image.alpha_composite(base, shadow.filter(ImageFilter.GaussianBlur(16)))

    cards = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    cd = ImageDraw.Draw(cards)
    for x, y, cw, ch in (rects or {}).values():
        cd.rounded_rectangle((x, y, x + cw - 1, y + ch - 1), radius=RADIUS,
                             fill=palette["card_rgba"],
                             outline=palette.get("edge_rgba"), width=1)
    base = Image.alpha_composite(base, cards)
    return base.convert("RGB")


class CanvasText:
    """让 Canvas 文字装作 ttk.Label，refresh() 里的 configure(text=...) 不用改。"""

    def __init__(self, app, item: int):
        self.app = app
        self.item = item

    def configure(self, text=None, **_kwargs) -> None:
        if text is not None:
            self.app.canvas.itemconfigure(self.item, text=text)


class App:
    def __init__(self, root: tk.Tk):
        self.root = root
        self.q: queue.Queue = queue.Queue()
        self.busy = False
        self.actions: list = []
        self._settings_loaded = False

        config = load_config()
        self.theme_name = str(config.get("ui_theme") or "night")
        if self.theme_name not in THEMES:
            self.theme_name = "night"
        self.palette = THEMES[self.theme_name]

        root.title("签到中心")
        root.geometry("1240x800")
        root.minsize(1160, 720)
        self._setup_style(root)

        self._build_ui()
        self._apply_theme(self.theme_name, save=False)
        self.refresh()
        root.after(100, self._poll)
        root.after(600, self._maybe_auto_points)

    # ---------- UI ----------
    def _setup_style(self, root: tk.Tk) -> None:
        """按当前外观重配 ttk 样式。clam 是纯 Tcl 自绘主题，不会被系统深色模式吃掉文字。"""
        style = ttk.Style()
        try:
            style.theme_use("clam")
        except tk.TclError:
            pass
        try:
            tkfont.nametofont("TkDefaultFont").configure(size=13)
            tkfont.nametofont("TkTextFont").configure(size=13)
        except tk.TclError:
            pass

        p = self.palette
        root.configure(bg=p["bg"])
        style.configure(".", background=p["bg"], foreground=p["fg"], font=("TkDefaultFont", 13))
        style.configure("TFrame", background=p["bg"])
        style.configure("TLabel", background=p["bg"], foreground=p["fg"])
        style.configure("Muted.TLabel", background=p["bg"], foreground=p["muted"])
        style.configure("Title.TLabel", background=p["bg"], foreground=p["fg"],
                        font=("TkDefaultFont", 20, "bold"))
        # 积分那行要显眼但不抢标题：用品牌色 + 中等加粗
        style.configure("Points.TLabel", background=p["bg"], foreground=p["accent"],
                        font=("TkDefaultFont", 13, "bold"))
        style.configure("TLabelframe", background=p["bg"], bordercolor=p["line"],
                        relief="solid", borderwidth=1)
        style.configure("TLabelframe.Label", background=p["bg"], foreground=p["muted"],
                        font=("TkDefaultFont", 12, "bold"))
        style.configure("TButton", padding=(10, 5), background=p["card"],
                        bordercolor=p["line"], focuscolor=p["line"])
        style.map("TButton",
                  background=[("pressed", p["head_active"]), ("active", p["head"]),
                              ("disabled", p["bg"])],
                  foreground=[("disabled", p["muted"])])
        style.configure("Accent.TButton", background=p["accent"], foreground="#ffffff",
                        bordercolor=p["accent"])
        style.map("Accent.TButton",
                  background=[("pressed", p["accent_press"]), ("active", p["accent_active"]),
                              ("disabled", p["accent_off"])],
                  foreground=[("disabled", "#ffffff")])
        style.configure("TSeparator", background=p["line"])
        style.configure("Treeview", background=p.get("surface", p["card"]),
                        fieldbackground=p.get("surface", p["card"]),
                        foreground=p["fg"], rowheight=28, bordercolor=p["line"], borderwidth=1)
        style.configure("Treeview.Heading", background=p["head"], foreground=p["muted"],
                        font=("TkDefaultFont", 11, "bold"), relief="flat", padding=(6, 7))
        style.map("Treeview.Heading", background=[("active", p["head_active"])])
        style.map("Treeview", background=[("selected", p["select"])],
                  foreground=[("selected", p["fg"])])
        style.configure("TEntry", fieldbackground=p.get("surface", p["card"]),
                        bordercolor=p["line"], padding=5)
        style.configure("TCombobox", fieldbackground=p.get("surface", p["card"]),
                        background=p["card"],
                        bordercolor=p["line"], arrowcolor=p["muted"], padding=4)
        style.map("TCombobox", fieldbackground=[("readonly", p.get("surface", p["card"]))],
                  foreground=[("readonly", p["fg"])])
        style.configure("Vertical.TScrollbar", background=p["scroll"], troughcolor=p["bg"],
                        bordercolor=p["line"], arrowcolor=p["muted"],
                        darkcolor=p["scroll"], lightcolor=p["scroll"])
        style.map("Vertical.TScrollbar",
                  background=[("pressed", p["muted"]), ("active", p["muted"])])

    def _text(self, text: str, font, role: str, anchor: str = "nw") -> int:
        """Canvas 上的文字。记下角色，切外观时统一改色。"""
        item = self.canvas.create_text(0, 0, text=text, font=font, anchor=anchor,
                                       fill=self.palette[role], justify="left")
        self._texts.append((item, role))
        return item

    def _build_ui(self) -> None:
        """整个界面画在一张 Canvas 上。

        为什么这么写：ttk 的容器只能填纯色、四角是直角，做不出参考图那种
        「彩色模糊底 + 圆角半透卡片」。所以背景先用 PIL 渲染成一张图
        （壁纸 + 卡片 + 投影）贴在 Canvas 底层，再用 create_window 把真控件
        摆进卡片里，四周留出 INSET，圆角就不会被方角控件盖掉。
        """
        self.canvas = tk.Canvas(self.root, highlightthickness=0, bd=0,
                                bg=self.palette["bg"])
        self.canvas.place(x=0, y=0, relwidth=1, relheight=1)
        self._bg_item = self.canvas.create_image(0, 0, anchor="nw")
        self._photo = None
        self._backdrop_size = (0, 0)
        self._resize_job = None
        self._texts: list = []
        self._rects: dict = {}

        # ---------- 顶部 ----------
        self._t_title = self._text("签到中心", F_TITLE, "fg")
        self._t_points = self._text("积分读取中 ...", F_POINTS, "accent")
        self._t_summary = self._text("", F_LABEL, "muted", anchor="ne")
        # refresh() 里按 ttk.Label 的写法调 configure(text=...)，这里包一层适配
        self.lbl_points = CanvasText(self, self._t_points)
        self.lbl_summary = CanvasText(self, self._t_summary)
        self.btn_refresh = ttk.Button(self.canvas, text="刷新", command=self.refresh)
        self.btn_points = ttk.Button(self.canvas, text="刷新积分", command=self.refresh_points)
        self._w_refresh = self.canvas.create_window(0, 0, window=self.btn_refresh,
                                                    anchor="nw", width=64)
        self._w_points = self.canvas.create_window(0, 0, window=self.btn_points,
                                                   anchor="nw", width=96)
        self.actions.extend([self.btn_refresh, self.btn_points])

        # ---------- 账号表 ----------
        self._t_table = self._text("账号", F_CARD, "muted")
        cols = ("platform", "name", "token", "today", "streak", "balance", "gain")
        self.tree = ttk.Treeview(self.canvas, columns=cols, show="headings",
                                 selectmode="browse")
        # 「WorkBuddy AI」比「WorkBuddy」长，平台列必须给够，否则两个平台看起来一样
        for key, title, width in (("platform", "平台", 124), ("name", "账号", 150),
                                  ("token", "令牌", 56), ("today", "今日", 62),
                                  ("streak", "连签", 44), ("balance", "总积分", 84),
                                  ("gain", "今日+", 62)):
            self.tree.heading(key, text=title)
            self.tree.column(key, width=width, minwidth=width,
                             anchor="w" if key == "name" else "center",
                             # 只有账号列跟着窗口伸缩，数值列固定宽度不会被挤扁
                             stretch=(key == "name"))
        self.tree.tag_configure("odd", background=self.palette["stripe"])
        self._w_tree = self.canvas.create_window(0, 0, window=self.tree, anchor="nw")
        self._sb_tree = ttk.Scrollbar(self.canvas, orient="vertical", command=self.tree.yview)
        self.tree.configure(yscrollcommand=self._sb_tree.set)
        self._w_tree_sb = self.canvas.create_window(0, 0, window=self._sb_tree, anchor="nw")

        # ---------- 操作 ----------
        self._t_ops = self._text("操作", F_CARD, "muted")
        self.btn_add = ttk.Button(self.canvas, text="添加账号", command=self.add_account_dialog)
        self.btn_del = ttk.Button(self.canvas, text="删除选中账号", command=self.remove_account)
        self.btn_checkin = ttk.Button(self.canvas, text="立即签到", style="Accent.TButton",
                                      command=self.start_checkin)
        self.btn_schedule = ttk.Button(self.canvas, text="", command=self.toggle_schedule)
        self._w_ops = {}
        for name, btn in (("add", self.btn_add), ("del", self.btn_del),
                          ("checkin", self.btn_checkin), ("schedule", self.btn_schedule)):
            self._w_ops[name] = self.canvas.create_window(0, 0, window=btn, anchor="nw")
            self.actions.append(btn)

        self._t_theme = self._text("外观", F_SMALL, "muted")
        self.var_theme = tk.StringVar(value=self.palette["label"])
        self.combo_theme = ttk.Combobox(self.canvas, textvariable=self.var_theme,
                                        state="readonly",
                                        values=[t["label"] for t in THEMES.values()])
        self.combo_theme.bind("<<ComboboxSelected>>", self._on_theme_change)
        self._w_combo = self.canvas.create_window(0, 0, window=self.combo_theme,
                                                  anchor="nw")

        self._t_gap = self._text("错峰设置（秒）", F_SMALL, "muted")
        self.var_jitter = tk.StringVar()
        self.var_gap_min = tk.StringVar()
        self.var_gap_max = tk.StringVar()
        self._w_gap_labels = []
        self._w_gap_entries = []
        for label, var in (("启动随机", self.var_jitter), ("间隔起", self.var_gap_min),
                           ("间隔止", self.var_gap_max)):
            item = self._text(label, F_SMALL, "muted")
            entry = ttk.Entry(self.canvas, textvariable=var)
            self._w_gap_labels.append(item)
            self._w_gap_entries.append(self.canvas.create_window(0, 0, window=entry,
                                                                 anchor="nw", width=96))

        self.btn_save = ttk.Button(self.canvas, text="保存设置", command=self.save_settings)
        self._w_save = self.canvas.create_window(0, 0, window=self.btn_save, anchor="nw")
        self.actions.append(self.btn_save)

        self.lbl_hint = CanvasText(self, self._text("", F_SMALL, "muted"))

        # ---------- 运行日志 ----------
        self._t_log = self._text("运行日志", F_CARD, "muted")
        self.log_box = tk.Text(self.canvas, state="disabled", wrap="word",
                               bg=self.palette.get("surface", self.palette["card"]), fg=self.palette["fg"],
                               insertbackground=self.palette["fg"],
                               relief="flat", borderwidth=0,
                               highlightthickness=0, padx=10, pady=8,
                               selectbackground=self.palette["select"],
                               selectforeground=self.palette["fg"])
        self._w_log = self.canvas.create_window(0, 0, window=self.log_box, anchor="nw")
        self._sb_log = ttk.Scrollbar(self.canvas, orient="vertical", command=self.log_box.yview)
        self.log_box.configure(yscrollcommand=self._sb_log.set)
        self._w_log_sb = self.canvas.create_window(0, 0, window=self._sb_log, anchor="nw")
        self.btn_clear = ttk.Button(self.canvas, text="清空日志", command=self.clear_log)
        self._w_clear = self.canvas.create_window(0, 0, window=self.btn_clear, anchor="nw")
        self.actions.append(self.btn_clear)

        self.canvas.bind("<Configure>", self._on_configure)
        self.root.after_idle(self._layout)

    # ---------- 布局 ----------
    def _on_configure(self, _event=None) -> None:
        self._layout()
        self._schedule_backdrop()

    def _layout(self) -> None:
        w = self.canvas.winfo_width()
        h = self.canvas.winfo_height()
        if w < 400 or h < 300:
            return
        c = self.canvas
        r = compute_rects(w, h)

        # 顶部卡片
        x, y, cw, ch = r["head"]
        c.coords(self._t_title, x + INSET, y + 16)
        c.coords(self._t_points, x + INSET, y + 50)
        bx = x + cw - INSET
        c.coords(self._w_points, bx - 96, y + 20)
        c.coords(self._w_refresh, bx - 96 - 8 - 64, y + 20)
        c.coords(self._t_summary, bx - 96 - 8 - 64 - 16, y + 34)

        # 账号表
        x, y, cw, ch = r["table"]
        c.coords(self._t_table, x + INSET, y + 12)
        top = y + 38
        inner_h = ch - 38 - INSET
        inner_w = cw - 2 * INSET - 14
        c.coords(self._w_tree, x + INSET, top)
        c.itemconfigure(self._w_tree, width=inner_w, height=inner_h)
        c.coords(self._w_tree_sb, x + cw - INSET - 14, top)
        c.itemconfigure(self._w_tree_sb, width=14, height=inner_h)

        # 操作
        x, y, cw, ch = r["ops"]
        inner = cw - 2 * INSET
        c.coords(self._t_ops, x + INSET, y + 12)
        cursor = y + 38
        for name in ("add", "del", "checkin", "schedule"):
            c.coords(self._w_ops[name], x + INSET, cursor)
            c.itemconfigure(self._w_ops[name], width=inner)
            cursor += 38

        cursor += 8
        c.coords(self._t_theme, x + INSET, cursor)
        cursor += 20
        c.coords(self._w_combo, x + INSET, cursor)
        c.itemconfigure(self._w_combo, width=inner)

        cursor += 38
        c.coords(self._t_gap, x + INSET, cursor)
        cursor += 22
        for item, entry in zip(self._w_gap_labels, self._w_gap_entries):
            c.coords(item, x + INSET, cursor + 5)
            c.coords(entry, x + INSET + 74, cursor)
            cursor += 30

        cursor += 6
        c.coords(self._w_save, x + INSET, cursor)
        c.itemconfigure(self._w_save, width=inner)

        cursor += 42
        c.coords(self.lbl_hint.item, x + INSET, cursor)
        c.itemconfigure(self.lbl_hint.item, width=inner)

        # 日志
        x, y, cw, ch = r["log"]
        inner_w = cw - 2 * INSET - 14
        c.coords(self._t_log, x + INSET, y + 12)
        top = y + 38
        body_h = ch - 38 - INSET - 36
        c.coords(self._w_log, x + INSET, top)
        c.itemconfigure(self._w_log, width=inner_w, height=body_h)
        c.coords(self._w_log_sb, x + cw - INSET - 14, top)
        c.itemconfigure(self._w_log_sb, width=14, height=body_h)
        c.coords(self._w_clear, x + INSET, top + body_h + 6)
        c.itemconfigure(self._w_clear, width=inner_w)

        if r != self._rects:          # 卡片位置变了才需要重画背景
            self._rects = r
            self._schedule_backdrop()

    def _schedule_backdrop(self) -> None:
        if self._resize_job is not None:
            self.root.after_cancel(self._resize_job)
        self._resize_job = self.root.after(140, self._redraw_backdrop)

    def _redraw_backdrop(self) -> None:
        self._resize_job = None
        w = self.canvas.winfo_width()
        h = self.canvas.winfo_height()
        if w < 400 or h < 300:
            return
        if (w, h) == self._backdrop_size and self._photo is not None:
            return
        image = render_backdrop(w, h, self.palette, self._rects)
        if image is None:
            self.canvas.itemconfigure(self._bg_item, image="")
            self.canvas.configure(bg=self.palette["bg"])
            self._photo = None
            self._backdrop_size = (w, h)
            return
        self._photo = ImageTk.PhotoImage(image)
        self.canvas.itemconfigure(self._bg_item, image=self._photo)
        self._backdrop_size = (w, h)

    # ---------- 外观 ----------
    def _apply_theme(self, name: str, save: bool = True) -> None:
        """切外观：重配 ttk 样式 + 窗口透明度。

        日志区是 tkinter 原生 Text（不是 ttk），样式管不到，只能单独改色。
        """
        if name not in THEMES:
            name = "solid"
        self.theme_name = name
        self.palette = THEMES[name]
        self._setup_style(self.root)
        # Tk 在 macOS 上支持整窗 alpha：这是最接近「毛玻璃」的可行做法
        try:
            self.root.attributes("-alpha", self.palette["alpha"])
        except tk.TclError:
            pass
        p = self.palette
        surface = p.get("surface", p["card"])
        self.canvas.configure(bg=p["bg"])
        for item, role in self._texts:
            self.canvas.itemconfigure(item, fill=p[role])
        self.log_box.configure(bg=surface, fg=p["fg"], insertbackground=p["fg"],
                               selectbackground=p["select"], selectforeground=p["fg"])
        self.tree.tag_configure("odd", background=p["stripe"])
        self._backdrop_size = (0, 0)
        self._redraw_backdrop()
        self.var_theme.set(p["label"])
        if save:
            config = load_config()
            config["ui_theme"] = name
            save_config(config)
            self.log("外观已切换为「%s」" % p["label"])

    def _on_theme_change(self, _event=None) -> None:
        label = self.var_theme.get()
        for key, theme in THEMES.items():
            if theme["label"] == label:
                self._apply_theme(key)
                return

    # ---------- helpers ----------
    def log(self, message: str) -> None:
        self.q.put(("log", message))

    def _append_log(self, message: str) -> None:
        self.log_box.configure(state="normal")
        stamp = datetime.now().strftime("%H:%M:%S")
        self.log_box.insert("end", "[%s] %s\n" % (stamp, message))
        self.log_box.see("end")
        self.log_box.configure(state="disabled")

    def clear_log(self) -> None:
        self.log_box.configure(state="normal")
        self.log_box.delete("1.0", "end")
        self.log_box.configure(state="disabled")

    def _set_busy(self, busy: bool) -> None:
        self.busy = busy
        for button in self.actions:
            try:
                button.configure(state="disabled" if busy else "normal")
            except tk.TclError:
                pass

    def _poll(self) -> None:
        try:
            while True:
                kind, payload = self.q.get_nowait()
                if kind == "log":
                    self._append_log(payload)
                elif kind == "done":
                    self._set_busy(False)
                    self.refresh()
        except queue.Empty:
            pass
        self.root.after(100, self._poll)

    def _async(self, fn) -> None:
        if self.busy:
            return
        self._set_busy(True)

        def worker():
            try:
                fn()
            except Exception as exc:
                self.log("错误：%s: %s" % (type(exc).__name__, exc))
            finally:
                self.q.put(("done", None))

        threading.Thread(target=worker, daemon=True).start()

    def refresh(self) -> None:
        config = load_config()
        state = load_state()
        cache = (checkin_core.load_balances().get("accounts") or {})
        today = beijing_today()
        accounts = config.get("accounts") or []
        self.tree.delete(*self.tree.get_children())

        totals: dict = {}          # 平台 -> 余额合计
        missing: dict = {}         # 平台 -> 查不到余额的账号数
        gain_total = 0.0
        for row, account in enumerate(accounts):
            name = account.get("name") or "(未命名)"
            pkey = providers.key_of(account)
            label = providers.LABELS[pkey]
            has_token = str(account.get("access_token") or "").startswith("eyJ")
            record = state.get("%s:%s" % (pkey, name))
            balance = (cache.get("%s:%s" % (pkey, name)) or {}).get("balance")
            entry = cache.get("%s:%s" % (pkey, name)) or {}
            # 增量只在「今天记的」才展示，跨天的 +100 不能算成今天涨的
            gain = entry.get("gain") if entry.get("gain_date") == today else None

            if balance is None:
                missing[label] = missing.get(label, 0) + 1
                balance_text = "—"
            else:
                totals[label] = round(totals.get(label, 0) + balance, 2)
                balance_text = checkin_core.fmt_credits(balance)
            if gain:
                gain_total += gain

            self.tree.insert("", "end", tags=("odd",) if row % 2 else (), values=(
                label,
                name,
                "已配置" if has_token else "缺失",
                "已签到" if record else "待签到",
                (record or {}).get("streak") or "—",
                balance_text,
                (("+" if gain > 0 else "−") + checkin_core.fmt_credits(abs(gain))) if gain else "—",
            ))

        done = sum(1 for a in accounts
                   if "%s:%s" % (providers.key_of(a), a.get("name") or "") in state)
        enabled = schedule_enabled()
        self.lbl_summary.configure(
            text="账号 %d · 已签 %d · 定时%s" %
                 (len(accounts), done, "已启用" if enabled else "未启用")
        )
        self.lbl_points.configure(text=self._points_text(totals, missing, gain_total))
        self.btn_schedule.configure(text="停用定时" if enabled else "启用定时")
        # 只在首次加载时填充，避免刷新时冲掉用户还没保存的输入
        if not self._settings_loaded:
            self.var_jitter.set(str(config.get("start_jitter_seconds", 180)))
            self.var_gap_min.set(str(config.get("account_gap_min", 5)))
            self.var_gap_max.set(str(config.get("account_gap_max", 10)))
            self._settings_loaded = True
        if not accounts:
            self.lbl_hint.configure(text="还没有账号。点「添加账号」，每个号加一次。")
        elif not all(str(a.get("access_token") or "").startswith("eyJ") for a in accounts):
            self.lbl_hint.configure(text="有账号缺少有效令牌，签到时会跳过。")
        elif not enabled:
            self.lbl_hint.configure(text="先点「立即签到」确认积分到账，再启用定时。")
        else:
            self.lbl_hint.configure(text="每天 09:05 / 12:05 / 15:05 / 18:05 / 21:05 自动检查，已签账号跳过。")

    # ---------- actions ----------
    def _points_text(self, totals: dict, missing: dict, gain_total: float) -> str:
        """顶部积分概览：按平台分开算，不同平台积分不能相加。"""
        parts = ["%s %s" % (label, _num(value)) for label, value in totals.items()]
        text = ("积分 " + " · ".join(parts)) if parts else "积分 —"
        if gain_total:
            text += " · 今日 %s%s" % ("+" if gain_total > 0 else "−", _num(abs(gain_total)))
        hidden = sum(missing.values())
        if hidden:
            text += "（%d 个暂无余额）" % hidden
        return text

    def _maybe_auto_points(self) -> None:
        """缓存超过 20 分钟就在后台悄悄查一次，免得一打开全是旧数字。"""
        try:
            stamp = datetime.strptime(
                str(checkin_core.load_balances().get("updated") or ""), "%Y-%m-%d %H:%M:%S")
            fresh = (datetime.now() - stamp) < timedelta(minutes=20)
        except (ValueError, TypeError):
            fresh = False
        if not fresh and not self.busy:
            self.refresh_points()

    def _stream_checkin(self, extra_args, headline: str) -> None:
        def job():
            self.log(headline)
            proc = subprocess.Popen(
                [PYTHON, str(HERE / "checkin.py")] + list(extra_args),
                cwd=str(HERE), stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                text=True, bufsize=1,
            )
            for line in proc.stdout:
                text = line.rstrip()
                # checkin.py 自带时间戳，这里去掉避免日志里出现两个时间
                if text.startswith("[") and "]" in text:
                    head, _, rest = text.partition("] ")
                    if len(head) == 20 and head.count("-") == 2 and head.count(":") == 2:
                        text = rest
                if text:
                    self.log(text)
            proc.wait()
            self.log("结束，退出码 %d（0 = 全部成功）" % proc.returncode)
        self._async(job)

    def start_checkin(self) -> None:
        self._stream_checkin(["--no-start-jitter"], "开始签到（仅签到 + 连签奖励）...")

    def refresh_points(self) -> None:
        self._stream_checkin(["--balance-only"], "刷新积分（只查余额，不签到）...")

    def toggle_schedule(self) -> None:
        if schedule_enabled():
            def stop():
                result = subprocess.run(
                    ["launchctl", "bootout", "gui/%s/%s" % (uid(), LABEL)],
                    capture_output=True, text=True,
                )
                self.log("已停用定时" if result.returncode == 0 else "停用失败：%s" % result.stderr[:150])
            self._async(stop)
            return

        def start():
            config = load_config()
            valid = [a for a in (config.get("accounts") or [])
                     if str(a.get("access_token") or "").startswith("eyJ")]
            if not valid:
                self.log("请先添加至少一个有效账号，再启用定时。")
                return
            data = plistlib.loads(PLIST_SRC.read_bytes())
            data["Label"] = LABEL
            data["ProgramArguments"] = [PYTHON, str(HERE / "checkin.py")]
            data["EnvironmentVariables"] = {"CHECKIN_DATA_DIR": str(DATA_DIR)}
            data["StandardOutPath"] = str(DATA_DIR / "checkin.log")
            data["StandardErrorPath"] = str(DATA_DIR / "checkin.err")
            PLIST_DST.parent.mkdir(parents=True, exist_ok=True)
            with open(PLIST_DST, "wb") as handle:
                plistlib.dump(data, handle)
            subprocess.run(["launchctl", "bootout", "gui/%s/%s" % (uid(), LABEL)],
                           capture_output=True)
            result = subprocess.run(
                ["launchctl", "bootstrap", "gui/%s" % uid(), str(PLIST_DST)],
                capture_output=True, text=True,
            )
            if result.returncode == 0:
                self.log("已启用定时，写入 %s" % PLIST_DST)
            else:
                self.log("启用失败：%s" % (result.stderr or "")[:200])
        self._async(start)

    def save_settings(self) -> None:
        try:
            jitter = int(float(self.var_jitter.get()))
            gap_min = int(float(self.var_gap_min.get()))
            gap_max = int(float(self.var_gap_max.get()))
            if min(jitter, gap_min, gap_max) < 0 or gap_max < gap_min:
                raise ValueError
        except (ValueError, TypeError):
            messagebox.showwarning("设置无效", "请填非负整数，且「间隔止」不小于「间隔起」。")
            return
        config = load_config()
        config.update({"start_jitter_seconds": jitter,
                       "account_gap_min": gap_min, "account_gap_max": gap_max})
        save_config(config)
        self.log("设置已保存：启动错峰 %ds，账号间隔 %d~%ds" % (jitter, gap_min, gap_max))

    def remove_account(self) -> None:
        selection = self.tree.selection()
        if not selection:
            messagebox.showinfo("提示", "请先在左侧选中一个账号。")
            return
        values = self.tree.item(selection[0], "values")
        platform_label, name = values[0], values[1]
        if not messagebox.askyesno("确认", "删除账号「%s / %s」？只会移除本地配置，不影响云端账号。"
                                   % (platform_label, name)):
            return
        config = load_config()
        config["accounts"] = [
            a for a in (config.get("accounts") or [])
            if not (providers.LABELS[providers.key_of(a)] == platform_label
                    and (a.get("name") or "(未命名)") == name)
        ]
        save_config(config)
        if TOKENS.exists():
            lines = [line for line in TOKENS.read_text(encoding="utf-8").splitlines()
                     if not line.startswith(name + ":")]
            TOKENS.write_text("\n".join(lines) + ("\n" if lines else ""), encoding="utf-8")
            os.chmod(TOKENS, 0o600)
        self.log("已移除账号 %s / %s" % (platform_label, name))
        self.refresh()

    def import_trae(self) -> None:
        """从本机 Trae 客户端读取登录态并加入账号列表（只读，不改客户端文件）。"""
        def job():
            try:
                account = trae_auth.load()
            except Exception as exc:
                self.log("导入 Trae 失败：%s" % exc)
                return
            config = load_config()
            accounts = config.get("accounts") or []
            for existing in accounts:
                if (existing.get("platform") == "trae"
                        and existing.get("uid") == account.get("uid")):
                    existing.update(account)
                    break
            else:
                accounts.append(account)
            config["accounts"] = accounts
            save_config(config)
            self.log("已导入 Trae 账号 %s（设备号 %s，令牌不入日志）"
                     % (account.get("name"), account.get("device_id") or "缺失"))
        self._async(job)

    def add_account_dialog(self) -> None:
        dlg = tk.Toplevel(self.root)
        dlg.title("添加账号")
        dlg.geometry("520x480")
        dlg.configure(bg=BG)
        dlg.transient(self.root)
        dlg.grab_set()
        dlg.resizable(False, False)

        outer = ttk.Frame(dlg, padding=16)
        outer.pack(fill="both", expand=True)

        picker = ttk.Frame(outer)
        picker.pack(fill="x")
        ttk.Label(picker, text="平台").pack(side="left")
        var_platform = tk.StringVar(value="WorkBuddy")
        combo = ttk.Combobox(picker, textvariable=var_platform, state="readonly",
                             values=["WorkBuddy", "WorkBuddy AI", "Trae"], width=18)
        combo.pack(side="left", padx=(10, 0))

        holder = ttk.Frame(outer)
        holder.pack(fill="both", expand=True, pady=(14, 0))
        wb_frame = ttk.Frame(holder)
        intl_frame = ttk.Frame(holder)
        trae_frame = ttk.Frame(holder)

        # ---- WorkBuddy：短信验证码登录 ----
        ttk.Label(wb_frame, text="短信验证码登录（仅与官方域名通信）",
                  style="Muted.TLabel").pack(anchor="w")
        var_phone = tk.StringVar()
        var_code = tk.StringVar()
        status = ttk.Label(wb_frame, text="", foreground=OK_GREEN, wraplength=440,
                           justify="left")
        ctx = wl.make_context(False)

        ttk.Label(wb_frame, text="手机号").pack(anchor="w", pady=(12, 0))
        ttk.Entry(wb_frame, textvariable=var_phone, width=30).pack(anchor="w")
        ttk.Label(wb_frame, text="验证码").pack(anchor="w", pady=(8, 0))
        ttk.Entry(wb_frame, textvariable=var_code, width=30, show="*").pack(anchor="w")

        def alive(widget=dlg):
            try:
                return bool(widget.winfo_exists())
            except tk.TclError:
                return False

        def update_status(text, color=OK_GREEN):
            if alive():
                status.configure(text=text, foreground=color)

        def send_sms():
            phone = var_phone.get().strip()
            if not phone:
                update_status("请先填手机号", DANGER)
                return
            btn_send.configure(state="disabled")
            update_status("正在发送验证码 ...", MUTED)

            def worker():
                result = wl.post(wl.SEND_SMS_URL, {"phone": phone}, ctx)
                ok = result.get("code") == 0
                text = "验证码已发送（约 300 秒内有效）" if ok else \
                       "发送失败：%s" % wl.friendly(result.get("msg")).splitlines()[0]
                color = OK_GREEN if ok else DANGER
                self.root.after(0, lambda: (btn_send.configure(state="normal"),
                                            update_status(text, color)))
            threading.Thread(target=worker, daemon=True).start()

        def finish():
            phone = var_phone.get().strip()
            code = var_code.get().strip()
            if not phone or not code:
                update_status("手机号和验证码都要填", DANGER)
                return
            btn_ok.configure(state="disabled")
            update_status("正在登录 ...", MUTED)

            def worker():
                result = wl.post(wl.LOGIN_URL,
                                 {"login_method": "phone", "phone": phone, "sms_code": code}, ctx)
                if result.get("code") != 0:
                    self.root.after(0, lambda: (
                        btn_ok.configure(state="normal"),
                        update_status("登录失败：%s" % wl.friendly(result.get("msg")).splitlines()[0],
                                      DANGER)))
                    return
                data = result.get("data") or {}
                at = data.get("accessToken") or data.get("access_token") or ""
                rt = data.get("refreshToken") or data.get("refresh_token") or ""
                if not (at.startswith("eyJ") and rt.startswith("eyJ")):
                    self.root.after(0, lambda: (
                        btn_ok.configure(state="normal"),
                        update_status("响应缺少有效令牌", DANGER)))
                    return
                wl.append_line(TOKENS, "%s:%s:%s" % (phone, at, rt))
                imported = subprocess.run(
                    [PYTHON, str(HERE / "add_account.py"), "--file", str(TOKENS)],
                    cwd=str(HERE), capture_output=True, text=True,
                )
                if imported.returncode != 0:
                    self.root.after(0, lambda: (
                        btn_ok.configure(state="normal"),
                        update_status("写入配置失败，请看运行日志", DANGER)))
                    return
                self.log("已添加 WorkBuddy 账号 %s（令牌未显示）" % phone)
                self.root.after(0, lambda: (dlg.destroy(), self.refresh()))

            threading.Thread(target=worker, daemon=True).start()

        status.pack(anchor="w", pady=(10, 0))
        wb_buttons = ttk.Frame(wb_frame)
        wb_buttons.pack(fill="x", pady=(10, 0))
        btn_send = ttk.Button(wb_buttons, text="发送验证码", command=send_sms)
        btn_send.pack(side="left")
        btn_ok = ttk.Button(wb_buttons, text="完成登录", style="Accent.TButton", command=finish)
        btn_ok.pack(side="right")

        # ---- Trae：从本机客户端导入 ----
        ttk.Label(trae_frame, text="从本机 Trae 客户端读取登录态",
                  style="Muted.TLabel").pack(anchor="w")
        ttk.Label(trae_frame, justify="left", wraplength=440,
                  text=("只读取 storage.json 里的凭据并做 SHA-512 校验，不会修改客户端文件，"
                        "也不会把令牌显示出来。\n\n"
                        "需要本机已安装并登录过 Trae CN；客户端每次续期都会轮换令牌，"
                        "所以令牌失效时重新导入一次即可。")).pack(anchor="w", pady=(10, 0))
        btn_trae = ttk.Button(trae_frame, text="导入本机 Trae 账号", style="Accent.TButton",
                              command=lambda: (dlg.destroy(), self.import_trae()))
        btn_trae.pack(anchor="w", pady=(16, 0))

        # ---- WorkBuddy AI 国际版：Google 授权 + 免费模型保活 ----
        ttk.Label(intl_frame, text="Google / GitHub / X 授权登录（仅与官方域名通信）",
                  style="Muted.TLabel").pack(anchor="w")
        intl_status = ttk.Label(intl_frame, text="", foreground=OK_GREEN,
                                wraplength=440, justify="left")
        intl_status.pack(anchor="w", pady=(10, 0))
        ttk.Label(intl_frame, justify="left", wraplength=440,
                  text=("点击后打开官方授权页，用 Google 登录；令牌自动写入 accounts.json，"
                        "界面与日志都不回显。授权链接同时会复制到剪贴板。\n\n"
                        "每天自动用 0 积分限免模型发一次「hello」完成活跃保活"
                        "（次日发 30/50 积分），遇到签到活动档期时另外领取。"
                        "多个 Google 账号重复本步骤即可。")).pack(anchor="w", pady=(10, 0))

        def intl_say(text, color=MUTED):
            def apply():
                if alive():
                    intl_status.configure(text=text, foreground=color)
            self.root.after(0, apply)

        def intl_on_url(url):
            def copy():
                if alive():
                    dlg.clipboard_clear()
                    dlg.clipboard_append(url)
            self.root.after(0, copy)

        def start_intl_login():
            btn_intl.configure(state="disabled")
            intl_say("正在申请授权会话 ...")

            def worker():
                try:
                    account = wil.login(timeout_s=300, on_status=intl_say,
                                        on_url=intl_on_url)
                except Exception as exc:
                    self.root.after(0, lambda: (
                        btn_intl.configure(state="normal"),
                        intl_status.configure(text="登录失败：%s" % exc,
                                              foreground=DANGER)))
                    return

                def finish_login():
                    try:
                        wil.save_account(CONFIG, account)
                    except Exception as exc:
                        btn_intl.configure(state="normal")
                        intl_status.configure(text="写入配置失败：%s" % exc,
                                              foreground=DANGER)
                        return
                    self.log("已添加国际版账号 %s（令牌未显示）" % account["name"])
                    dlg.destroy()
                    self.refresh()

                self.root.after(0, finish_login)

            threading.Thread(target=worker, daemon=True).start()

        btn_intl = ttk.Button(intl_frame, text="Google 授权登录",
                              style="Accent.TButton", command=start_intl_login)
        btn_intl.pack(anchor="w", pady=(16, 0))

        def switch(*_):
            for frame in (wb_frame, intl_frame, trae_frame):
                frame.pack_forget()
            choice = var_platform.get()
            if choice == "Trae":
                target = trae_frame
            elif choice == "WorkBuddy AI":
                target = intl_frame
            else:
                target = wb_frame
            target.pack(fill="both", expand=True)

        combo.bind("<<ComboboxSelected>>", switch)
        switch()

        ttk.Label(outer, text="令牌只写入 accounts.json（0600），界面与日志都不显示。",
                  style="Muted.TLabel", wraplength=440, justify="left").pack(anchor="w", pady=(12, 0))


def main() -> int:
    # 界面优先走 PyQt6 版：只有它能做出无边框 + 真圆角 + 半透明。
    # 缺 PyQt6 或显式 --tk 时回退到 tkinter 版，功能完全一致。
    if "--tk" not in sys.argv and os.environ.get("AGENTQ_UI") != "tk":
        try:
            import app_qt
        except Exception as exc:      # pragma: no cover - 环境缺 PyQt6
            print("PyQt6 界面不可用（%s），回退 tkinter" % exc, file=sys.stderr)
        else:
            return app_qt.run()
    root = tk.Tk()
    App(root)
    root.mainloop()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
