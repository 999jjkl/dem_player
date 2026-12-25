# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 999jjkl
"""skin.py — declarative skin engine for the Groove layout.

A skin is a folder:

    manifest.json   name, default window size, irregular-window support, theme
    layout.json     widgets: id, type, rect, z, text, action, sprite, style...
    assets/         sprite sheets (normal / hover / pressed / disabled), fonts

The folder may also be packed as a zip (UI/GrooveUI.zip); the player reads the
zip at runtime so a skin can be replaced without rebuilding the exe.

The engine builds a SkinWindow from layout.json. Widgets are square-cornered,
draw their sprite (or a procedural fill), and expose the small QLabel-ish API
the controller already uses (setText, setPixmap, setValue...).

"""
from __future__ import annotations

import json
import os
import re
import zipfile
from pathlib import Path

from PySide6.QtCore import QPointF, QRect, QRectF, QSize, Qt
from PySide6.QtGui import (
    QColor, QFont, QFontDatabase, QIcon, QPainter, QPainterPath, QPen, QPixmap,
    QPolygonF,
)
from PySide6.QtWidgets import QHBoxLayout, QLabel, QVBoxLayout, QWidget

STATE_NORMAL = "normal"
STATE_HOVER = "hover"
STATE_PRESSED = "pressed"
STATE_DISABLED = "disabled"


# ---------------------------------------------------------------- helpers
def rgb(value):
    s = str(value or "").lstrip("#")
    if len(s) == 3:
        s = "".join(c * 2 for c in s)
    try:
        return (int(s[0:2], 16), int(s[2:4], 16), int(s[4:6], 16))
    except (ValueError, IndexError):
        return (0, 0, 0)


def qcolor(value, fallback="#FFFFFF"):
    """CSS-ish colour: #rgb, #rrggbb, rgba(r,g,b,a) or a named colour."""
    text = str(value or "").strip()
    if not text:
        text = fallback
    if text.startswith("rgba(") and text.endswith(")"):
        parts = [p.strip() for p in text[5:-1].split(",")]
        if len(parts) == 4:
            try:
                r, g, b = (int(float(p)) for p in parts[:3])
                a = int(float(parts[3]) * 255) if float(parts[3]) <= 1 else int(float(parts[3]))
                return QColor(r, g, b, max(0, min(255, a)))
            except ValueError:
                return QColor(fallback)
    return QColor(text)


_VAR_RE = re.compile(r"\{([A-Za-z_][A-Za-z0-9_]*)\}")


def render_template(text, variables):
    """Replace {name} in a label with the current binder values."""
    if "{" not in str(text):
        return str(text)

    def sub(match):
        return str(variables.get(match.group(1), ""))

    return _VAR_RE.sub(sub, str(text))


def _weight(value):
    try:
        v = int(value)
    except (TypeError, ValueError):
        return QFont.Weight.Normal
    return QFont.Weight(max(1, min(99, v)))


# ---------------------------------------------------------------- skin
class Skin:
    def __init__(self, source):
        self.path = Path(source)
        self._zip = None
        self._zip_bytes = {}
        if self.path.suffix.lower() == ".zip":
            # read everything into memory and close the handle: the player must
            # not lock UI/GrooveUI.zip while it is running
            with zipfile.ZipFile(str(self.path)) as archive:
                for name in archive.namelist():
                    self._zip_bytes[name] = archive.read(name)
            self.folder = self.path
        else:
            self.folder = self.path
            self.assets = self.folder / "assets"
        self.manifest = self._read_json("manifest.json")
        self.layout = self._read_json("layout.json")
        self._pixmaps = {}
        self.name = self.manifest.get("name", self.folder.stem)
        win = self.manifest.get("window", {})
        self.width = int(win.get("width", 900))
        self.height = int(win.get("height", 600))
        self.irregular = bool(win.get("irregular", True))
        self.hide_mouse = bool(self.manifest.get("hide_mouse", False))
        self.settings_style = dict(self.manifest.get("settings", {}))
        self.strings = dict(self.manifest.get("strings", {}))
        # window behaviour the skin is allowed to change
        self.resizable = bool(win.get("resizable", False))
        drag = str(win.get("drag", "always")).strip().lower()
        self.drag_mode = drag if drag in ("always", "top", "settings", "never") else "always"
        self.custom_border = bool(win.get("custom_border", True))
        self.controls = dict(win.get("controls", {}))
        self.min_size = tuple(win.get("min_size", [560, 420]))
        self.always_on_top = bool(win.get("always_on_top", False))
        try:
            self.opacity = max(0.2, min(1.0, float(win.get("opacity", 1.0))))
        except (TypeError, ValueError):
            self.opacity = 1.0

    def _read_bytes(self, name):
        if self._zip_bytes:
            return self._zip_bytes[name]
        return (self.folder / name).read_bytes()

    def _read_json(self, name):
        return json.loads(self._read_bytes(name).decode("utf-8"))

    def pixmap(self, name):
        if not name:
            return None
        if name in self._pixmaps:
            return self._pixmaps[name]
        pm = None
        try:
            data = self._read_bytes("assets/" + name)
            candidate = QPixmap()
            if candidate.loadFromData(data):
                pm = candidate
        except (KeyError, FileNotFoundError, OSError):
            pm = None
        self._pixmaps[name] = pm
        return pm

    def specs(self):
        items = list(self.layout.get("widgets", []))
        items.sort(key=lambda w: (int(w.get("z", 0)), 0))
        return items

    def theme(self):
        t = dict(self.manifest.get("theme", {}))
        t.setdefault("text", "#F2F2F5")
        t.setdefault("sub", "rgba(255,255,255,0.62)")
        t.setdefault("line", "rgba(255,255,255,0.12)")
        t.setdefault("accent", None)
        t.setdefault("font", "Segoe UI")
        return t


# ---------------------------------------------------------------- widgets
class SkinWidget(QWidget):
    def __init__(self, window, spec):
        super().__init__(window)
        self.window_ref = window
        self.spec = spec
        self.spec_id = spec.get("id", "")
        self.state = STATE_NORMAL
        self.collapsed = False
        self.setMouseTracking(True)
        self.setAttribute(Qt.WidgetAttribute.WA_NoSystemBackground, True)

    # -- geometry from layout
    def rect_tuple(self):
        r = self.spec.get("rect") or [0, 0, 10, 10]
        return (int(r[0]), int(r[1]), int(r[2]), int(r[3]))

    def collapsed_rect(self):
        r = self.spec.get("collapsed_rect")
        return tuple(int(v) for v in r) if r else None

    # -- painting helpers
    def paint_fill(self, painter, rect, state):
        style = self.spec.get("style", {})
        fill = style.get(f"fill_{state}") or style.get("fill")
        if fill:
            painter.fillRect(rect, qcolor(fill))
        border = style.get("border")
        if border:
            painter.setPen(QPen(qcolor(border), float(style.get("border_width", 1))))
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.drawRect(QRectF(rect).adjusted(0.5, 0.5, -0.5, -0.5))

    def paint_sprite(self, painter, rect, state):
        sprite = self.spec.get("sprite") or {}
        pm = self.window_ref.skin.pixmap(sprite.get("image"))
        frames = sprite.get("frames") or {}
        frame = frames.get(state) or frames.get(STATE_NORMAL)
        if pm is None or not frame:
            return False
        src = QRect(*[int(v) for v in frame])
        painter.drawPixmap(rect, pm, src)
        return True

    def paint(self, painter):
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        rect = self.rect()
        if not self.paint_sprite(painter, rect, self.state):
            self.paint_fill(painter, rect, self.state)
        self.paint_extra(painter, rect)

    def paint_extra(self, painter, rect):
        pass

    def paintEvent(self, _event):
        painter = QPainter(self)
        self.paint(painter)
        painter.end()

    # -- states
    def enterEvent(self, event):
        if not self.spec.get("disabled"):
            self.state = STATE_HOVER
            self.update()
        super().enterEvent(event)

    def leaveEvent(self, event):
        self.state = STATE_NORMAL
        self.update()
        super().leaveEvent(event)

    def mousePressEvent(self, event):
        try:
            top = self.window()
            top.raise_()
            top.activateWindow()
        except Exception:
            pass
        if event.button() == Qt.MouseButton.LeftButton and not self.spec.get("disabled"):
            self.state = STATE_PRESSED
            self.update()
            event.accept()
            return
        super().mousePressEvent(event)

    def mouseReleaseEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton and not self.spec.get("disabled"):
            self.state = STATE_HOVER if self.underMouse() else STATE_NORMAL
            self.update()
            if self.rect().contains(event.position().toPoint()):
                self.window_ref.trigger(self.spec_id, self.spec)
            event.accept()
            return
        super().mouseReleaseEvent(event)

    def set_collapsed(self, collapsed):
        self.collapsed = collapsed
        rect = self.collapsed_rect() if collapsed else None
        if rect:
            self.setGeometry(*rect)
        if self.spec.get("hide_when_collapsed"):
            self.setVisible(not collapsed)
        self.update()

    # -- compatibility with the controller's QLabel usage
    def setText(self, text):
        self._text = str(text or "")
        self.update()

    def text(self):
        return getattr(self, "_text", "")

    def setPixmap(self, pm):
        self._pixmap = pm
        self.update()

    def setScaledContents(self, _flag):
        pass

    def set_accent_color(self, _color):
        self.update()

    def clear(self):
        self._pixmap = None
        self._text = ""
        self.update()

    def setAlignment(self, _flag):
        pass


class SkinPanel(SkinWidget):
    pass


class SkinImage(SkinWidget):
    def __init__(self, window, spec):
        super().__init__(window, spec)
        self._pixmap = None

    def paint_extra(self, painter, rect):
        pm = getattr(self, "_pixmap", None)
        if pm is not None and not pm.isNull():
            scaled = pm.scaled(rect.size(), Qt.AspectRatioMode.KeepAspectRatioByExpanding,
                               Qt.TransformationMode.SmoothTransformation)
            x = max(0, (scaled.width() - rect.width()) // 2)
            y = max(0, (scaled.height() - rect.height()) // 2)
            painter.drawPixmap(rect, scaled.copy(x, y, rect.width(), rect.height()))


class SkinLabel(SkinWidget):
    def __init__(self, window, spec):
        super().__init__(window, spec)
        self._text = str(spec.get("text", ""))
        self._align = {
            "left": Qt.AlignmentFlag.AlignLeft,
            "center": Qt.AlignmentFlag.AlignHCenter,
            "right": Qt.AlignmentFlag.AlignRight,
        }.get(str(spec.get("align", "left")), Qt.AlignmentFlag.AlignLeft)

    def text(self):
        return self._text

    def paint_extra(self, painter, rect):
        font_spec = self.spec.get("font", {})
        f = QFont(self.window_ref.font_family)
        f.setPointSizeF(float(font_spec.get("size", 9.5)))
        f.setWeight(_weight(font_spec.get("weight", 400)))
        painter.setFont(f)
        painter.setPen(self.window_ref.color_for(self.spec.get("color", "text")))
        text = render_template(self._text, getattr(self.window_ref, "vars", {}))
        painter.drawText(QRectF(rect), self._align | Qt.AlignmentFlag.AlignVCenter, text)


class SkinButton(SkinWidget):
    def __init__(self, window, spec):
        super().__init__(window, spec)
        self._text = str(spec.get("text", ""))
        self._active = False

    def set_active(self, active):
        self._active = bool(active)
        self.update()

    def paint_extra(self, painter, rect):
        style = self.spec.get("style", {})
        accent = self.window_ref.color_for("accent")
        if self._active:
            painter.fillRect(rect, qcolor("rgba(255,255,255,0.07)"))
            if style.get("active_bar", True):
                painter.fillRect(QRectF(rect.x(), rect.y() + 7, 2.5, rect.height() - 14), accent)
        glyph = self.spec.get("glyph")
        if glyph == "play" and self.spec.get("dynamic") == "playpause" \
                and getattr(self.window_ref, "playing", False):
            glyph = "pause"
        text = "" if (self.collapsed and self.spec.get("hide_text_when_collapsed", True)) else self._text
        if glyph:
            self._glyph(painter, glyph, rect, accent if (self._active or style.get("filled")) else
                        self.window_ref.color_for("text"))
        if text:
            font_spec = self.spec.get("font", {})
            f = QFont(self.window_ref.font_family)
            f.setPointSizeF(float(font_spec.get("size", 9.5)))
            f.setWeight(_weight(font_spec.get("weight", 400)))
            painter.setFont(f)
            color = accent if self._active else self.window_ref.color_for(self.spec.get("color", "text"))
            painter.setPen(color)
            left = 42 if glyph else 12
            painter.drawText(QRectF(rect.x() + left, rect.y(), rect.width() - left - 8, rect.height()),
                             Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter, text)
        if style.get("circle"):
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(accent)
            painter.drawEllipse(QRectF(rect).adjusted(1, 1, -1, -1))
            self._glyph(painter, glyph or "play", rect, qcolor("#08181d"))

    def _glyph(self, painter, name, rect, color):
        cx, cy = rect.center().x() + 0.5, rect.center().y() + 0.5
        s = min(rect.width(), rect.height()) * 0.22
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(color)
        if name == "play":
            painter.drawPolygon(QPolygonF([
                QPointF(cx - s * 0.7, cy - s * 1.1), QPointF(cx - s * 0.7, cy + s * 1.1),
                QPointF(cx + s * 1.15, cy)]))
        elif name == "pause":
            painter.fillRect(QRectF(cx - s * 0.75, cy - s * 1.05, s * 0.55, s * 2.1), color)
            painter.fillRect(QRectF(cx + s * 0.2, cy - s * 1.05, s * 0.55, s * 2.1), color)
        elif name == "prev":
            for x in (-1.15, -0.05):
                painter.drawPolygon(QPolygonF([
                    QPointF(cx + s * x, cy - s), QPointF(cx + s * x, cy + s),
                    QPointF(cx + s * (x + 1.05), cy)]))
        elif name == "next":
            for x in (-1.15, -0.05):
                painter.drawPolygon(QPolygonF([
                    QPointF(cx + s * x, cy - s), QPointF(cx + s * x, cy + s),
                    QPointF(cx + s * (x + 1.05), cy)]))
        elif name == "shuffle":
            pen = QPen(color, 1.6)
            pen.setCapStyle(Qt.PenCapStyle.RoundCap)
            painter.setPen(pen)
            painter.drawLine(QPointF(cx - 6, cy + 5), QPointF(cx + 6, cy - 5))
            painter.drawLine(QPointF(cx - 6, cy - 5), QPointF(cx + 6, cy + 5))
            painter.setPen(Qt.PenStyle.NoPen)
            painter.drawPolygon(QPolygonF([QPointF(cx + 2, cy - 7), QPointF(cx + 7, cy - 5), QPointF(cx + 4, cy - 1)]))
            painter.drawPolygon(QPolygonF([QPointF(cx + 2, cy + 7), QPointF(cx + 7, cy + 5), QPointF(cx + 4, cy + 1)]))
        elif name == "repeat":
            pen = QPen(color, 1.6)
            painter.setPen(pen)
            painter.drawArc(QRectF(cx - 7, cy - 7, 14, 14), 40 * 16, 280 * 16)
            painter.setPen(Qt.PenStyle.NoPen)
            painter.drawPolygon(QPolygonF([QPointF(cx + 2, cy - 8), QPointF(cx + 8, cy - 7), QPointF(cx + 4, cy - 2)]))
        elif name == "back":
            pen = QPen(color, 1.8)
            painter.setPen(pen)
            painter.drawLine(QPointF(cx + 4, cy - 7), QPointF(cx - 4, cy))
            painter.drawLine(QPointF(cx + 4, cy + 7), QPointF(cx - 4, cy))
        elif name == "min":
            painter.fillRect(QRectF(cx - 6, cy - 0.5, 12, 1.6), color)
        elif name == "max":
            pen = QPen(color, 1.4)
            painter.setPen(pen)
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.drawRect(QRectF(cx - 5, cy - 5, 10, 10))
        elif name == "close":
            pen = QPen(color, 1.7)
            painter.setPen(pen)
            painter.drawLine(QPointF(cx - 5, cy - 5), QPointF(cx + 5, cy + 5))
            painter.drawLine(QPointF(cx + 5, cy - 5), QPointF(cx - 5, cy + 5))
        elif name == "more":
            for dx in (-5, 0, 5):
                painter.drawEllipse(QPointF(cx + dx, cy), 1.5, 1.5)
        elif name in ("home", "clock", "bars", "disc", "gear"):
            self._nav_glyph(painter, name, rect, color)

    def _nav_glyph(self, painter, name, rect, color):
        r = QRectF(rect.x() + 14, rect.y() + (rect.height() - 18) / 2, 18, 18)
        p = painter
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(color)
        if name == "home":
            p.drawPolygon(QPolygonF([
                QPointF(r.center().x(), r.top()), QPointF(r.right(), r.center().y()),
                QPointF(r.left(), r.center().y())]))
            p.fillRect(QRectF(r.left() + 3, r.center().y() - 1, r.width() - 6, r.height() / 2 + 1), color)
        elif name == "clock":
            p.drawEllipse(r.adjusted(1, 1, -1, -1))
            p.setBrush(qcolor("#101014"))
            p.drawRect(QRectF(r.center().x() - 1, r.center().y() - 5, 2, 7))
            p.drawRect(QRectF(r.center().x() - 1, r.center().y() - 1, 6, 2))
        elif name == "bars":
            for i, h in enumerate((7, 13, 17, 11, 5)):
                p.fillRect(QRectF(r.left() + i * 4, r.center().y() - h / 2, 3, h), color)
        elif name == "disc":
            p.drawEllipse(r)
            p.setBrush(qcolor("#101014"))
            p.drawEllipse(r.adjusted(6, 6, -6, -6))
        elif name == "gear":
            p.drawEllipse(r.adjusted(2, 2, -2, -2))
            p.setBrush(qcolor("#101014"))
            p.drawEllipse(r.adjusted(7, 7, -7, -7))


class SkinProgress(SkinWidget):
    """Drop-in for TextBar: setValue / value / setBarLength / text / setText."""

    def __init__(self, window, spec):
        super().__init__(window, spec)
        self._value = 0
        self._times = ""

    def setValue(self, value):
        self._value = max(0, min(1000, int(value or 0)))
        self.update()

    def value(self):
        return self._value

    def setBarLength(self, _n):
        pass

    def text(self):
        return "[      ]"

    def setText(self, text):
        tail = str(text or "")
        if "]" in tail:
            tail = tail.split("]", 1)[1].strip()
        self._times = tail
        self.update()

    def paint_extra(self, painter, rect):
        accent = self.window_ref.color_for("accent")
        style = self.spec.get("style", {})
        bar_h = int(style.get("bar_height", 4))
        y = rect.y() + (rect.height() - bar_h) / 2
        painter.fillRect(QRectF(rect.x(), y, rect.width(), bar_h), qcolor("rgba(255,255,255,0.22)"))
        painter.fillRect(QRectF(rect.x(), y, rect.width() * self._value / 1000.0, bar_h), accent)
        if self._times:
            painter.setPen(qcolor("rgba(255,255,255,0.55)"))
            f = QFont(self.window_ref.font_family)
            f.setPointSizeF(7.0)
            painter.setFont(f)
            painter.drawText(QRectF(rect.x(), rect.y() + bar_h + 3, rect.width(), 12),
                             Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter, self._times)


class SkinVolume(SkinWidget):
    def __init__(self, window, spec):
        super().__init__(window, spec)
        self._value = 50

    def setValue(self, value):
        self._value = max(0, min(100, int(value or 0)))
        self.update()

    def value(self):
        return self._value

    def setBarLength(self, _n):
        pass

    def paint_extra(self, painter, rect):
        accent = self.window_ref.color_for("accent")
        painter.setPen(qcolor("rgba(255,255,255,0.55)"))
        f = QFont(self.window_ref.font_family)
        f.setPointSizeF(6.5)
        painter.setFont(f)
        painter.drawText(QRectF(rect.x() - 30, rect.y() - 7, 28, 12),
                         Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter, "VOL")
        y = rect.center().y() - 1.5
        painter.fillRect(QRectF(rect.x(), y, rect.width(), 3), qcolor("rgba(255,255,255,0.22)"))
        painter.fillRect(QRectF(rect.x(), y, rect.width() * self._value / 100.0, 3), qcolor("#F2F2F5"))


class SkinVisualizer(SkinWidget):
    """type: "visualizer" — bars or a wave from the audio engine's FFT data."""

    def __init__(self, window, spec):
        super().__init__(window, spec)
        self._values = []

    def set_values(self, values):
        self._values = list(values or [])
        self.update()

    def paint_extra(self, painter, rect):
        style = self.spec.get("style", {})
        accent = self.window_ref.color_for("accent")
        mode = str(style.get("mode", "bars"))
        bars = max(4, min(128, int(style.get("bars", 32))))
        gap = float(style.get("gap", 2))
        values = self._values[:bars] or [0.0] * bars
        if layout := style.get("background"):
            painter.fillRect(rect, qcolor(layout))
        if mode == "wave":
            path = QPainterPath()
            step = rect.width() / max(1, len(values) - 1)
            for i, value in enumerate(values):
                x = rect.x() + i * step
                y = rect.bottom() - 2 - (rect.height() - 4) * float(value)
                if i == 0:
                    path.moveTo(x, y)
                else:
                    path.lineTo(x, y)
            painter.setPen(QPen(accent, float(style.get("line_width", 1.6))))
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.drawPath(path)
            return
        width = (rect.width() - gap * (bars - 1)) / bars
        for i in range(bars):
            value = float(values[i]) if i < len(values) else 0.0
            height = max(1.0, (rect.height() - 1) * value)
            painter.fillRect(
                QRectF(rect.x() + i * (width + gap), rect.bottom() - height,
                       max(1.0, width), height), accent)


class SkinSlot(QWidget):
    """A named hole in the layout where the layout module drops a real widget."""

    def __init__(self, window, spec):
        super().__init__(window)
        self.spec = spec
        self.spec_id = spec.get("id", "")
        self._layout = QVBoxLayout(self)
        self._layout.setContentsMargins(0, 0, 0, 0)
        self._layout.setSpacing(0)

    def set_collapsed(self, collapsed):
        rect = self.spec.get("collapsed_rect")
        if rect:
            self.setGeometry(*[int(v) for v in rect])
        if self.spec.get("hide_when_collapsed"):
            self.setVisible(not collapsed)

    def attach(self, widget):
        widget.setParent(self)
        self._layout.addWidget(widget)
        widget.show()


# ---------------------------------------------------------------- window
FACTORY = {
    "panel": SkinPanel,
    "image": SkinImage,
    "label": SkinLabel,
    "button": SkinButton,
    "progress": SkinProgress,
    "volume": SkinVolume,
    "visualizer": SkinVisualizer,
}


class SkinWindow(QWidget):
    def __init__(self, app, skin):
        super().__init__()
        self.app = app
        self.skin = skin
        self.font_family = self._pick_font(skin.theme().get("font"))
        self.setFixedSize(skin.width, skin.height)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self._widgets = {}
        self._slots = {}
        self._actions = {}
        self.collapsed = False
        self.vars = {}
        self.playing = False
        self._visualizers = []
        self._build()

    @staticmethod
    def _pick_font(name):
        families = set(QFontDatabase.families())
        for candidate in (name, "Microsoft YaHei UI", "Microsoft YaHei", "Segoe UI", "Arial"):
            if candidate and candidate in families:
                return candidate
        return "Arial"

    def _build(self):
        for spec in self.skin.specs():
            kind = str(spec.get("type", "panel"))
            if kind == "slot":
                widget = SkinSlot(self, spec)
                self._slots[widget.spec_id] = widget
            else:
                cls = FACTORY.get(kind, SkinPanel)
                widget = cls(self, spec)
            widget.setGeometry(*[int(v) for v in spec.get("rect", [0, 0, 10, 10])])
            widget.show()
            self._widgets[widget.spec_id] = widget
            if isinstance(widget, SkinVisualizer):
                self._visualizers.append(widget)
        # manifest "controls": which standard window buttons exist
        for wid, key in (("min", "minimize"), ("max", "maximize"), ("close", "close")):
            widget = self._widgets.get(wid)
            if widget is not None and not self.skin.controls.get(key, True):
                widget.hide()

    # -- access
    def widget(self, spec_id):
        return self._widgets.get(spec_id)

    def slot(self, spec_id):
        return self._slots.get(spec_id)

    def bind_actions(self, mapping):
        self._actions.update(mapping or {})

    def trigger(self, spec_id, spec):
        name = spec.get("action")
        handler = self._actions.get(name)
        if handler is not None:
            handler()

    # -- theme / state
    def accent(self):
        theme = self.skin.theme()
        raw = theme.get("accent")
        if raw and str(raw) != "app.accent_color":
            return qcolor(raw)
        return qcolor(getattr(self.app, "accent_color", "#00D4FF") or "#00D4FF")

    def color_for(self, name):
        theme = self.skin.theme()
        if name == "accent":
            return self.accent()
        if name == "sub":
            return qcolor(theme.get("sub", "rgba(255,255,255,0.62)"))
        if name == "line":
            return qcolor(theme.get("line", "rgba(255,255,255,0.12)"))
        return qcolor(theme.get("text", "#F2F2F5"))

    def apply_theme(self):
        for widget in self._widgets.values():
            widget.update()
        self.update()

    def set_collapsed(self, collapsed):
        self.collapsed = collapsed
        for widget in self._widgets.values():
            widget.set_collapsed(collapsed)
        for slot in self._slots.values():
            slot.set_collapsed(collapsed)
        self.update()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        if not getattr(self.skin, "resizable", False):
            return
        sx = self.width() / float(self.skin.width or 1)
        sy = self.height() / float(self.skin.height or 1)
        specs = self.skin.specs()
        for spec in specs:
            wid = spec.get("id")
            widget = self._widgets.get(wid) or self._slots.get(wid)
            if widget is None:
                continue
            rect = spec.get("rect") or [0, 0, 10, 10]
            widget.setGeometry(
                int(round(rect[0] * sx)), int(round(rect[1] * sy)),
                int(round(rect[2] * sx)), int(round(rect[3] * sy)))

    def set_vars(self, variables):
        """The layout module feeds {title}, {time}, ... once per tick."""
        self.vars = dict(variables or {})
        for widget in self._widgets.values():
            if isinstance(widget, SkinLabel) and "{" in widget.text():
                widget.update()

    def set_playing(self, playing):
        playing = bool(playing)
        if playing == self.playing:
            return
        self.playing = playing
        for widget in self._widgets.values():
            if widget.spec.get("dynamic") == "playpause":
                widget.update()

    def tick(self):
        """Pull one spectrum frame into every visualizer widget."""
        if not self._visualizers:
            return
        engine = getattr(self.app, "audio_engine", None)
        if engine is None or not hasattr(engine, "get_spectrum"):
            return
        bars = 4
        for widget in self._visualizers:
            bars = max(bars, int(widget.spec.get("style", {}).get("bars", 32)))
        try:
            values = engine.get_spectrum(bars)
        except Exception:
            values = []
        for widget in self._visualizers:
            widget.set_values(values)

    def refresh(self):
        """Update widgets bound to controller state (active buttons, cover...)."""
        loop = getattr(self.app, "loop_mode", 0)
        shuffle = self.widget("shuffle")
        if shuffle is not None:
            shuffle.set_active(loop == 3)
        repeat = self.widget("repeat")
        if repeat is not None:
            repeat.set_active(loop in (1, 2))

    def paintEvent(self, _event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        bg = self.skin.manifest.get("background")
        if bg:
            color = qcolor(bg)
            if color.alpha() or color.isValid():
                painter.fillRect(self.rect(), color)
        painter.end()


# ---------------------------------------------------------------- loader
def load(source):
    return Skin(source)


def build_window(app, source):
    skin = load(source)
    win = SkinWindow(app, skin)
    return win, skin
