#!/usr/bin/env python3
"""签到中心 — PyQt6 前端。

为什么不用 tkinter：Tk 的容器只能填纯色、四角直角，做不出「圆角半透明卡片 +
柔和投影 + 彩色模糊底」。macOS 的原生毛玻璃（NSVisualEffectView）又必须替换
窗口 contentView，Tk 会直接崩（缺少 tkLayerBitmapContext）。PyQt6 既能无边框
透明窗口 + 任意圆角，又能抗锯齿自绘，所以界面换成 Qt，签到逻辑保持不变。

启动：python3 app_qt.py
"""

from __future__ import annotations

import json
import os
import plistlib
import queue
import subprocess
import sys
import threading
from datetime import datetime, timedelta, timezone
from pathlib import Path

from PyQt6.QtCore import QPoint, QPointF, QRect, QRectF, QSize, Qt, QTimer, pyqtSignal
from PyQt6.QtGui import (
    QColor,
    QFont,
    QFontDatabase,
    QFontMetrics,
    QGuiApplication,
    QImage,
    QIntValidator,
    QLinearGradient,
    QPainter,
    QPainterPath,
    QPalette,
    QPen,
    QPixmap,
    QRadialGradient,
)
from PyQt6.QtWidgets import (
    QApplication,
    QComboBox,
    QDialog,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMenu,
    QVBoxLayout,
    QWidget,
)

import providers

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
PYTHON = sys.executable or "/usr/bin/python3"

# ══════════════ 尺寸 ══════════════
MARGIN = 26          # 留给窗口投影的透明边
RADIUS = 26          # 窗口圆角
CARD_R = 18          # 卡片圆角
PAD = 18             # 卡片内边距
GAP = 14             # 卡片间距
BAR_H = 32           # 顶部拖拽条
HEAD_H = 60
HERO_H = 78
OPS_W = 220
LOG_W = 284

WIN_W, WIN_H = 1400, 836
MIN_W, MIN_H = 1260, 748


def _font(size: float, weight=QFont.Weight.Normal, family: str | None = None) -> QFont:
    # .AppleSystemUIFont 就是 macOS 的系统字体（SF），比硬写 "SF Pro Text" 稳
    families = [family] if family else ["SF Pro Text", ".AppleSystemUIFont",
                                        "Helvetica Neue", "PingFang SC"]
    f = QFont()
    f.setFamilies(families)
    f.setPointSizeF(float(size))
    f.setWeight(weight)
    return f


def _mono(size: float, weight=QFont.Weight.Normal) -> QFont:
    f = QFont()
    f.setFamilies(["SF Mono", "Menlo", "Monaco"])
    f.setPointSizeF(float(size))
    f.setWeight(weight)
    return f


def load_config() -> dict:
    if not CONFIG.exists():
        return {"accounts": []}
    try:
        data = json.loads(CONFIG.read_text(encoding="utf-8"))
        data.setdefault("accounts", [])
        return data
    except (ValueError, OSError):
        return {"accounts": []}


def save_config(config: dict) -> None:
    tmp = CONFIG.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(config, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    os.chmod(tmp, 0o600)
    os.replace(tmp, CONFIG)


def beijing_today() -> str:
    return (datetime.now(timezone.utc) + timedelta(hours=8)).date().isoformat()


def _num(value) -> str:
    if value is None:
        return "—"
    if abs(float(value) - round(float(value))) < 0.005:
        return "{:,}".format(int(round(float(value))))
    return "{:,.2f}".format(float(value))


def _days_until(day) -> int:
    """距离某天还有几天；日期缺失或解析失败就返回一个大数（不告警）。"""
    if not day:
        return 999
    try:
        target = datetime.strptime(str(day), "%Y-%m-%d").date()
    except ValueError:
        return 999
    return (target - datetime.now().date()).days


def _short_stamp(value) -> str:
    """完整时间戳 → 表格里的「11-13 21:15」；缺失或格式不对就显示「—」。"""
    if not value:
        return "—"
    try:
        return datetime.strptime(str(value), "%Y-%m-%d %H:%M:%S").strftime("%m-%d %H:%M")
    except ValueError:
        return "—"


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


# ══════════════ 外观 ══════════════
# 每个主题描述：窗口底渐变、三团柔光、卡片透明度、描边、文字色、强调色。
# 这些值直接对应 /tmp/mock 里定下的样张，换主题只是换一组数字。
THEMES = {
    "liquid": {
        "label": "液态玻璃",
        "panel": 0.80,
        "gradient": [(0.0, "#dfe6f2"), (0.45, "#e9e6f2"), (1.0, "#f2e6ea")],
        "blobs": [(-0.10, -0.18, 0.72, "#aebdf0"), (1.06, 0.92, 0.68, "#f0c9d6"),
                  (0.46, 0.55, 0.50, "#cfe3f5")],
        "card": (255, 255, 255, 200),
        "edge": (255, 255, 255, 200),
        "ink": "#0e1220",
        "dim": "#5b6478",
        "faint": "#98a0b2",
        "accent": "#2f6bff",
        "accent_hover": "#4a80ff",
        "accent_press": "#1f56e0",
        "good": "#0a8a5f",
        "warn": "#d92d3c",
        "hair": (16, 22, 40, 20),
        "tag": (16, 22, 40, 14),
        "hover": (47, 107, 255, 16),
        "select": (47, 107, 255, 30),
        "btn": (255, 255, 255, 150),
        "shadow": 96,
        "stripe": False,
        "dark": False,
    },
    "frost": {
        "label": "磨砂",
        "panel": 0.90,
        "gradient": [(0.0, "#eceef4"), (1.0, "#e4e7ef")],
        "blobs": [(-0.08, -0.20, 0.66, "#d5dae6"), (1.04, 0.95, 0.62, "#dfe3ec")],
        "card": (255, 255, 255, 228),
        "edge": (255, 255, 255, 235),
        "ink": "#151a24",
        "dim": "#5c6373",
        "faint": "#98a0af",
        "accent": "#3f6bd0",
        "accent_hover": "#5a83dd",
        "accent_press": "#3056ad",
        "good": "#12724f",
        "warn": "#d92d3c",
        "hair": (20, 26, 40, 22),
        "tag": (20, 26, 40, 16),
        "hover": (63, 107, 208, 18),
        "select": (63, 107, 208, 34),
        "btn": (255, 255, 255, 190),
        "shadow": 78,
        "stripe": False,
        "dark": False,
    },
    "solid": {
        "label": "极简",
        "panel": 1.0,
        "gradient": [(0.0, "#f4f5f7"), (1.0, "#f4f5f7")],
        "blobs": [],
        "card": (255, 255, 255, 255),
        "edge": (20, 22, 28, 14),
        "ink": "#14161c",
        "dim": "#6b7280",
        "faint": "#a3a9b6",
        "accent": "#1a6df0",
        "accent_hover": "#2a7bf5",
        "accent_press": "#1458c8",
        "good": "#0a8a5f",
        "warn": "#d92d3c",
        "hair": (20, 22, 28, 16),
        "tag": (20, 22, 28, 12),
        "hover": (26, 109, 240, 14),
        "select": (26, 109, 240, 28),
        "btn": (255, 255, 255, 255),
        "shadow": 40,
        "stripe": False,
        "dark": False,
    },
    "night": {
        "label": "深空",
        "panel": 0.86,
        "gradient": [(0.0, "#0a0d18"), (0.5, "#111527"), (1.0, "#0b0f1c")],
        "blobs": [(-0.12, -0.22, 0.74, "#1b3a7a"), (1.08, 0.95, 0.62, "#3a1b5e"),
                  (0.55, -0.10, 0.46, "#0e5a6b")],
        "card": (24, 30, 46, 208),
        "edge": (255, 255, 255, 30),
        "ink": "#f2f5ff",
        "dim": "#a3adc6",
        "faint": "#6d7794",
        "accent": "#5b9bff",
        "accent_hover": "#7cb0ff",
        "accent_press": "#4585ea",
        "good": "#3ddc97",
        "warn": "#ff6b6b",
        "hair": (255, 255, 255, 22),
        "tag": (255, 255, 255, 22),
        "hover": (91, 155, 255, 26),
        "select": (91, 155, 255, 44),
        "btn": (255, 255, 255, 22),
        "shadow": 150,
        "stripe": False,
        "dark": True,
    },
}

THEME_ORDER = ["liquid", "frost", "solid", "night"]

# 弹窗固定用浅色（跟系统原生对话框一致），否则深空主题下会出现白底白字
DIALOG_PALETTE = {
    "btn": (255, 255, 255, 255),
    "edge": (216, 219, 227, 255),
    "ink": "#14161c",
    "dim": "#6b7280",
    "faint": "#a3a9b6",
    "accent": "#1a6df0",
    "accent_hover": "#2a7bf5",
    "accent_press": "#1458c8",
    "card": (255, 255, 255, 255),
    "dark": False,
}


def qcolor(value, alpha: int | None = None) -> QColor:
    if isinstance(value, tuple):
        r, g, b, a = value
        c = QColor(r, g, b, a if alpha is None else alpha)
        return c
    c = QColor(value)
    if alpha is not None:
        c.setAlpha(alpha)
    return c


# ══════════════ 自绘控件 ══════════════
class Pill:
    """按钮样式常量（不用 QSS，全部自绘，圆角和字重才跟样张一致）。"""


class Button(QWidget):
    """自绘胶囊按钮：ghost / accent 两种。"""

    clicked = pyqtSignal()

    def __init__(self, text: str, kind: str = "ghost", parent=None, h: int = 32,
                 palette: dict | None = None):
        super().__init__(parent)
        self._text = text
        self.kind = kind
        self._pal = palette          # 弹窗是浅色的，不能沿用深色主题的配色
        self._hover = False
        self._down = False
        self._enabled = True
        self.setFixedHeight(h)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setAttribute(Qt.WidgetAttribute.WA_Hover, True)
        self.setMouseTracking(True)
        self._font = _font(12.5, QFont.Weight.Medium)
        self.adjustSize()

    def sizeHint(self) -> QSize:
        from PyQt6.QtGui import QFontMetrics
        fm = QFontMetrics(self._font)
        return QSize(fm.horizontalAdvance(self._text) + 34, self.height())

    def setText(self, text: str) -> None:
        self._text = text
        self.update()

    def text(self) -> str:
        return self._text

    def setEnabled(self, enabled: bool) -> None:  # noqa: N802 - Qt 命名
        self._enabled = enabled
        super().setEnabled(enabled)
        self.update()

    def enterEvent(self, _e):
        self._hover = True
        self.update()

    def leaveEvent(self, _e):
        self._hover = False
        self._down = False
        self.update()

    def mousePressEvent(self, e):
        if e.button() == Qt.MouseButton.LeftButton and self._enabled:
            self._down = True
            self.update()

    def mouseReleaseEvent(self, e):
        if self._down and e.button() == Qt.MouseButton.LeftButton:
            self._down = False
            self.update()
            if self.rect().contains(e.position().toPoint()) and self._enabled:
                self.clicked.emit()

    def paintEvent(self, _e):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        pal = self._pal or WINDOW.palette
        r = QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5)
        path = QPainterPath()
        path.addRoundedRect(r, 9, 9)

        if self.kind == "accent":
            base = qcolor(pal["accent"])
            if self._down:
                base = qcolor(pal["accent_press"])
            elif self._hover:
                base = qcolor(pal["accent_hover"])
            if not self._enabled:
                base.setAlpha(90)
            p.fillPath(path, base)
            p.setPen(QPen(QColor(255, 255, 255, 40), 1))
            p.drawPath(path)
            fg = QColor(255, 255, 255, 255 if self._enabled else 190)
        else:
            bg = qcolor(pal["btn"])
            if self._down:
                bg = qcolor(pal["accent"], 40)
            elif self._hover:
                bg = qcolor(pal["accent"], 26)
            p.fillPath(path, bg)
            p.setPen(QPen(qcolor(pal["edge"]), 1))
            p.drawPath(path)
            fg = qcolor(pal["ink"] if self._enabled else pal["faint"])

        p.setPen(fg)
        p.setFont(self._font)
        p.drawText(QRectF(self.rect()), int(Qt.AlignmentFlag.AlignCenter), self._text)


class Card(QWidget):
    """圆角半透明卡片：自己画底，子控件保持透明。"""

    def __init__(self, parent=None, radius: int = CARD_R):
        super().__init__(parent)
        self.radius = radius
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, False)

    def paintEvent(self, _e):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        pal = WINDOW.palette
        r = QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5)
        path = QPainterPath()
        path.addRoundedRect(r, self.radius, self.radius)
        p.fillPath(path, qcolor(pal["card"]))
        p.setPen(QPen(qcolor(pal["edge"]), 1))
        p.drawPath(path)
        # 顶部一线内高光，玻璃感的关键
        hl = QPainterPath()
        hl.addRoundedRect(r.adjusted(1, 1, -1, -1), self.radius - 1, self.radius - 1)
        p.setPen(QPen(QColor(255, 255, 255, 60 if not pal["dark"] else 26), 1))
        p.setClipPath(hl)
        p.drawLine(int(r.left()) + 12, int(r.top()) + 1, int(r.right()) - 12, int(r.top()) + 1)
        p.setClipping(False)


class Caption(QWidget):
    """卡片小标题：大写、字距拉开。"""

    def __init__(self, text: str, parent=None):
        super().__init__(parent)
        self.text = text
        self.setFixedHeight(18)
        self._font = _font(9.5, QFont.Weight.DemiBold)
        self._font.setLetterSpacing(QFont.SpacingType.AbsoluteSpacing, 1.1)

    def setText(self, text: str) -> None:
        self.text = text
        self.update()

    def paintEvent(self, _e):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setPen(qcolor(WINDOW.palette["dim"]))
        p.setFont(self._font)
        p.drawText(self.rect(), int(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter),
                   self.text.upper())


class StatCard(Card):
    """顶部数据卡：小标题 + 大数字。"""

    def __init__(self, key: str, value: str = "—", tone: str = "ink", parent=None):
        super().__init__(parent)
        self.key = key
        self.value = value
        self.tone = tone
        self._kfont = _font(9.5, QFont.Weight.DemiBold)
        self._kfont.setLetterSpacing(QFont.SpacingType.AbsoluteSpacing, 1.1)
        self._vfont = _mono(21, QFont.Weight.Bold)

    def setValue(self, value: str, tone: str = "ink") -> None:
        self.value = value
        self.tone = tone
        self.update()

    def paintEvent(self, e):
        super().paintEvent(e)
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        pal = WINDOW.palette
        p.setPen(qcolor(pal["dim"]))
        p.setFont(self._kfont)
        p.drawText(QRect(16, 12, self.width() - 32, 14),
                   int(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter), self.key)
        p.setPen(qcolor(pal.get(self.tone) or ("#c0392b" if self.tone == "bad" else pal["ink"])))
        p.setFont(self._vfont)
        p.drawText(QRect(14, 30, self.width() - 28, 30),
                   int(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter), self.value)


class ThemePicker(QWidget):
    """外观四宫格：比下拉框好看，也不受系统深色模式的调色板影响。"""

    changed = pyqtSignal(str)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.current = "liquid"
        self._hover = -1
        self.setMouseTracking(True)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self._f = _font(10.5, QFont.Weight.Medium)

    def setCurrent(self, name: str) -> None:
        self.current = name
        self.update()

    def _cell(self, index: int) -> QRect:
        gap = 6
        w = (self.width() - gap) // 2
        h = (self.height() - gap) // 2
        return QRect((index % 2) * (w + gap), (index // 2) * (h + gap), w, h)

    def _index_at(self, pos: QPoint) -> int:
        for i in range(len(THEME_ORDER)):
            if self._cell(i).contains(pos):
                return i
        return -1

    def mouseMoveEvent(self, e):
        idx = self._index_at(e.position().toPoint())
        if idx != self._hover:
            self._hover = idx
            self.update()

    def leaveEvent(self, _e):
        self._hover = -1
        self.update()

    def mousePressEvent(self, e):
        idx = self._index_at(e.position().toPoint())
        if idx >= 0:
            name = THEME_ORDER[idx]
            self.current = name
            self.update()
            self.changed.emit(name)

    def paintEvent(self, _e):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        pal = WINDOW.palette
        for i, name in enumerate(THEME_ORDER):
            r = QRectF(self._cell(i)).adjusted(0.5, 0.5, -0.5, -0.5)
            path = QPainterPath()
            path.addRoundedRect(r, 8, 8)
            selected = name == self.current
            if selected:
                p.fillPath(path, qcolor(pal["btn"]))
                p.setPen(QPen(qcolor(pal["edge"]), 1))
                p.drawPath(path)
                p.setPen(qcolor(pal["accent"]))
            else:
                if i == self._hover:
                    p.fillPath(path, qcolor(pal["accent"], 18))
                p.setPen(qcolor(pal["dim"]))
            p.setFont(self._f)
            p.drawText(r, int(Qt.AlignmentFlag.AlignCenter), THEMES[name]["label"])


class TrafficLights(QWidget):
    """macOS 三色按钮（自绘，因为窗口是无边框的）。

    踩过的坑：这个小控件曾经常常点不动 —— 因为它先被创建、而后建的标题文字
    控件正好压在它上面，鼠标事件被那层文字吃掉了。现在文字控件统一设成
    「鼠标穿透」，并且这里每个圆点单独判定、按下有回弹，绿灯补上最大化/还原。
    """

    GAP = 20          # 圆点中心间距
    D = 12            # 圆点直径

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setFixedSize(self.GAP * 3 - (self.GAP - self.D) - 2, 14)
        self._hover = -1
        self._down = -1
        self.setMouseTracking(True)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setToolTip("关闭 · 最小化 · 最大化")

    def _hit(self, pos: QPoint) -> int:
        """按圆点半径判定，落在间隙里不算点中。"""
        for i in range(3):
            left = i * self.GAP
            if left - 2 <= pos.x() <= left + self.D + 2 and -1 <= pos.y() <= 15:
                return i
        return -1

    def enterEvent(self, _e):
        self._hover = 0
        self.update()

    def leaveEvent(self, _e):
        self._hover = -1
        self._down = -1
        self.update()

    def mousePressEvent(self, e):
        if e.button() != Qt.MouseButton.LeftButton:
            return
        self._down = self._hit(e.position().toPoint())
        self.update()

    def mouseReleaseEvent(self, e):
        if e.button() != Qt.MouseButton.LeftButton:
            return
        idx = self._hit(e.position().toPoint())
        down, self._down = self._down, -1
        self.update()
        if idx < 0 or idx != down:
            return
        if idx == 0:
            WINDOW.close()
        elif idx == 1:
            WINDOW.showMinimized()
        else:
            WINDOW.toggle_zoom()

    def mouseMoveEvent(self, e):
        idx = self._hit(e.position().toPoint())
        if idx != self._hover:
            self._hover = idx
            self.update()

    def paintEvent(self, _e):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        pal = WINDOW.palette
        # 深色主题下圆点稍微压暗一点，否则在深底上刺眼
        colors = ["#ff5f57", "#febc2e", "#28c840"]
        if pal["dark"]:
            colors = ["#f2564e", "#f0ac24", "#22b93a"]
        show_marks = self._hover >= 0
        for i, col in enumerate(colors):
            x = i * self.GAP
            c = qcolor(col)
            if self._down == i:
                c = c.darker(118)
            elif show_marks and self._hover == i:
                c = c.lighter(108)
            p.setBrush(c)
            p.setPen(QPen(c.darker(120), 0.6))
            p.drawEllipse(QRectF(x, 1, self.D, self.D))
            if not show_marks:
                continue
            # 悬停时三个一起显符号，跟系统原生行为一致
            mark = QColor(50, 30, 20, 175)
            cx = x + self.D / 2
            if i == 0:
                p.setPen(QPen(mark, 1.3))
                p.drawLine(QPointF(cx - 2.6, 4.4), QPointF(cx + 2.6, 9.6))
                p.drawLine(QPointF(cx - 2.6, 9.6), QPointF(cx + 2.6, 4.4))
            elif i == 1:
                p.setPen(QPen(mark, 1.3))
                p.drawLine(QPointF(cx - 3, 7), QPointF(cx + 3, 7))
            else:
                # 两个对角三角形：系统里的「缩放」图形
                p.setPen(Qt.PenStyle.NoPen)
                p.setBrush(mark)
                p.drawPolygon(QPointF(cx - 3.2, 4.6), QPointF(cx - 3.2, 8.2),
                              QPointF(cx + 0.4, 4.6))
                p.drawPolygon(QPointF(cx + 3.2, 9.4), QPointF(cx + 3.2, 5.8),
                              QPointF(cx - 0.4, 9.4))


# ══════════════ 账号表 ══════════════
# 第三列是「最小宽度」：实际宽度按表头/内容里更宽的一边算，0 表示吃掉剩余空间
COLUMNS = [
    # 序号：账号第一次出现在配置里就固定下来，拖动排序 / 按列排序都不重新编号
    ("seq", "序号", 46, "right"),
    ("platform", "平台", 96, "left"),
    ("name", "账号", 0, "left"),
    ("today", "今日", 64, "center"),
    ("streak", "连签", 48, "right"),
    ("balance", "总积分", 90, "right"),
    ("gain", "今日+", 72, "right"),
    ("expire", "最早过期", 116, "right"),
    ("checkin", "上次签到", 88, "right"),
]
CELL_PAD = 12        # 数值列右侧留白：内容不贴边，也顺手当成列间距
EXPIRE_GAP = 10      # 「最早过期」里日期与分数之间的固定间距
NAME_MIN = 72        # 账号列的最窄宽度，再窄就没法看备注名了
ARROW_W = 10         # 表头排序箭头预留的宽度，避免排序时列宽跳动

COLUMN_TITLES = {key: title for key, title, _w, _a in COLUMNS}
# 平台按注册顺序（WorkBuddy → WorkBuddy AI → Trae）排，不按字母碰巧
PLATFORM_ORDER = {key: i for i, key in enumerate(providers.PROVIDERS)}


def _sort_number(value):
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _sort_time(value, fmt: str):
    if not value:
        return None
    try:
        return datetime.strptime(str(value), fmt)
    except ValueError:
        return None


def _sort_value(row: dict, key: str):
    """排序只认真实值，不解析显示文本；返回 None 表示「—」，统一排在最后。"""
    if key == "seq":
        return _sort_number(row.get("seq"))
    if key == "platform":
        return PLATFORM_ORDER.get(row.get("pkey"), len(PLATFORM_ORDER))
    if key == "name":
        return str(row.get("alias") or row.get("name") or "").casefold()
    if key == "today":
        return 1 if row.get("done") else 0
    if key == "streak":
        return _sort_number(row.get("raw_streak"))
    if key == "balance":
        return _sort_number(row.get("raw_balance"))
    if key == "gain":
        return _sort_number(row.get("raw_gain"))
    if key == "expire":
        # 和显示口径一致：日期或分数缺一个，这一格显示的就是「—」
        if row.get("expire_credits") is None:
            return None
        return _sort_time(row.get("raw_expire"), "%Y-%m-%d")
    if key == "checkin":
        return _sort_time(row.get("raw_checkin"), "%Y-%m-%d %H:%M:%S")
    return None


class AccountTable(QWidget):
    """自绘账号表：无网格线、行悬停、状态胶囊、等宽数字。

    行是可拖动的：按住一行上下拖，松手就落位，顺序会写回 accounts.json。
    """

    selected = pyqtSignal(int)
    activated = pyqtSignal(int)          # 双击：设置备注名
    moved = pyqtSignal(int, int)         # 拖动排序：(原位置, 新位置)
    notice = pyqtSignal(str)             # 排序 / 拖动受限的反馈，走运行日志

    ROW_H = 36
    HEAD_H = 30
    BAR_W = 6         # 竖向滚动条宽度（和运行日志同一套规格）
    BAR_GAP = 7       # 正文与滚动条之间的间距

    def __init__(self, parent=None):
        super().__init__(parent)
        self.rows: list[dict] = []       # 当前视图顺序
        self._raw_rows: list[dict] = []  # accounts.json 的手工顺序
        self._sort_key: str | None = None
        self._sort_dir = 1               # 1 升序，-1 降序
        self._hover = -1
        self._hover_col = -1
        self._sel = -1
        self._offset = 0
        self._press_idx = -1
        self._press_y = 0
        self._drag_from = -1
        self._drag_to = -1
        self._notice_sent = False
        self._drag_bar_y: float | None = None   # 拖动滚动条时指针相对滑块顶部的偏移
        self._hover_bar = False
        self.setMouseTracking(True)
        self._sync_tooltip()
        self._f_head = _font(9.5, QFont.Weight.DemiBold)
        self._f_head.setLetterSpacing(QFont.SpacingType.AbsoluteSpacing, 0.9)
        self._f_cell = _font(12.5)
        self._f_cell_b = _font(12.5, QFont.Weight.DemiBold)
        self._f_small = _font(10.5)
        self._f_mono = _mono(12)
        self._f_mono_b = _mono(12, QFont.Weight.DemiBold)
        self._f_mono_s = _mono(11)
        self._f_tag = _font(10)

    def setRows(self, rows: list[dict]) -> None:
        keep = self._source_index(self.selectedRow())
        self._raw_rows = list(rows)
        self._offset = 0
        self._apply_sort()
        self._restore_selection(keep)
        self.update()

    def _apply_sort(self) -> None:
        """按当前排序状态重排视图；默认顺序直接用配置顺序。

        「—」的取值是 None，单独摘出来垫在最后，升序降序都不会翻到前面，
        它们在末尾之间保持 accounts.json 里的相对位置。
        """
        if not self._sort_key:
            self.rows = list(self._raw_rows)
            return
        key = self._sort_key
        pairs = [(_sort_value(row, key), row) for row in self._raw_rows]
        valued = [(value, row) for value, row in pairs if value is not None]
        blank = [row for value, row in pairs if value is None]
        valued.sort(key=lambda item: item[0], reverse=self._sort_dir < 0)
        self.rows = [row for _value, row in valued] + blank

    def _source_index(self, row: dict | None) -> int:
        return -1 if row is None else int(row.get("_idx", -1))

    def _restore_selection(self, keep: int) -> None:
        """按配置下标找回原来选中的账号，排序 / 刷新都不会让选中框跳到别人身上。"""
        self._sel = -1
        if keep < 0:
            return
        for i, row in enumerate(self.rows):
            if self._source_index(row) == keep:
                self._sel = i
                return

    def _cycle_sort(self, key: str) -> None:
        """点击表头：升序 ↑ → 降序 ↓ → 恢复默认（无箭头）。"""
        if key != self._sort_key:
            self._sort_key, self._sort_dir = key, 1
        elif self._sort_dir > 0:
            self._sort_dir = -1
        else:
            self._reset_sort()
            return

        keep = self._source_index(self.selectedRow())
        self._apply_sort()
        self._restore_selection(keep)
        self._offset = 0
        self._notice_sent = False
        self.notice.emit("按「%s」%s排序（仅影响显示，不改 accounts.json）"
                         % (COLUMN_TITLES.get(key, key),
                            "升序" if self._sort_dir > 0 else "降序"))
        self._sync_tooltip()
        self.update()

    def _reset_sort(self) -> None:
        keep = self._source_index(self.selectedRow())
        self._sort_key, self._sort_dir = None, 1
        self._apply_sort()
        self._restore_selection(keep)
        self._offset = 0
        self._notice_sent = False
        self.notice.emit("已恢复默认顺序（accounts.json 的手工顺序）")
        self._sync_tooltip()
        self.update()

    def _sync_tooltip(self) -> None:
        """悬停在表头时讲清点击规则，悬停在行上时讲清当前能不能拖。"""
        if self._hover_col >= 0 and self._hover_col < len(COLUMNS):
            key = COLUMNS[self._hover_col][0]
            text = "点击表头排序：升序 → 降序 → 恢复默认"
            if key == self._sort_key:
                text += "（当前%s）" % ("升序" if self._sort_dir > 0 else "降序")
        elif self._sort_key:
            text = ("已按「%s」排序，拖动排序已暂停；点表头恢复默认顺序后可拖动"
                    % COLUMN_TITLES.get(self._sort_key, self._sort_key))
        else:
            text = "按住一行上下拖动，可以调整账号顺序"
        if text != self.toolTip():
            self.setToolTip(text)

    def contextMenuEvent(self, e):
        """表头右键：给一个比连点三次更直接的「恢复默认顺序」入口。"""
        if e.pos().y() > self.HEAD_H:
            return
        menu = QMenu(self)
        action = menu.addAction("恢复默认顺序")
        action.setEnabled(bool(self._sort_key))
        if menu.exec(e.globalPos()) == action and action.isEnabled():
            self._reset_sort()

    def selectedRow(self) -> dict | None:
        if 0 <= self._sel < len(self.rows):
            return self.rows[self._sel]
        return None

    def _expire_day(self, at: str) -> str:
        """2026-12-09 → 12-09；跨年的（2027-05-08）保留两位年号，避免看成今年。"""
        if len(at) >= 10:
            return at[5:] if at[:4] == str(datetime.now().year) else at[2:]
        return at

    def _expire_day_w(self) -> int:
        """日期槽宽度：按当前数据里最长的日期算，保证每行日期都能整段放下。"""
        fm = QFontMetrics(self._f_mono_s)
        w = fm.horizontalAdvance("00-00")
        for row in self.rows:
            at = str(row.get("expire_at") or "")
            if at:
                w = max(w, fm.horizontalAdvance(self._expire_day(at)))
        return w

    def _expire_num_w(self) -> int:
        """分数槽宽度：固定下来，日期与分数才是两栏，不会随数字长短串位。"""
        fm = QFontMetrics(self._f_mono)
        w = fm.horizontalAdvance("000.00")
        for row in self.rows:
            credits = row.get("expire_credits")
            if credits is not None:
                w = max(w, fm.horizontalAdvance(checkin_core.fmt_credits(credits)))
        return w

    def _avail_w(self) -> int:
        """正文可用宽度：滚动条槽始终预留，滚动条出现/消失时整表不会重排。"""
        return max(60, self.width() - self.BAR_W - self.BAR_GAP)

    def _col_rects(self) -> list[int]:
        """列宽 = max(最小宽度, 表头/内容最宽者 + CELL_PAD)，账号列吃掉剩余空间。

        数值不会因为列窄而挤成一团，右侧也始终留着和左边一致的空白。
        """
        fm_head = QFontMetrics(self._f_head)
        fm_cell = QFontMetrics(self._f_cell)
        fm_mono = QFontMetrics(self._f_mono)
        fm_mono_b = QFontMetrics(self._f_mono_b)
        fm_tag = QFontMetrics(self._f_tag)
        rows = self.rows

        def header_w(title: str) -> int:
            # 表头带 0.9px 字距，QFontMetrics 不包含它；再给排序箭头留一格
            return fm_head.horizontalAdvance(title.upper()) + 6 + ARROW_W

        def content_w(fm, key: str) -> int:
            vals = [str(r.get(key)) for r in rows if r.get(key) not in (None, "")]
            return max([0] + [fm.horizontalAdvance(v) for v in vals])

        expire_num = self._expire_num_w()

        # 紧凑档：只保证「表头/内容 + 右侧留白」都放得下
        need = {
            "seq": max(header_w("序号"), content_w(fm_mono, "seq")) + CELL_PAD,
            "platform": max(header_w("平台"), content_w(fm_cell, "platform")) + CELL_PAD,
            "today": fm_tag.horizontalAdvance("已签到") + 16 + CELL_PAD,
            "streak": max(header_w("连签"), content_w(fm_mono, "streak")) + CELL_PAD,
            "balance": max(header_w("总积分"), content_w(fm_mono, "balance")) + CELL_PAD,
            "gain": max(header_w("今日+"), content_w(fm_mono_b, "gain")) + CELL_PAD,
            "expire": max(header_w("最早过期"),
                          self._expire_day_w() + EXPIRE_GAP + expire_num) + CELL_PAD,
            "checkin": max(header_w("上次签到"), content_w(fm_mono, "checkin")) + CELL_PAD,
        }
        # 常规档：在内容宽度之外再给数值列留一点呼吸空间
        widths = {key: w for key, _t, w, _a in COLUMNS}
        for key, value in need.items():
            widths[key] = max(widths[key], value)

        fixed = sum(w for key, w in widths.items() if key != "name")
        if fixed + NAME_MIN > self._avail_w():
            # 窗口很窄：退到紧凑档，空间优先让给靠右的数值列，账号列收窄并自动省略
            widths.update(need)
            fixed = sum(w for key, w in widths.items() if key != "name")
        widths["name"] = max(NAME_MIN, self._avail_w() - fixed)
        return [widths[key] for key, _t, _w, _a in COLUMNS]

    def mouseMoveEvent(self, e):
        pos = e.position().toPoint()
        x, y = pos.x(), pos.y()

        # 滚动条：拖动中优先处理，其次是悬停高亮
        if self._drag_bar_y is not None:
            self._bar_drag_to(y)
            return
        if (self._in_bar_zone(x) and self._drag_from < 0
                and not self._thumb_rect().isNull()):
            if self._hover >= 0 or self._hover_col >= 0:
                self._hover = -1
                self._hover_col = -1
                self._sync_tooltip()
                self.update()
            if not self._hover_bar:
                self._hover_bar = True
                self.setCursor(Qt.CursorShape.PointingHandCursor)
                self.update()
            return
        if self._hover_bar:
            self._hover_bar = False
            self.setCursor(Qt.CursorShape.ArrowCursor)
            self.update()

        # 表头：可点击排序，鼠标变手型、当前列变色，给一点可点的暗示
        if y <= self.HEAD_H and self._drag_from < 0:
            col = self._col_at(pos.x())
            if col != self._hover_col or self._hover >= 0:
                self._hover_col = col
                self._hover = -1
                self.update()
            self._sync_tooltip()
            self.setCursor(Qt.CursorShape.PointingHandCursor if col >= 0
                           else Qt.CursorShape.ArrowCursor)
            return
        if self._hover_col >= 0:
            self._hover_col = -1
            self._sync_tooltip()
            self.update()

        # 拖动排序：按住左键并上下移动超过阈值才进入拖动态，
        # 否则单击选行会被轻微抖动误判成拖动。
        if (e.buttons() & Qt.MouseButton.LeftButton) and self._press_idx >= 0:
            if abs(y - self._press_y) > 5:
                if self._sort_key:
                    # 排序状态下视图顺序不等于配置顺序，拖动会写坏 accounts.json
                    if not self._notice_sent:
                        self._notice_sent = True
                        self.setCursor(Qt.CursorShape.ForbiddenCursor)
                        self.notice.emit(
                            "正在按「%s」%s排序，拖动已暂停；再点一次该表头恢复默认顺序后可拖动"
                            % (COLUMN_TITLES.get(self._sort_key, self._sort_key),
                               "升序" if self._sort_dir > 0 else "降序"))
                    return
                if self._drag_from < 0:
                    self._drag_from = self._press_idx
                    self._drag_to = self._press_idx
                    self.setCursor(Qt.CursorShape.ClosedHandCursor)
                self._drag_to = self._row_at(y)
                self._hover = self._drag_to
                self.update()
                return

        idx = self._row_at(y)
        if idx != self._hover:
            self._hover = idx
            self.update()
        # 排序时行不能拖，光标就不再给「可抓」的暗示
        if idx >= 0 and not self._sort_key:
            self.setCursor(Qt.CursorShape.OpenHandCursor)
        else:
            self.setCursor(Qt.CursorShape.ArrowCursor)

    def leaveEvent(self, _e):
        self._hover = -1
        self._hover_col = -1
        self._hover_bar = False
        self._sync_tooltip()
        if self._drag_from < 0 and self._drag_bar_y is None:
            self.setCursor(Qt.CursorShape.ArrowCursor)
        self.update()

    def _row_at(self, y: int) -> int:
        if y <= self.HEAD_H:
            return -1
        idx = int((y - self.HEAD_H) // self.ROW_H) + self._offset
        return idx if 0 <= idx < len(self.rows) else -1

    def _col_at(self, x: int) -> int:
        if x < 0:
            return -1
        edge = 0
        for i, cw in enumerate(self._col_rects()):
            if x < edge + cw:
                return i
            edge += cw
        return -1

    def mousePressEvent(self, e):
        if e.button() != Qt.MouseButton.LeftButton:
            return
        pos = e.position().toPoint()
        y = pos.y()

        thumb = self._thumb_rect() if self._in_bar_zone(pos.x()) else QRectF()
        if not thumb.isNull():
            if thumb.y() <= y <= thumb.y() + thumb.height():
                self._drag_bar_y = y - thumb.y()
            else:
                # 点在滑块外的轨道上：滑块中心直接跳到指针位置
                self._drag_bar_y = thumb.height() / 2
                self._bar_drag_to(y)
            self.setCursor(Qt.CursorShape.PointingHandCursor)
            return

        if y <= self.HEAD_H:
            col = self._col_at(pos.x())
            if col >= 0:
                self._cycle_sort(COLUMNS[col][0])
            return
        idx = self._row_at(y)
        self._press_y = y
        self._press_idx = idx
        self._notice_sent = False
        if idx >= 0:
            self._sel = idx
            self.update()
            self.selected.emit(idx)

    def mouseReleaseEvent(self, e):
        if e.button() != Qt.MouseButton.LeftButton:
            return
        if self._drag_bar_y is not None:
            self._drag_bar_y = None
            self._hover_bar = (self._in_bar_zone(e.position().x())
                               and not self._thumb_rect().isNull())
            self.setCursor(Qt.CursorShape.PointingHandCursor if self._hover_bar
                           else Qt.CursorShape.ArrowCursor)
            self.update()
            return
        if self._drag_from >= 0:
            src, dst = self._drag_from, self._drag_to
            self._reset_drag()
            if 0 <= dst < len(self.rows) and src != dst:
                self.moved.emit(src, dst)
            return
        self._press_idx = -1
        self._notice_sent = False
        if self._sort_key:
            self.setCursor(Qt.CursorShape.ArrowCursor)

    def _reset_drag(self) -> None:
        self._drag_from = -1
        self._drag_to = -1
        self._press_idx = -1
        self.setCursor(Qt.CursorShape.OpenHandCursor if self._hover >= 0
                       else Qt.CursorShape.ArrowCursor)
        self.update()

    def mouseDoubleClickEvent(self, e):
        pos = e.position().toPoint()
        if self._in_bar_zone(pos.x()) and not self._thumb_rect().isNull():
            return
        if pos.y() <= self.HEAD_H:
            # 连点表头时 Qt 会把第二下变成双击事件，这里补上那次循环
            col = self._col_at(pos.x())
            if col >= 0:
                self._cycle_sort(COLUMNS[col][0])
            return
        y = pos.y()
        if y > self.HEAD_H:
            idx = int((y - self.HEAD_H) // self.ROW_H) + self._offset
            if 0 <= idx < len(self.rows):
                self._sel = idx
                self.update()
                self.selected.emit(idx)
                self.activated.emit(idx)

    # ---------- 滚动条 ----------
    def _visible_rows(self) -> int:
        return max(1, (self.height() - self.HEAD_H) // self.ROW_H)

    def _max_offset(self) -> int:
        return max(0, len(self.rows) - self._visible_rows())

    def _thumb_rect(self) -> QRectF:
        """滑块位置：只在账号多到一屏放不下时才出现，和运行日志同一套画法。"""
        total, vis = len(self.rows), self._visible_rows()
        track_h = self.height() - self.HEAD_H
        if total <= vis or track_h <= 0:
            return QRectF()
        thumb_h = max(26.0, track_h * vis / total)
        free = track_h - thumb_h
        y = self.HEAD_H + free * (self._offset / max(1, total - vis))
        return QRectF(self.width() - self.BAR_W - 1, y + 1, self.BAR_W, thumb_h - 2)

    def _scroll_to(self, value: float) -> None:
        offset = min(self._max_offset(), max(0, int(round(value))))
        if offset != self._offset:
            self._offset = offset
            self.update()

    def wheelEvent(self, e):
        step = -1 if e.angleDelta().y() > 0 else 1
        self._scroll_to(self._offset + step)

    def _in_bar_zone(self, x: float) -> bool:
        return x >= self.width() - self.BAR_W - self.BAR_GAP

    def _bar_drag_to(self, y: float) -> None:
        thumb = self._thumb_rect()
        free = (self.height() - self.HEAD_H) - thumb.height()
        if free <= 0 or self._max_offset() <= 0:
            return
        top = min(max(0.0, y - (self._drag_bar_y or 0.0) - self.HEAD_H), free)
        self._scroll_to(self._max_offset() * top / free)

    def paintEvent(self, _e):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        pal = WINDOW.palette
        widths = self._col_rects()
        total_w = sum(widths)
        # 行数变少 / 窗口变高之后，旧的偏移可能超过新的上限，先收回合法范围
        self._offset = min(self._offset, self._max_offset())

        # 表头
        p.setFont(self._f_head)
        x = 0
        for i, ((key, title, _w, align), cw) in enumerate(zip(COLUMNS, widths)):
            rect = QRect(x, 0, cw, self.HEAD_H - 8)
            if align == "right":
                rect.adjust(0, 0, -CELL_PAD, 0)   # 表头与数值贴同一条右缘
            flag = {"left": Qt.AlignmentFlag.AlignLeft,
                    "right": Qt.AlignmentFlag.AlignRight,
                    "center": Qt.AlignmentFlag.AlignHCenter}[align]
            active = key == self._sort_key
            text = title.upper()
            if active:
                text += " " + ("↑" if self._sort_dir > 0 else "↓")
                p.setPen(qcolor(pal["accent"]))
            elif i == self._hover_col:
                p.setPen(qcolor(pal["ink"]))
            else:
                p.setPen(qcolor(pal["dim"]))
            p.drawText(rect, int(flag | Qt.AlignmentFlag.AlignVCenter), text)
            x += cw

        clip = QPainterPath()
        clip.addRect(QRectF(0, self.HEAD_H, self.width(), self.height() - self.HEAD_H))
        p.setClipPath(clip)

        exp_num_w = self._expire_num_w()

        visible = (self.height() - self.HEAD_H) // self.ROW_H + 1
        for i in range(self._offset, min(len(self.rows), self._offset + visible)):
            row = self.rows[i]
            y = self.HEAD_H + (i - self._offset) * self.ROW_H
            r = QRectF(2, y, total_w - 4, self.ROW_H - 2)

            if i == self._sel:
                path = QPainterPath()
                path.addRoundedRect(r, 9, 9)
                p.fillPath(path, qcolor(pal["select"]))
            elif i == self._hover or i == self._drag_from:
                path = QPainterPath()
                path.addRoundedRect(r, 9, 9)
                p.fillPath(path, qcolor(pal["hover"]))

            # 行分隔线（除最后一行）
            if i < len(self.rows) - 1:
                p.setPen(QPen(qcolor(pal["hair"]), 1))
                p.drawLine(int(r.left()) + 8, int(r.bottom()), int(r.right()) - 8, int(r.bottom()))

            x = 0
            for (key, _t, _w, align), cw in zip(COLUMNS, widths):
                cell = QRect(x, y, cw, self.ROW_H)
                flag = {"left": Qt.AlignmentFlag.AlignLeft,
                        "right": Qt.AlignmentFlag.AlignRight,
                        "center": Qt.AlignmentFlag.AlignHCenter}[align]
                flag |= Qt.AlignmentFlag.AlignVCenter

                if key == "seq":
                    p.setFont(self._f_mono_s)
                    p.setPen(qcolor(pal["faint"]))
                    p.drawText(cell.adjusted(0, 0, -CELL_PAD, 0), int(flag),
                               str(row.get("seq", "")))
                elif key == "name":
                    self._paint_name(p, cell, row)
                elif key == "today":
                    self._paint_tag(p, cell, row["today"], row.get("done", False))
                elif key == "expire":
                    self._paint_expire(p, cell, row, exp_num_w)
                elif key in ("streak", "balance", "gain", "checkin"):
                    text = str(row.get(key, "—"))
                    if text == "—":
                        p.setFont(self._f_mono)
                        p.setPen(qcolor(pal["faint"]))
                    else:
                        p.setFont(self._f_mono_b if key == "gain" else self._f_mono)
                        if key == "gain":
                            p.setPen(qcolor("#c0392b" if text.startswith("−") else pal["good"]))
                        elif key == "checkin":
                            p.setPen(qcolor(pal["dim"]))
                        else:
                            p.setPen(qcolor(pal["ink"]))
                    p.drawText(cell.adjusted(0, 0, -CELL_PAD, 0), int(flag), text)
                else:
                    p.setFont(self._f_cell)
                    p.setPen(qcolor(pal["dim"]))
                    p.drawText(cell, int(flag), str(row.get(key, "")))
                x += cw

        # 拖动中的落位提示：一条强调色横线，告诉用户会插到哪一格
        if self._drag_from >= 0 and 0 <= self._drag_to < len(self.rows):
            ty = self.HEAD_H + (self._drag_to - self._offset) * self.ROW_H
            if self._drag_to > self._drag_from:
                ty += self.ROW_H - 2
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(qcolor(pal["accent"]))
            p.drawRoundedRect(QRectF(6, ty - 1.2, total_w - 12, 2.6), 1.3, 1.3)

        # 滚动条：轨道常驻低对比，滑块悬停 / 拖动时加深，和运行日志同一套观感
        thumb = self._thumb_rect()
        if not thumb.isNull():
            track = QRectF(thumb.x(), self.HEAD_H + 1, self.BAR_W,
                           self.height() - self.HEAD_H - 2)
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(qcolor(pal["faint"], 24))
            p.drawRoundedRect(track, self.BAR_W / 2, self.BAR_W / 2)
            active = self._drag_bar_y is not None or self._hover_bar
            p.setBrush(qcolor(pal["dim"], 120 if active else 70))
            p.drawRoundedRect(thumb, self.BAR_W / 2, self.BAR_W / 2)

    def _paint_expire(self, p: QPainter, cell: QRect, row: dict,
                      num_slot: int) -> None:
        """最早过期列：「12-09 · 38.46」——固定两栏，日期和分数共一条基线。

        日期在日期槽里右对齐、分数在分数槽里右对齐，两槽宽度由整列数据算出来，
        所以每一行的日期右缘、间隔点、分数右缘都落在同一批位置上，不会上下错开。
        分数统一用主题的预警红（warn），日期和间隔点仍按原样着色，避免整列发红。
        """
        pal = WINDOW.palette
        fm_day = QFontMetrics(self._f_mono_s)
        fm_num = QFontMetrics(self._f_mono)
        right = cell.right() + 1 - CELL_PAD
        baseline = cell.top() + (cell.height() + fm_num.ascent() - fm_num.descent()) // 2

        at = str(row.get("expire_at") or "")
        credits = row.get("expire_credits")
        if not at or credits is None:
            p.setFont(self._f_mono)
            p.setPen(qcolor(pal["faint"]))
            p.drawText(QPointF(right - fm_num.horizontalAdvance("—"), baseline), "—")
            return

        day = self._expire_day(at)
        num = checkin_core.fmt_credits(credits)
        num_x = right - fm_num.horizontalAdvance(num)
        date_right = right - num_slot - EXPIRE_GAP
        day_x = date_right - fm_day.horizontalAdvance(day)
        dot_x = date_right + EXPIRE_GAP / 2 - fm_day.horizontalAdvance("·") / 2

        urgent = row.get("expire_days", 99) <= 3
        p.setFont(self._f_mono_s)
        p.setPen(qcolor("#e0663a" if urgent else pal["faint"]))
        p.drawText(QPointF(day_x, baseline), day)
        p.drawText(QPointF(dot_x, baseline), "·")
        p.setFont(self._f_mono)
        p.setPen(qcolor(pal["warn"]))
        p.drawText(QPointF(num_x, baseline), num)

    def _paint_name(self, p: QPainter, cell: QRect, row: dict) -> None:
        """账号列：有备注名就「备注名 + 淡色原账号」，没有就只显示原账号。"""
        pal = WINDOW.palette
        alias = str(row.get("alias") or "")
        raw = str(row.get("name") or "")
        flags = int(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)

        if not alias:
            fm = QFontMetrics(self._f_mono)
            p.setFont(self._f_mono)
            p.setPen(qcolor(pal["ink"]))
            p.drawText(cell, flags,
                       fm.elidedText(raw, Qt.TextElideMode.ElideRight, cell.width()))
            return

        fm = QFontMetrics(self._f_cell_b)
        shown = fm.elidedText(alias, Qt.TextElideMode.ElideRight, cell.width())
        p.setFont(self._f_cell_b)
        p.setPen(qcolor(pal["ink"]))
        p.drawText(cell, flags, shown)
        used = min(fm.horizontalAdvance(shown), cell.width())
        rest = cell.width() - used - 12
        if rest < 44:
            return
        fm2 = QFontMetrics(self._f_small)
        p.setFont(self._f_small)
        p.setPen(qcolor(pal["dim"]))
        p.drawText(QRect(cell.left() + used + 12, cell.top(), rest, cell.height()), flags,
                   fm2.elidedText(raw, Qt.TextElideMode.ElideRight, rest))

    def _paint_tag(self, p: QPainter, cell: QRect, text: str, done: bool) -> None:
        pal = WINDOW.palette
        p.setFont(self._f_tag)
        from PyQt6.QtGui import QFontMetrics
        fm = QFontMetrics(self._f_tag)
        w = fm.horizontalAdvance(text) + 16
        h = 20
        r = QRectF(cell.center().x() - w / 2, cell.center().y() - h / 2, w, h)
        path = QPainterPath()
        path.addRoundedRect(r, 6, 6)
        if done:
            p.fillPath(path, qcolor(pal["tag"]))
            p.setPen(qcolor(pal["dim"]))
        else:
            p.fillPath(path, qcolor(pal["accent"], 26))
            p.setPen(qcolor(pal["accent"]))
        p.drawText(r, int(Qt.AlignmentFlag.AlignCenter), text)


# ══════════════ 日志 ══════════════
class LogView(QWidget):
    LINE_H = 19
    BAR_W = 6          # 竖向滚动条宽度
    BAR_GAP = 7        # 正文与滚动条之间的间距
    SCROLL_STEP = 3    # 滚轮一次滚过的行数

    def __init__(self, parent=None):
        super().__init__(parent)
        self.lines: list[tuple[str, str, str]] = []   # (时间, 正文, 角色)
        self._rows: list[tuple[str, list[str], str]] = []   # 折行后的渲染块
        self._scroll = 0            # 已滚过的视觉行数
        self._rev = 0               # 内容版本，和宽度一起作为折行缓存键
        self._cache: tuple[int, int] | None = None
        self._stamp_w = 0
        self._drag_y: float | None = None   # 拖动滚动条时指针相对滑块顶部的偏移
        self._hover_bar = False
        self._f = _mono(10)
        self.setMouseTracking(True)

    def append(self, message: str) -> None:
        role = "dim"
        if message.startswith("+"):
            role = "good"
        elif "失败" in message or "错误" in message:
            role = "bad"
        elif message.startswith("已"):
            role = "good"
        stamp = datetime.now().strftime("%H:%M:%S")
        self.lines.append((stamp, message, role))
        self._rev += 1
        self._rebuild()
        self._scroll = self._max_scroll()   # 追加后自动跟到最新一条
        self.update()

    def clear(self) -> None:
        self.lines.clear()
        self._rev += 1
        self._rows = []
        self._scroll = 0
        self.update()

    # ---------- 折行 / 滚动 ----------
    def _visible_rows(self) -> int:
        return max(1, self.height() // self.LINE_H)

    def _total_rows(self) -> int:
        return sum(len(segs) for _s, segs, _r in self._rows)

    def _max_scroll(self) -> int:
        return max(0, self._total_rows() - self._visible_rows())

    def _text_width(self) -> int:
        # 滚动条的位置始终预留出来，避免滚动条出现/消失时整段日志重新折行
        return max(60, self.width() - self._stamp_w - self.BAR_W - self.BAR_GAP)

    @staticmethod
    def _wrap(fm: QFontMetrics, text: str, avail: int) -> list[str]:
        """按像素宽度逐字折行，保证每个字都落在面板内、不会被横向截断。"""
        out: list[str] = []
        cur, w = "", 0
        for ch in text:
            cw = fm.horizontalAdvance(ch)
            if cur and w + cw > avail:
                out.append(cur)
                cur, w = ch, cw
            else:
                cur += ch
                w += cw
        out.append(cur)
        return out

    def _rebuild(self) -> None:
        key = (self.width(), self._rev)
        if key == self._cache:
            return
        fm = QFontMetrics(self._f)
        self._stamp_w = fm.horizontalAdvance("00:00:00") + 8
        avail = self._text_width()
        self._rows = [(stamp, self._wrap(fm, text, avail), role)
                      for stamp, text, role in self.lines]
        self._cache = key

    def _thumb_rect(self) -> QRectF:
        """滑块位置：只在内容超过面板高度时才出现。"""
        total, vis = self._total_rows(), self._visible_rows()
        if total <= vis or self.height() <= 0:
            return QRectF()
        track_h = self.height()
        thumb_h = max(26.0, track_h * vis / total)
        y = (track_h - thumb_h) * (self._scroll / max(1, total - vis))
        return QRectF(self.width() - self.BAR_W - 1, y + 1, self.BAR_W, thumb_h - 2)

    def _scroll_to(self, value: float) -> None:
        self._scroll = min(self._max_scroll(), max(0, int(round(value))))
        self.update()

    def wheelEvent(self, e) -> None:
        step = -self.SCROLL_STEP if e.angleDelta().y() > 0 else self.SCROLL_STEP
        self._scroll_to(self._scroll + step)

    # ---------- 拖动滚动条 ----------
    def _in_bar_zone(self, x: float) -> bool:
        return x >= self.width() - self.BAR_W - self.BAR_GAP

    def _drag_to(self, mouse_y: float) -> None:
        thumb = self._thumb_rect()
        free = self.height() - thumb.height()
        max_scroll = self._max_scroll()
        if free <= 0 or max_scroll <= 0:
            return
        top = min(max(0.0, mouse_y - (self._drag_y or 0.0)), free)
        self._scroll_to(max_scroll * top / free)

    def mousePressEvent(self, e) -> None:
        if e.button() != Qt.MouseButton.LeftButton or not self._in_bar_zone(e.position().x()):
            return
        thumb = self._thumb_rect()
        if thumb.isNull():
            return
        if thumb.y() <= e.position().y() <= thumb.y() + thumb.height():
            self._drag_y = e.position().y() - thumb.y()
        else:
            self._drag_y = thumb.height() / 2
            self._drag_to(e.position().y())
        self.update()

    def mouseMoveEvent(self, e) -> None:
        if self._drag_y is not None:
            self._drag_to(e.position().y())
            return
        hover = self._in_bar_zone(e.position().x()) and not self._thumb_rect().isNull()
        if hover != self._hover_bar:
            self._hover_bar = hover
            self.setCursor(Qt.CursorShape.PointingHandCursor if hover else Qt.CursorShape.ArrowCursor)
            self.update()

    def mouseReleaseEvent(self, _e) -> None:
        if self._drag_y is not None:
            self._drag_y = None
            self.update()

    def leaveEvent(self, _e) -> None:
        if self._hover_bar:
            self._hover_bar = False
            self.setCursor(Qt.CursorShape.ArrowCursor)
            self.update()

    def paintEvent(self, _e):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        pal = WINDOW.palette
        self._rebuild()
        # 启动时的前几行是在布局完成前写进来的，那时算出的可见行数是错的；
        # 这里每次重绘把偏移收回合法范围，避免最早那一行永远显示不出来。
        self._scroll = min(self._scroll, self._max_scroll())
        p.setClipRect(self.rect())
        p.setFont(self._f)
        text_w = self._text_width()

        y = -self._scroll * self.LINE_H
        for stamp, segs, role in self._rows:
            block_h = len(segs) * self.LINE_H
            if y + block_h > 0 and y < self.height():
                if y >= 0:
                    p.setPen(qcolor(pal["faint"]))
                    p.drawText(QRect(0, y, self._stamp_w, self.LINE_H),
                               int(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter), stamp)
                color = {"good": pal["good"], "bad": "#c0392b"}.get(role, pal["dim"])
                p.setPen(qcolor(color))
                for j, seg in enumerate(segs):
                    row_y = y + j * self.LINE_H
                    if row_y + self.LINE_H <= 0 or row_y >= self.height():
                        continue
                    p.drawText(QRect(self._stamp_w, row_y, text_w, self.LINE_H),
                               int(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter), seg)
            y += block_h

        thumb = self._thumb_rect()
        if not thumb.isNull():
            # 细滑块：平时低对比，悬停/拖动时加深，跟卡片留白一个调子
            track = QRectF(thumb.x(), 1, self.BAR_W, self.height() - 2)
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(qcolor(pal["faint"], 24))
            p.drawRoundedRect(track, self.BAR_W / 2, self.BAR_W / 2)
            active = self._drag_y is not None or self._hover_bar
            p.setBrush(qcolor(pal["dim"], 120 if active else 70))
            p.drawRoundedRect(thumb, self.BAR_W / 2, self.BAR_W / 2)


# ══════════════ 主窗口 ══════════════
WINDOW: "CheckinWindow" = None  # type: ignore[assignment]


class CheckinWindow(QWidget):
    def __init__(self):
        super().__init__()
        global WINDOW
        WINDOW = self
        self.q: queue.Queue = queue.Queue()
        self.busy = False
        self.buttons: list[Button] = []
        self._drag_off: QPoint | None = None
        self._resize_from: tuple[QPoint, QRect] | None = None
        self._zoom_restore: QRect | None = None
        self._shadow: QPixmap | None = None
        self._shadow_size = QSize(0, 0)
        self._settings_loaded = False

        config = load_config()
        # 默认深空：和图标同一套深色调，也是用户选定的默认外观
        name = str(os.environ.get("AGENTQ_THEME") or config.get("ui_theme") or "night")
        self.theme_name = name if name in THEMES else "night"
        self.palette = THEMES[self.theme_name]

        self.setWindowTitle("签到中心")
        self.setWindowFlags(Qt.WindowType.FramelessWindowHint | Qt.WindowType.Window)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setMinimumSize(MIN_W, MIN_H)
        self.resize(WIN_W, WIN_H)
        self.setMouseTracking(True)

        self._build()
        self.refresh()
        self.log_view.append("界面已启动，共 %d 个账号" % len(load_config().get("accounts") or []))
        self.log_view.append("提示：按住账号行上下拖动可调整顺序（自动保存）")
        self._center()
        self.setFocus()

        self._timer = QTimer(self)
        self._timer.timeout.connect(self._poll)
        self._timer.start(100)
        QTimer.singleShot(700, self._maybe_auto_points)

    # ---------- 构建 ----------
    def _build(self) -> None:
        x = MARGIN
        y = MARGIN
        w = WIN_W - 2 * MARGIN

        # 顶部拖拽条
        self.lights = TrafficLights(self)
        self.lights.move(x + PAD + 2, y + 12)

        self.lbl_win_title = _Text(self, "签到中心", 11, "dim", QFont.Weight.Medium)
        self.lbl_win_title.setAlignment(Qt.AlignmentFlag.AlignCenter)

        # 标题区
        self.lbl_title = _Text(self, "签到中心", 24, "ink", QFont.Weight.Bold)
        self.lbl_points = _Text(self, "积分读取中 ...", 12.5, "accent", QFont.Weight.DemiBold, mono=True)
        self.lbl_summary = _Text(self, "", 11.5, "dim")
        self.lbl_summary.setAlignment(int(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter))

        self.btn_refresh = self._button("刷新积分", self.refresh_points)
        self.btn_checkin = self._button("立即签到", self.start_checkin, kind="accent")

        # 数据卡
        self.stat_total = StatCard("总积分", parent=self)
        self.stat_gain = StatCard("今日新增", tone="good", parent=self)
        self.stat_accounts = StatCard("账号 / 已签", parent=self)

        # 账号表卡
        self.card_table = Card(self)
        self.cap_table = Caption("账号", self.card_table)
        self.table = AccountTable(self.card_table)
        self.table.selected.connect(lambda _i: None)
        self.table.activated.connect(self._rename_at)
        self.table.moved.connect(self._move_row)
        self.table.notice.connect(self.log)

        # 操作卡
        self.card_ops = Card(self)
        self.cap_ops = Caption("操作", self.card_ops)
        self.btn_add = self._button("添加账号", self.add_account_dialog, parent=self.card_ops)
        self.btn_alias = self._button("设置备注名", self.rename_account, parent=self.card_ops)
        self.btn_del = self._button("删除选中账号", self.remove_account, parent=self.card_ops)
        self.btn_schedule = self._button("启用定时", self.toggle_schedule, parent=self.card_ops)

        self.lbl_theme = _Text(self.card_ops, "外观", 11.5, "dim")
        self.theme_picker = ThemePicker(self.card_ops)
        self.theme_picker.setCurrent(self.theme_name)
        self.theme_picker.changed.connect(self._on_theme_change)

        self.lbl_jitter = _Text(self.card_ops, "启动随机（秒）", 11.5, "dim")
        self.spin_jitter = NumField(self.card_ops, 0, 3600)
        self.lbl_gap = _Text(self.card_ops, "账号间隔（秒）", 11.5, "dim")
        self.spin_gap_min = NumField(self.card_ops, 0, 600)
        self.spin_gap_max = NumField(self.card_ops, 0, 600)
        # 只在用户真的改过之后才保存，避免刚打开就写盘
        self._save_timer = QTimer(self)
        self._save_timer.setSingleShot(True)
        self._save_timer.setInterval(700)
        self._save_timer.timeout.connect(self.save_settings)
        for field in (self.spin_jitter, self.spin_gap_min, self.spin_gap_max):
            field.textEdited.connect(lambda *_: self._save_timer.start())
            field.returnPressed.connect(self.save_settings)

        self.lbl_hint = _Text(self.card_ops, "", 10.5, "faint", wrap=True)

        # 日志卡
        self.card_log = Card(self)
        self.cap_log = Caption("运行日志", self.card_log)
        self.log_view = LogView(self.card_log)
        self.btn_clear = self._button("清空日志", self.clear_log, h=28, parent=self.card_log)

        # 红绿灯必须在最上层：标题文字虽然已经鼠标穿透，但显式抬一次更保险
        self.lights.raise_()
        self._apply_palette()

    def _button(self, text: str, slot, kind: str = "ghost", h: int = 32,
                parent: QWidget | None = None) -> Button:
        btn = Button(text, kind=kind, parent=parent or self, h=h)
        btn.clicked.connect(slot)
        if kind != "accent":
            self.buttons.append(btn)
        return btn

    # ---------- 布局 ----------
    def resizeEvent(self, _e):
        self._layout()
        self._shadow = None

    def _layout(self) -> None:
        w = self.width()
        h = self.height()
        left = MARGIN
        right = w - MARGIN
        top = MARGIN
        inner_w = right - left

        self.lights.move(left + PAD + 2, top + 13)
        self.lbl_win_title.setGeometry(left + PAD, top + 6, inner_w - 2 * PAD, 22)

        # 标题行
        hy = top + BAR_H + 10
        self.lbl_title.setGeometry(left + PAD, hy, 260, 34)
        self.lbl_points.setGeometry(left + PAD, hy + 36, 620, 22)

        bw_check = 108
        bw_ref = 92
        bx = right - PAD - bw_check
        self.btn_checkin.setGeometry(bx, hy + 8, bw_check, 32)
        bx -= 8 + bw_ref
        self.btn_refresh.setGeometry(bx, hy + 8, bw_ref, 32)
        self.lbl_summary.setGeometry(bx - 300, hy + 14, 292, 20)

        # 数据卡
        sy = hy + HEAD_H + 4
        gap = GAP
        cw = (inner_w - 2 * PAD - 2 * gap) // 3
        sx = left + PAD
        stats = (self.stat_total, self.stat_gain, self.stat_accounts)
        for card in stats:
            card.setGeometry(sx, sy, cw, HERO_H)
            sx += cw + gap

        # 三栏
        by = sy + HERO_H + gap
        bh = h - MARGIN - by
        table_w = inner_w - 2 * PAD - 2 * gap - OPS_W - LOG_W
        tx = left + PAD
        ox = tx + table_w + gap
        lx = ox + OPS_W + gap

        self.card_table.setGeometry(tx, by, table_w, bh)
        self.card_ops.setGeometry(ox, by, OPS_W, bh)
        self.card_log.setGeometry(lx, by, LOG_W, bh)
        self._card_rects = [c.geometry() for c in stats] + [
            self.card_table.geometry(), self.card_ops.geometry(), self.card_log.geometry()]

        self._layout_table()
        self._layout_ops()
        self._layout_log()

    def _layout_table(self) -> None:
        c = self.card_table
        cw, ch = c.width(), c.height()
        self.cap_table.setGeometry(PAD, PAD - 2, cw - 2 * PAD, 18)
        self.table.setGeometry(PAD - 2, PAD + 24, cw - 2 * PAD + 4, ch - PAD * 2 - 22)

    def _layout_ops(self) -> None:
        c = self.card_ops
        cw, ch = c.width(), c.height()
        self.cap_ops.setGeometry(PAD, PAD - 2, cw - 2 * PAD, 18)
        inner = cw - 2 * PAD
        y = PAD + 26
        for btn in (self.btn_add, self.btn_alias, self.btn_del, self.btn_schedule):
            btn.setGeometry(PAD, y, inner, 32)
            y += 38
        y += 6
        self.lbl_theme.setGeometry(PAD, y, inner, 18)
        y += 21
        self.theme_picker.setGeometry(PAD, y, inner, 56)
        y += 66
        self.lbl_jitter.setGeometry(PAD, y, inner, 18)
        y += 21
        self.spin_jitter.setGeometry(PAD, y, inner, 24)
        y += 32
        self.lbl_gap.setGeometry(PAD, y, inner, 18)
        y += 21
        half = (inner - 10) // 2
        self.spin_gap_min.setGeometry(PAD, y, half, 24)
        self.spin_gap_max.setGeometry(PAD + half + 10, y, half, 24)
        self.lbl_hint.setGeometry(PAD, y + 40, inner, 96)

    def _layout_log(self) -> None:
        c = self.card_log
        cw, ch = c.width(), c.height()
        self.cap_log.setGeometry(PAD, PAD - 2, cw - 2 * PAD, 18)
        self.btn_clear.setGeometry(PAD, ch - PAD - 28, cw - 2 * PAD, 28)
        self.log_view.setGeometry(PAD, PAD + 24, cw - 2 * PAD, ch - PAD * 2 - 24 - 34)

    # ---------- 绘制 ----------
    def paintEvent(self, _e):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        pal = self.palette
        panel = QRectF(MARGIN, MARGIN, self.width() - 2 * MARGIN, self.height() - 2 * MARGIN)

        # 投影
        if self._shadow is None or self._shadow_size != self.size():
            self._shadow = self._make_shadow()
            self._shadow_size = self.size()
        if self._shadow is not None:
            p.drawPixmap(0, 0, self._shadow)

        path = QPainterPath()
        path.addRoundedRect(panel, RADIUS, RADIUS)

        # 投影只该留在窗口外面；把面板内部擦掉，否则半透明面板底下压着一层灰
        p.setCompositionMode(QPainter.CompositionMode.CompositionMode_Clear)
        p.fillPath(path, QColor(0, 0, 0, 255))
        p.setCompositionMode(QPainter.CompositionMode.CompositionMode_SourceOver)

        # 底色渐变（panel < 1.0 时桌面会从面板后面透出来）
        alpha = int(round(255 * float(pal.get("panel", 1.0))))
        grad = QLinearGradient(panel.topLeft(), panel.bottomRight())
        for pos, col in pal["gradient"]:
            c = qcolor(col)
            c.setAlpha(alpha)
            grad.setColorAt(pos, c)
        p.fillPath(path, grad)

        # 柔光团（裁在圆角里）
        p.save()
        p.setClipPath(path)
        for cx, cy, rr, col in pal["blobs"]:
            center = QPointF(panel.left() + panel.width() * cx,
                             panel.top() + panel.height() * cy)
            radius = panel.width() * rr
            rad = QRadialGradient(center, radius)
            c = qcolor(col)
            # 光团只做淡淡一层染色，否则几团叠起来会把半透明面板糊成不透明
            c.setAlpha(int(alpha * 0.38))
            rad.setColorAt(0.0, c)
            c2 = QColor(c)
            c2.setAlpha(0)
            rad.setColorAt(1.0, c2)
            p.fillRect(self.rect(), rad)
        p.restore()

        # 外描边
        p.setPen(QPen(QColor(255, 255, 255, 90 if not pal["dark"] else 40), 1))
        p.drawPath(path)

        # 卡片投影：叠几层半透明圆角矩形，近似高斯扩散
        base = 20 if not pal["dark"] else 56
        for rect in getattr(self, "_card_rects", []):
            for dy, grow, ratio in ((1, 0, 1.0), (2, 1, 0.62), (4, 2, 0.38), (7, 3, 0.2)):
                rr = QRectF(rect).adjusted(-grow, -grow + dy, grow, grow + dy)
                sp = QPainterPath()
                sp.addRoundedRect(rr, CARD_R + grow, CARD_R + grow)
                p.fillPath(sp, QColor(22, 18, 48, int(base * ratio)))

    def _make_shadow(self) -> QPixmap | None:
        try:
            from PIL import Image, ImageDraw, ImageFilter
        except Exception:
            return None
        w, h = self.width(), self.height()
        spread = 22
        img = Image.new("RGBA", (w, h), (0, 0, 0, 0))
        d = ImageDraw.Draw(img)
        d.rounded_rectangle((MARGIN, MARGIN + 10, w - MARGIN - 1, h - MARGIN + 10),
                            radius=RADIUS, fill=(18, 16, 40, self.palette["shadow"]))
        img = img.filter(ImageFilter.GaussianBlur(spread * 0.62))
        data = img.tobytes("raw", "RGBA")
        qimg = QImage(data, w, h, QImage.Format.Format_RGBA8888).copy()
        return QPixmap.fromImage(qimg)

    # ---------- 窗口拖动 / 缩放 ----------
    def _hit_edge(self, pos: QPoint) -> str:
        m = MARGIN + 6
        right = self.width() - m
        bottom = self.height() - m
        near_r = pos.x() > right - 14
        near_b = pos.y() > bottom - 14
        if near_r and near_b:
            return "br"
        return ""

    def mousePressEvent(self, e):
        pos = e.position().toPoint()
        if e.button() != Qt.MouseButton.LeftButton:
            return
        if self._hit_edge(pos) == "br":
            self._resize_from = (e.globalPosition().toPoint(), self.geometry())
            return
        if pos.y() < MARGIN + BAR_H + 8:
            self._drag_off = e.globalPosition().toPoint() - self.frameGeometry().topLeft()

    def mouseMoveEvent(self, e):
        pos = e.position().toPoint()
        if self._resize_from is not None:
            start, geo = self._resize_from
            delta = e.globalPosition().toPoint() - start
            self.resize(max(MIN_W, geo.width() + delta.x()),
                        max(MIN_H, geo.height() + delta.y()))
            return
        if self._drag_off is not None:
            self.move(e.globalPosition().toPoint() - self._drag_off)
            return
        self.setCursor(Qt.CursorShape.SizeFDiagCursor
                       if self._hit_edge(pos) == "br" else Qt.CursorShape.ArrowCursor)

    def mouseReleaseEvent(self, _e):
        self._drag_off = None
        self._resize_from = None

    def keyPressEvent(self, e):
        if e.key() == Qt.Key.Key_Escape:
            self.close()

    def toggle_zoom(self) -> None:
        """绿灯：在「铺满当前屏幕」和「原来大小」之间切换。

        无边框窗口用 showMaximized() 在 macOS 上会丢掉圆角和透明底，
        直接改 geometry 行为完全可控，也不会跳走标题栏。
        """
        if self._zoom_restore is not None:
            restore, self._zoom_restore = self._zoom_restore, None
            self.setGeometry(restore)
            return
        screen = (QGuiApplication.screenAt(self.frameGeometry().center())
                  or QGuiApplication.primaryScreen())
        if screen is None:
            return
        self._zoom_restore = self.geometry()
        self.setGeometry(screen.availableGeometry())

    def _center(self) -> None:
        screen = QGuiApplication.primaryScreen()
        if screen is None:
            return
        geo = screen.availableGeometry()
        self.move(geo.center().x() - self.width() // 2,
                  max(geo.top() + 10, geo.center().y() - self.height() // 2))

    # ---------- 外观 ----------
    def _apply_palette(self) -> None:
        self.palette = THEMES[self.theme_name]
        self._shadow = None
        self._style_controls()
        self.theme_picker.setCurrent(self.theme_name)
        for w in self.findChildren(QWidget):
            w.update()
        self.update()

    def _style_controls(self) -> None:
        pal = self.palette
        ink = qcolor(pal["ink"]).name()
        edge = qcolor(pal["edge"]).name(QColor.NameFormat.HexArgb)
        spin_qss = f"""
            QLineEdit {{
                background: {qcolor(pal["btn"]).name(QColor.NameFormat.HexArgb)};
                color: {ink};
                border: 1px solid {edge};
                border-radius: 7px;
                padding-left: 8px;
                padding-right: 8px;
                font-family: "SF Mono";
                font-size: 11px;
                selection-background-color: {qcolor(pal["accent"], 110).name(QColor.NameFormat.HexArgb)};
                selection-color: #ffffff;
            }}
            QLineEdit:focus {{ border-color: {qcolor(pal["accent"]).name()}; }}
        """
        for spin in (self.spin_jitter, self.spin_gap_min, self.spin_gap_max):
            spin.setStyleSheet(spin_qss)
            spin.setAlignment(Qt.AlignmentFlag.AlignRight)
        for lbl in self.findChildren(_Text):
            lbl.apply_palette(pal)

    def _on_theme_change(self, name: str) -> None:
        if name not in THEMES:
            return
        self.theme_name = name
        self._apply_palette()
        config = load_config()
        if config.get("ui_theme") != name:
            config["ui_theme"] = name
            save_config(config)
        self.log("外观已切换为「%s」" % THEMES[name]["label"])

    # ---------- 日志 / 队列 ----------
    def log(self, message: str) -> None:
        self.q.put(("log", message))

    def clear_log(self) -> None:
        self.log_view.clear()

    def _set_busy(self, busy: bool) -> None:
        self.busy = busy
        for btn in self.buttons + [self.btn_checkin]:
            btn.setEnabled(not busy)

    def _poll(self) -> None:
        try:
            while True:
                kind, payload = self.q.get_nowait()
                if kind == "log":
                    self.log_view.append(payload)
                elif kind == "done":
                    self._set_busy(False)
                    self.refresh()
        except queue.Empty:
            pass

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

    # ---------- 数据 ----------
    def _assign_seq(self, config: dict, accounts: list[dict]) -> None:
        """给还没编号的账号分配序号，写进 accounts.json。

        序号只增不复用：拖动排序、按列排序都只改显示顺序，账号本身永远带着
        第一次分配到的号；删掉账号留下的空号不再分给别人，避免同一个号指到
        不同账号。分配只发生一次，之后刷新不会再改。
        """
        used = [a["seq"] for a in accounts if isinstance(a.get("seq"), int)]
        next_seq = max(used, default=0) + 1
        assigned = 0
        for account in accounts:
            if not isinstance(account.get("seq"), int):
                account["seq"] = next_seq
                next_seq += 1
                assigned += 1
        if assigned:
            config["accounts"] = accounts
            save_config(config)
            self.log("已为 %d 个账号分配固定序号（写入 accounts.json）" % assigned)

    def refresh(self) -> None:
        config = load_config()
        state = load_state()
        cache = (checkin_core.load_balances().get("accounts") or {})
        today = beijing_today()
        accounts = config.get("accounts") or []
        self._assign_seq(config, accounts)

        totals: dict = {}
        missing: dict = {}
        gain_total = 0.0
        rows: list[dict] = []
        for account in accounts:
            name = account.get("name") or "(未命名)"
            pkey = providers.key_of(account)
            label = providers.LABELS[pkey]
            has_token = str(account.get("access_token") or "").startswith("eyJ")
            record = state.get("%s:%s" % (pkey, name))
            entry = cache.get("%s:%s" % (pkey, name)) or {}
            balance = entry.get("balance")
            gain = entry.get("gain") if entry.get("gain_date") == today else None

            if balance is None:
                missing[label] = missing.get(label, 0) + 1
                balance_text = "—"
            else:
                totals[label] = round(totals.get(label, 0) + balance, 2)
                balance_text = checkin_core.fmt_credits(balance)
            if gain:
                gain_total += gain
                gain_text = ("+" if gain > 0 else "−") + checkin_core.fmt_credits(abs(gain))
            else:
                gain_text = "—"

            # 上次签到：只认签到成功时写下的时间；老状态只有 at（当天时间），
            # 就用今天的北京日期拼回去。没有记录就显示「—」，不猜。
            checkin_stamp = (record or {}).get("updated_at")
            if not checkin_stamp and record and record.get("at"):
                checkin_stamp = "%s %s" % (today, record["at"])

            rows.append({
                "_idx": len(rows),               # accounts.json 里的原始位置，排序后仍能找回同一行
                "pkey": pkey,
                "platform": label,
                "seq": str(account["seq"]),
                "name": name,
                "alias": account.get("alias") or "",
                "today": "已签到" if record else "待签到",
                "done": bool(record),
                "streak": (record or {}).get("streak") or "—",
                "balance": balance_text,
                "gain": gain_text,
                "has_token": has_token,
                # 排序用的真实值：显示文本会被格式化/省略，不能拿来比大小
                "raw_streak": (record or {}).get("streak") or None,
                "raw_balance": balance,
                "raw_gain": gain or None,
                # 最早一批要过期的积分：哪天、多少分（Trae 没有接口，显示「—」）
                "expire_at": entry.get("expire_at") or "",
                "expire_credits": entry.get("expire_credits"),
                "expire_days": _days_until(entry.get("expire_at")),
                "raw_expire": entry.get("expire_at") or None,
                "checkin": _short_stamp(checkin_stamp),
                "raw_checkin": checkin_stamp or None,
            })

        self.table.setRows(rows)
        self.cap_table.setText("账号 · %d" % len(rows))

        done = sum(1 for a in accounts
                   if "%s:%s" % (providers.key_of(a), a.get("name") or "") in state)
        enabled = schedule_enabled()
        self.lbl_summary.setText("账号 %d · 已签 %d · 定时%s"
                                 % (len(accounts), done, "已启用" if enabled else "未启用"))
        self.lbl_points.setText(self._points_text(totals, missing, gain_total))

        grand = round(sum(totals.values()), 2) if totals else 0.0
        self.stat_total.setValue(_num(grand) if totals else "—")
        if gain_total:
            self.stat_gain.setValue(
                ("+" if gain_total > 0 else "−") + _num(abs(gain_total)),
                "good" if gain_total > 0 else "bad")
        else:
            self.stat_gain.setValue("—", "faint")
        self.stat_accounts.setValue("%d · %d" % (len(accounts), done))

        self.btn_schedule.setText("停用定时" if enabled else "启用定时")

        if not self._settings_loaded:
            self.spin_jitter.setValue(int(config.get("start_jitter_seconds", 180)))
            self.spin_gap_min.setValue(int(config.get("account_gap_min", 5)))
            self.spin_gap_max.setValue(int(config.get("account_gap_max", 10)))
            self._settings_loaded = True

        if not accounts:
            self.lbl_hint.setText("还没有账号。点「添加账号」，每个号加一次。")
        elif not all(str(a.get("access_token") or "").startswith("eyJ") for a in accounts):
            self.lbl_hint.setText("有账号缺少有效令牌，签到时会跳过。")
        elif not enabled:
            self.lbl_hint.setText("先点「立即签到」确认积分到账，再启用定时。")
        else:
            self.lbl_hint.setText("每天 09:05 / 12:05 / 15:05 / 18:05 / 21:05 自动检查，已签账号零请求跳过。")

    def _points_text(self, totals: dict, missing: dict, gain_total: float) -> str:
        parts = ["%s %s" % (label, _num(value)) for label, value in totals.items()]
        text = ("积分 " + " · ".join(parts)) if parts else "积分 —"
        if gain_total:
            text += " · 今日 %s%s" % ("+" if gain_total > 0 else "−", _num(abs(gain_total)))
        hidden = sum(missing.values())
        if hidden:
            text += "（%d 个暂无余额）" % hidden
        return text

    def _maybe_auto_points(self) -> None:
        try:
            stamp = datetime.strptime(
                str(checkin_core.load_balances().get("updated") or ""), "%Y-%m-%d %H:%M:%S")
            fresh = (datetime.now() - stamp) < timedelta(minutes=20)
        except (ValueError, TypeError):
            fresh = False
        if not fresh and not self.busy:
            self.refresh_points()

    # ---------- 动作 ----------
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
                self.log("已停用定时" if result.returncode == 0
                         else "停用失败：%s" % result.stderr[:150])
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
            self.log("已启用定时，写入 %s" % PLIST_DST if result.returncode == 0
                     else "启用失败：%s" % (result.stderr or "")[:200])
        self._async(start)

    def save_settings(self) -> None:
        jitter = self.spin_jitter.value()
        gap_min = self.spin_gap_min.value()
        gap_max = self.spin_gap_max.value()
        if gap_max < gap_min:
            self.log("设置无效：「间隔止」不能小于「间隔起」。")
            return
        config = load_config()
        config.update({"start_jitter_seconds": jitter,
                       "account_gap_min": gap_min, "account_gap_max": gap_max})
        save_config(config)
        self.log("设置已保存：启动错峰 %ds，账号间隔 %d~%ds" % (jitter, gap_min, gap_max))

    def _move_row(self, src: int, dst: int) -> None:
        """把第 src 个账号挪到第 dst 位，顺序直接写回 accounts.json。

        表格的行和配置里的 accounts 是一一对应的（refresh 按配置顺序生成行），
        所以这里按下标改数组就行；改完立刻刷新，下拉逻辑也不会错位。
        """
        config = load_config()
        accounts = config.get("accounts") or []
        if not (0 <= src < len(accounts) and 0 <= dst < len(accounts)) or src == dst:
            return
        item = accounts.pop(src)
        accounts.insert(dst, item)
        config["accounts"] = accounts
        save_config(config)
        name = item.get("alias") or item.get("name") or "账号"
        self.log("已调整顺序：%s → 第 %d 位（已保存）" % (name, dst + 1))
        self.refresh()
        self.table._sel = dst
        self.table.update()

    def rename_account(self) -> None:
        """给选中的账号设置备注名。"""
        row = self.table.selectedRow()
        if row is None:
            self.log("请先在账号表里点选一行，再设置备注名。")
            return
        self._rename_row(row)

    def _rename_at(self, index: int) -> None:
        if 0 <= index < len(self.table.rows):
            self._rename_row(self.table.rows[index])

    def _rename_row(self, row: dict) -> None:
        dlg = RenameDialog(self, row.get("alias") or "", row.get("name") or "")
        if dlg.exec() != QDialog.DialogCode.Accepted:
            return
        alias = (dlg.value() or "").strip()
        config = load_config()
        for account in config.get("accounts") or []:
            same_platform = providers.LABELS[providers.key_of(account)] == row["platform"]
            same_name = (account.get("name") or "(未命名)") == row["name"]
            if same_platform and same_name:
                if alias:
                    account["alias"] = alias
                else:
                    account.pop("alias", None)
                break
        else:
            self.log("没找到对应账号，配置可能已被外部改动，请刷新。")
            return
        save_config(config)
        self.log("备注名已更新：%s → %s" % (row["name"], alias or "（已清除）"))
        self.refresh()

    def remove_account(self) -> None:
        row = self.table.selectedRow()
        if row is None:
            self.log("请先在账号表里点选一行。")
            return
        platform_label, name = row["platform"], row["name"]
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
        import trae_auth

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
            self.log("已导入 Trae 账号 %s（令牌不入日志）" % account.get("name"))
        self._async(job)

    def add_account_dialog(self) -> None:
        AddAccountDialog(self).exec()


class _Text(QWidget):
    """轻量文字控件：比 QLabel 更好控字距和颜色，切换主题时统一改。"""

    def __init__(self, parent, text: str, size: float, role: str,
                 weight=QFont.Weight.Normal, mono: bool = False, wrap: bool = False):
        super().__init__(parent)
        self.text = text
        self.role = role
        self.wrap = wrap
        self._font = _mono(size, weight) if mono else _font(size, weight)
        if role == "faint":
            self._font = _font(size, weight)
        self._align = int(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignTop)
        # 纯装饰文字：不吃鼠标事件。否则压在红绿灯/标题栏上的文字会把点击吞掉，
        # 表现就是「三色按钮点不动、窗口也拖不动」。
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)

    def setText(self, text: str) -> None:
        if text != self.text:
            self.text = text
            self.update()

    def text_(self) -> str:
        return self.text

    def setAlignment(self, flag: int) -> None:
        self._align = int(flag)

    def apply_palette(self, pal: dict) -> None:
        self.update()

    def paintEvent(self, _e):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setFont(self._font)
        p.setPen(qcolor(WINDOW.palette[self.role]))
        flags = self._align | (int(Qt.TextFlag.TextWordWrap) if self.wrap else 0)
        p.drawText(self.rect(), flags, self.text)


class NumField(QLineEdit):
    """数字输入框。

    没用 QSpinBox：它和样式表一起用时（尤其是 NoButtons），内部 QLineEdit 会被算成
    零宽，数字直接看不见。QLineEdit 自己样式最稳，反正也不要上下箭头。
    """

    def __init__(self, parent=None, lo: int = 0, hi: int = 3600):
        super().__init__(parent)
        self._lo = lo
        self._hi = hi
        self.setValidator(QIntValidator(lo, hi, self))
        self.setAlignment(Qt.AlignmentFlag.AlignRight)
        self.setFixedHeight(24)

    def value(self) -> int:
        try:
            return max(self._lo, min(self._hi, int(self.text() or 0)))
        except ValueError:
            return self._lo

    def setValue(self, value: int) -> None:  # noqa: N802 - 与 Qt 命名保持一致
        self.setText(str(int(value)))


# ══════════════ 弹窗 ══════════════
class RenameDialog(QDialog):
    """给账号起一个备注名。留空即清除。"""

    def __init__(self, parent, current: str, raw_name: str):
        super().__init__(parent)
        self.setWindowTitle("设置备注名")
        self.setModal(True)
        self.setFixedSize(430, 212)
        self.setStyleSheet("""
            QDialog { background: #ffffff; }
            QLabel { color: #14161c; font-size: 12px; }
            QLineEdit {
                background: #f5f6f8; border: 1px solid #e2e4ea; border-radius: 8px;
                padding: 8px 10px; font-size: 13px; color: #14161c;
            }
            QLineEdit:focus { border-color: #1a6df0; background: #ffffff; }
        """)

        lay = QVBoxLayout(self)
        lay.setContentsMargins(22, 18, 22, 18)
        lay.setSpacing(8)

        # macOS 的标题栏不显眼，正文里再放一个标题，不然弹窗像半截
        title = QLabel("设置备注名")
        title.setStyleSheet("color:#14161c; font-size:14px; font-weight:600;")
        lay.addWidget(title)

        tip = QLabel("给「%s」起个好认的名字。留空表示清除备注。" % raw_name)
        tip.setWordWrap(True)
        tip.setStyleSheet("color:#6b7280; font-size:11.5px;")
        lay.addWidget(tip)
        lay.addSpacing(2)

        self.edit = QLineEdit(current)
        self.edit.setPlaceholderText("例如：公司号 / 个人主力")
        self.edit.setMaxLength(24)
        lay.addWidget(self.edit)

        lay.addStretch(1)
        row = QHBoxLayout()
        row.addStretch(1)
        cancel = Button("取消", parent=self, palette=DIALOG_PALETTE)
        cancel.clicked.connect(self.reject)
        ok = Button("保存", kind="accent", parent=self, palette=DIALOG_PALETTE)
        ok.clicked.connect(self.accept)
        row.addWidget(cancel)
        row.addWidget(ok)
        lay.addLayout(row)

        self.edit.returnPressed.connect(self.accept)
        self.edit.selectAll()
        self.edit.setFocus()

    def value(self) -> str:
        return self.edit.text().strip()


# ══════════════ 添加账号对话框 ══════════════
class AddAccountDialog(QDialog):
    # 后台线程不能直接碰控件，统一用信号回到 GUI 线程
    _say_sig = pyqtSignal(str, str)
    _accept_sig = pyqtSignal()

    def __init__(self, app: CheckinWindow):
        super().__init__(app)
        self.app = app
        self.setWindowTitle("添加账号")
        self.setModal(True)
        self.setFixedSize(520, 430)
        self.setStyleSheet("""
            QDialog { background: #ffffff; }
            QLabel { color: #14161c; font-size: 12px; }
            QLineEdit {
                background: #f5f6f8; border: 1px solid #e2e4ea; border-radius: 8px;
                padding: 7px 9px; font-size: 13px; color: #14161c;
            }
            QLineEdit:focus { border-color: #1a6df0; background: #ffffff; }
            QComboBox {
                background: #f5f6f8; border: 1px solid #e2e4ea; border-radius: 8px;
                padding: 6px 9px; font-size: 13px; color: #14161c;
            }
        """)
        self._build()

    def _build(self) -> None:
        from PyQt6.QtWidgets import QLabel, QVBoxLayout, QHBoxLayout

        root = QVBoxLayout(self)
        root.setContentsMargins(22, 20, 22, 18)
        root.setSpacing(10)

        top = QHBoxLayout()
        top.addWidget(QLabel("平台"))
        self.combo = QComboBox()
        self.combo.addItems(["WorkBuddy", "WorkBuddy AI", "Trae"])
        top.addWidget(self.combo, 1)
        root.addLayout(top)

        self.phone = QLineEdit()
        self.phone.setPlaceholderText("手机号")
        self.code = QLineEdit()
        self.code.setPlaceholderText("短信验证码")
        root.addWidget(self.phone)
        root.addWidget(self.code)

        self.status = QLabel("")
        self.status.setWordWrap(True)
        self.status.setStyleSheet("color:#0a8a5f; font-size:11.5px;")
        root.addWidget(self.status)

        btns = QHBoxLayout()
        self.btn_send = Button("发送验证码", parent=self, palette=DIALOG_PALETTE)
        self.btn_send.clicked.connect(self._send_sms)
        self.btn_ok = Button("完成登录", kind="accent", parent=self, palette=DIALOG_PALETTE)
        self.btn_ok.clicked.connect(self._finish)
        self.btn_trae = Button("导入本机 Trae 账号", kind="accent", parent=self,
                               palette=DIALOG_PALETTE)
        self.btn_trae.clicked.connect(lambda: (self.accept(), self.app.import_trae()))
        self.btn_intl = Button("Google 授权登录", kind="accent", parent=self,
                               palette=DIALOG_PALETTE)
        self.btn_intl.clicked.connect(self._intl_login)
        for b in (self.btn_send, self.btn_ok, self.btn_trae, self.btn_intl):
            btns.addWidget(b)
        btns.addStretch(1)
        root.addLayout(btns)
        root.addStretch(1)

        self.combo.currentIndexChanged.connect(self._switch)
        self._say_sig.connect(self._say)
        self._accept_sig.connect(self.accept)
        self._switch(0)

    def _switch(self, index: int) -> None:
        is_wb = index == 0
        is_intl = index == 1
        self.phone.setVisible(is_wb)
        self.code.setVisible(is_wb)
        self.btn_send.setVisible(is_wb)
        self.btn_ok.setVisible(is_wb)
        self.btn_intl.setVisible(is_intl)
        self.btn_trae.setVisible(index == 2)

    def _say(self, text: str, color: str = "#6b7280") -> None:
        self.status.setText(text)
        self.status.setStyleSheet("color:%s; font-size:11.5px;" % color)

    def _send_sms(self) -> None:
        import workbuddy_login as wl
        phone = self.phone.text().strip()
        if not phone:
            self._say("请先填手机号", "#c0392b")
            return
        self._say("正在发送验证码 ...")
        ctx = wl.make_context(False)

        def worker():
            result = wl.post(wl.SEND_SMS_URL, {"phone": phone}, ctx)
            ok = result.get("code") == 0
            text = ("验证码已发送（约 300 秒内有效）" if ok
                    else "发送失败：%s" % wl.friendly(result.get("msg")).splitlines()[0])
            self._say_sig.emit(text, "#0a8a5f" if ok else "#c0392b")
        threading.Thread(target=worker, daemon=True).start()

    def _finish(self) -> None:
        import workbuddy_login as wl
        phone = self.phone.text().strip()
        code = self.code.text().strip()
        if not phone or not code:
            self._say("手机号和验证码都要填", "#c0392b")
            return
        self._say("正在登录 ...")
        ctx = wl.make_context(False)

        def worker():
            result = wl.post(wl.LOGIN_URL,
                             {"login_method": "phone", "phone": phone, "sms_code": code}, ctx)
            if result.get("code") != 0:
                self._say_sig.emit(
                    "登录失败：%s" % wl.friendly(result.get("msg")).splitlines()[0], "#c0392b")
                return
            data = result.get("data") or {}
            at = data.get("accessToken") or data.get("access_token") or ""
            rt = data.get("refreshToken") or data.get("refresh_token") or ""
            if not (at.startswith("eyJ") and rt.startswith("eyJ")):
                self._say_sig.emit("响应缺少有效令牌", "#c0392b")
                return
            wl.append_line(TOKENS, "%s:%s:%s" % (phone, at, rt))
            imported = subprocess.run(
                [PYTHON, str(HERE / "add_account.py"), "--file", str(TOKENS)],
                cwd=str(HERE), capture_output=True, text=True,
            )
            if imported.returncode != 0:
                self._say_sig.emit("写入配置失败，请看运行日志", "#c0392b")
                return
            self.app.log("已添加 WorkBuddy 账号 %s（令牌未显示）" % phone)
            self._accept_sig.emit()
        threading.Thread(target=worker, daemon=True).start()

    def _intl_login(self) -> None:
        import workbuddy_intl_login as wil
        self._say("正在申请授权会话 ...")

        def say(text):
            self._say_sig.emit(str(text), "#6b7280")

        def worker():
            try:
                account = wil.login(timeout_s=300, on_status=say, on_url=lambda u: None)
            except Exception as exc:
                self._say_sig.emit("登录失败：%s" % exc, "#c0392b")
                return
            try:
                wil.save_account(CONFIG, account)
            except Exception as exc:
                self._say_sig.emit("写入配置失败：%s" % exc, "#c0392b")
                return
            self.app.log("已添加国际版账号 %s（令牌未显示）" % account["name"])
            self._accept_sig.emit()
        threading.Thread(target=worker, daemon=True).start()


def run() -> int:
    app = QApplication(sys.argv)
    app.setApplicationName("签到中心")
    app.setQuitOnLastWindowClosed(True)
    # 固定 Fusion + 亮色调色板：界面配色全由主题控制，不能被系统深色模式改写
    app.setStyle("Fusion")
    base = QPalette()
    base.setColor(QPalette.ColorRole.Window, QColor("#f4f5f7"))
    base.setColor(QPalette.ColorRole.WindowText, QColor("#14161c"))
    base.setColor(QPalette.ColorRole.Text, QColor("#14161c"))
    base.setColor(QPalette.ColorRole.ButtonText, QColor("#14161c"))
    base.setColor(QPalette.ColorRole.Base, QColor("#ffffff"))
    base.setColor(QPalette.ColorRole.AlternateBase, QColor("#f4f5f7"))
    base.setColor(QPalette.ColorRole.ToolTipBase, QColor("#ffffff"))
    base.setColor(QPalette.ColorRole.ToolTipText, QColor("#14161c"))
    base.setColor(QPalette.ColorRole.Highlight, QColor("#1a6df0"))
    base.setColor(QPalette.ColorRole.HighlightedText, QColor("#ffffff"))
    app.setPalette(base)
    win = CheckinWindow()
    win.show()
    shot = os.environ.get("AGENTQ_SHOT")
    if shot:                       # 自查用：把窗口按原分辨率存成 PNG 后退出
        def grab():
            win.grab().save(shot)
            app.quit()
        QTimer.singleShot(1500, grab)
    return app.exec()


if __name__ == "__main__":
    raise SystemExit(run())
