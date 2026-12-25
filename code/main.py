# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 999jjkl
"""dem_player 0.22.43 — PySide6 UI. Playback via audio.AudioEngine."""
import sys
import os
import shutil
import re
import threading
import traceback
import random
from collections import OrderedDict

from PySide6.QtWidgets import (
    QApplication, QMainWindow, QWidget, QVBoxLayout, QHBoxLayout,
    QLabel, QListWidget, QListWidgetItem, QFrame, QSizePolicy,
    QInputDialog, QLineEdit, QStackedWidget, QPushButton, QMessageBox,
    QSystemTrayIcon, QMenu, QStyle, QFileDialog, QDialog, QTextEdit,
    QDialogButtonBox
)
from PySide6.QtCore import Qt, QTimer, QEvent, Signal, Slot, QPoint, QObject
from PySide6.QtNetwork import QLocalServer, QLocalSocket
from PySide6.QtGui import (
    QFont, QKeyEvent, QFontDatabase, QPainter, QColor, QPen, QFontMetrics,
    QPixmap, QIcon, QAction, QGuiApplication, QTextCursor, QTextCharFormat,
    QImageReader
)

_WINDOWS = []
_HUB = None


def _set_hub(hub):
    global _HUB
    _HUB = hub

from core import (
    APP_VERSION, TIME_FORMAT_MM_SS, TIME_FORMAT_MM_SS_CC,
    app_dir, data_path, resource_path, logs_dir,
    init_log, log, close_log,
    write_m3u, read_metadata as core_read_metadata,
    prevent_sleep, apply_cpu_affinity, apply_window_blur, HAS_MUTAGEN,
    probe_file_duration_ms, same_path, register_open_with,
)
# CUE / M3U parsing is in Rust when dem_tools.exe is available; these two
# wrappers fall back to core.py on their own.
from rusttools import parse_cue as parse_cue_file, parse_m3u
import core as core_mod
from storage import (
    SETTINGS_FILE, PLAYLIST_FILE, HISTORY_FILE, CACHE_FILE,
    BACKGROUND_DIR, CUSTOM_BACKGROUND_FILENAME, BG_MAX_BYTES, BG_MAX_DIM,
    DEFAULT_SETTINGS,
    load_settings, save_settings, load_playlist_data, save_playlist_data,
    load_history_data, save_history_data, load_cache, save_cache,
    migrate_old_files_if_needed, migrate_to_relative_paths,
)
from audio import (
    AudioEngine, list_output_devices, HAS_MINIAUDIO, HAS_RUST_AUDIO, FFMPEG_EXT,
    OPENMPT_EXT, MIDI_EXT,
    probe_ffmpeg, probe_openmpt, probe_fluidsynth, probe_soundfont,
    ffmpeg_last_error, OUT_RATES, OUT_BITS, OUT_LAYOUTS, NO_DEVICE, layout_channel_count,
)
from converters import (
    ConversionThread, FfmpegDecodeThread, DurationScanThread,
    FurnaceConverter, AsapConverter, ZxtuneConverter, PmdConverter,
    OpenMptConverter, FluidSynthConverter,
)

# numpy / sounddevice are heavy. Import them the first time audio-level needs them.
_np = None
_sd = None
HAS_NUMPY = None
HAS_SOUNDDEVICE = None


def _ensure_numpy():
    global _np, HAS_NUMPY
    if HAS_NUMPY is not None:
        return _np
    try:
        import numpy as np
        _np = np
        HAS_NUMPY = True
    except ImportError:
        _np = None
        HAS_NUMPY = False
    return _np


def _ensure_sd():
    global _sd, HAS_SOUNDDEVICE
    if HAS_SOUNDDEVICE is not None:
        return _sd
    try:
        import sounddevice as sd
        _sd = sd
        HAS_SOUNDDEVICE = True
    except ImportError:
        _sd = None
        HAS_SOUNDDEVICE = False
    return _sd

QWIDGETSIZE_MAX = 16777215
UI_FONT_PT = 10
IPC_NAME = "dem_player_single"
# rendered module/PMD WAVs live in %TEMP% until they age out
CACHE_MAX_BYTES = 400 * 1024 * 1024

# ---------- custom font ----------
def load_custom_font():
    font_path = resource_path("font.ttf")
    if os.path.isfile(font_path):
        try:
            font_id = QFontDatabase.addApplicationFont(font_path)
            if font_id != -1:
                families = QFontDatabase.applicationFontFamilies(font_id)
                if families:
                    print(f"[Font] Loaded custom font: {families[0]}")
                    return families[0]
        except Exception as e:
            print(f"[Font] Failed to load custom font: {e}")
    return None


# ---------- drag frame ----------
class DragFrame(QWidget):
    def __init__(self, accent_color="#FFFFFF"):
        super().__init__(None)
        self.setWindowFlags(
            Qt.WindowType.FramelessWindowHint |
            Qt.WindowType.WindowStaysOnTopHint |
            Qt.WindowType.Tool
        )
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating, True)
        self.accent_color = accent_color

    def set_accent_color(self, color):
        self.accent_color = color
        self.update()

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, False)
        pen = QPen(QColor(self.accent_color), 2)
        painter.setPen(pen)
        painter.drawRect(1, 1, self.width() - 2, self.height() - 2)
        painter.end()


# ---------- scrolling label ----------
class ScrollingLabel(QLabel):
    def __init__(self, text="", parent=None):
        super().__init__(text, parent)
        self.full_text = "------------------------"
        self.scroll_pos = 0
        self.fixed_visible_chars = 0
        self.timer = QTimer(self)
        self.timer.timeout.connect(self.scroll)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        self.setMinimumWidth(50)

    def setText(self, text):
        self.full_text = text if text else "------------------------"
        self.scroll_pos = 0
        self.update_display()
        if len(self.full_text) > self.visible_chars():
            self.timer.start(300)
        else:
            self.timer.stop()
            super().setText(self.full_text)

    def visible_chars(self):
        if self.fixed_visible_chars > 0:
            return self.fixed_visible_chars
        w = self.width()
        if w <= 0:
            return 25
        return max(5, w // 8)

    def update_display(self):
        if len(self.full_text) <= self.visible_chars():
            super().setText(self.full_text)
            return
        visible_len = self.visible_chars()
        if self.scroll_pos + visible_len > len(self.full_text):
            display = self.full_text[self.scroll_pos:] + "   " + \
                      self.full_text[:visible_len - (len(self.full_text) - self.scroll_pos)]
        else:
            display = self.full_text[self.scroll_pos:self.scroll_pos + visible_len]
        super().setText(display)

    def scroll(self):
        if len(self.full_text) <= self.visible_chars():
            self.timer.stop()
            return
        self.scroll_pos = (self.scroll_pos + 1) % len(self.full_text)
        self.update_display()

    def stop_scroll(self):
        self.timer.stop()
        super().setText(self.full_text)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self.update_display()
        if len(self.full_text) > self.visible_chars():
            if not self.timer.isActive():
                self.timer.start(300)
        else:
            self.timer.stop()
            super().setText(self.full_text)


# ---------- text bar ----------
class TextBar(QLabel):
    def __init__(self, max_val=100, bar_length=20, show_percent=True, parent=None):
        super().__init__(parent)
        self.max_val = max_val
        self.bar_length = bar_length
        self.show_percent = show_percent
        self._value = 0
        self.accent_color = "#FFFFFF"
        self.prefix = ""
        self.setStyleSheet("background: transparent; border: none;")
        self.update_display()

    def set_accent_color(self, color_str):
        self.accent_color = color_str
        self.setStyleSheet(f"color: {color_str}; background: transparent;")
        self.update_display()

    def setValue(self, val):
        self._value = max(0, min(self.max_val, val))
        self.update_display()

    def value(self):
        return self._value

    def setBarLength(self, length):
        self.bar_length = length
        self.update_display()

    def update_display(self):
        ratio = self._value / self.max_val if self.max_val > 0 else 0
        filled = int(ratio * self.bar_length)
        empty = self.bar_length - filled
        bar = "[" + "█" * filled + "░" * empty + "]"
        if self.show_percent:
            percent = int(ratio * 100)
            text = f"{bar} {percent:3d}%"
        else:
            text = bar
        if self.prefix:
            text = f"{self.prefix} {text}"
        self.setText(text)


# ---------- text EQ ----------
class TextEQWidget(QFrame):
    def __init__(self, parent=None, accent_color="#FFFFFF"):
        super().__init__(parent)
        self.accent_color = QColor(accent_color)
        self.setStyleSheet("background-color: transparent; border: none;")
        self.setMinimumHeight(80)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(2)
        self.labels = []
        self.names = ["Bass:", "Mid:", "Treble:", "Volume:"]
        for name in self.names:
            lbl = QLabel()
            lbl.setFont(QFont("Courier New", UI_FONT_PT, QFont.Weight.Bold))
            lbl.setStyleSheet(f"color: {self.accent_color.name()}; background: transparent;")
            layout.addWidget(lbl)
            self.labels.append(lbl)
        self.mode = "all"
        self.set_levels(0, 0, 0, 0)

    def set_accent_color(self, color_str):
        self.accent_color = QColor(color_str)
        for lbl in self.labels:
            lbl.setStyleSheet(f"color: {color_str}; background: transparent;")

    def set_mode(self, mode):
        self.mode = mode
        if mode == "volume":
            for i in range(3):
                self.labels[i].setVisible(False)
        else:
            for lbl in self.labels:
                lbl.setVisible(True)

    def set_levels(self, bass, mid, treble, vol):
        vals = [max(0.0, min(1.0, bass)),
                max(0.0, min(1.0, mid)),
                max(0.0, min(1.0, treble)),
                max(0.0, min(1.0, vol))]
        total_blocks = 20
        for i, lbl in enumerate(self.labels):
            blocks = int(vals[i] * total_blocks)
            bar = "[" + "█" * blocks + "░" * (total_blocks - blocks) + "]"
            percent = int(vals[i] * 100)
            lbl.setText(f"{self.names[i]:7s} {bar} {percent:3d}%")

    def fix_widths(self, font):
        fm = QFontMetrics(font)
        max_width = 0
        for name in self.names:
            max_text = f"{name:7s} [{'█' * 20}] {100:3d}%"
            w = fm.horizontalAdvance(max_text)
            if w > max_width:
                max_width = w
        for lbl in self.labels:
            lbl.setFixedWidth(max_width + 4)


# ---------- about / device dialogs ----------
class AboutDialog(QDialog):
    KONAMI = [
        Qt.Key.Key_Up, Qt.Key.Key_Up,
        Qt.Key.Key_Down, Qt.Key.Key_Down,
        Qt.Key.Key_Left, Qt.Key.Key_Right,
        Qt.Key.Key_Left, Qt.Key.Key_Right,
        Qt.Key.Key_B, Qt.Key.Key_A,
    ]

    def __init__(self, parent, info_text, accent_color="#FFFFFF", font=None):
        super().__init__(parent)
        self.setWindowTitle(f"About dem_player {APP_VERSION}")
        self.setMinimumSize(560, 420)
        self.accent_color = accent_color
        self.ball_label = None
        self.ball_timer = None
        self.ball_x = 0
        self.ball_y = 0
        self.ball_vx = 3
        self.ball_vy = 3
        self.konami_progress = 0
        self.ball_active = False

        layout = QVBoxLayout(self)
        layout.setContentsMargins(8, 8, 8, 8)
        layout.setSpacing(6)

        self.text = QTextEdit()
        self.text.setReadOnly(True)
        self.text.setPlainText(info_text)
        if font is not None:
            self.text.setFont(font)
        self.text.setStyleSheet(
            f"QTextEdit {{ background-color: #000000; color: {accent_color}; "
            f"border: 1px solid {accent_color}; }}"
        )
        self.text.installEventFilter(self)
        layout.addWidget(self.text, 1)

        btns = QDialogButtonBox()
        self.copy_btn = btns.addButton("Copy Info", QDialogButtonBox.ButtonRole.ActionRole)
        self.close_btn = btns.addButton("Close", QDialogButtonBox.ButtonRole.AcceptRole)
        self.copy_btn.clicked.connect(self.copy_info)
        self.close_btn.clicked.connect(self.accept)
        layout.addWidget(btns)

    def copy_info(self):
        QGuiApplication.clipboard().setText(self.text.toPlainText())

    def eventFilter(self, obj, event):
        if obj is self.text and event.type() == QEvent.Type.KeyPress:
            key = event.key()
            if key in (Qt.Key.Key_Up, Qt.Key.Key_Down, Qt.Key.Key_Left, Qt.Key.Key_Right,
                       Qt.Key.Key_B, Qt.Key.Key_A):
                expected = self.KONAMI[self.konami_progress]
                if key == expected:
                    self.konami_progress += 1
                    if self.konami_progress >= len(self.KONAMI):
                        self.konami_progress = 0
                        self.start_ball()
                        return True
                    if self.konami_progress > 1:
                        return True
                else:
                    if key == self.KONAMI[0]:
                        self.konami_progress = 1
                        return True
                    else:
                        self.konami_progress = 0
        return super().eventFilter(obj, event)

    def start_ball(self):
        if self.ball_active:
            return
        self.ball_active = True
        vp = self.text.viewport()
        self.ball_label = QLabel("█", vp)
        self.ball_label.setFont(self.text.font())
        self.ball_label.setStyleSheet(
            f"color: {self.accent_color}; background: transparent; border: none;"
        )
        self.ball_label.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        self.ball_label.adjustSize()
        self.ball_x = 10
        self.ball_y = 10
        self.ball_vx = 3
        self.ball_vy = 3
        self.ball_label.move(self.ball_x, self.ball_y)
        self.ball_label.show()
        self.ball_timer = QTimer(self)
        self.ball_timer.setInterval(66)
        self.ball_timer.timeout.connect(self._tick_ball)
        self.ball_timer.start()

    def _tick_ball(self):
        if not self.ball_active or self.ball_label is None:
            return
        vp = self.text.viewport()
        w = vp.width()
        h = vp.height()
        bw = self.ball_label.width()
        bh = self.ball_label.height()
        if w <= bw or h <= bh:
            return
        self.ball_x += self.ball_vx
        self.ball_y += self.ball_vy
        if self.ball_x <= 0:
            self.ball_x = 0
            self.ball_vx = abs(self.ball_vx)
        elif self.ball_x >= w - bw:
            self.ball_x = w - bw
            self.ball_vx = -abs(self.ball_vx)
        if self.ball_y <= 0:
            self.ball_y = 0
            self.ball_vy = abs(self.ball_vy)
        elif self.ball_y >= h - bh:
            self.ball_y = h - bh
            self.ball_vy = -abs(self.ball_vy)
        self.ball_label.move(self.ball_x, self.ball_y)
        self._update_invert()

    def _update_invert(self):
        try:
            cx = self.ball_x + self.ball_label.width() // 2
            cy = self.ball_y + self.ball_label.height() // 2
            cursor = self.text.cursorForPosition(QPoint(cx, cy))
            if cursor is None:
                return
            sel = QTextEdit.ExtraSelection()
            sel.cursor = cursor
            sel.cursor.movePosition(QTextCursor.MoveOperation.Right, QTextCursor.MoveMode.KeepAnchor, 1)
            fmt = QTextCharFormat()
            bg = QColor(self.accent_color)
            fmt.setForeground(QColor("#000000"))
            fmt.setBackground(bg)
            sel.format = fmt
            self.text.setExtraSelections([sel])
        except Exception:
            pass

    def stop_ball(self):
        if self.ball_timer is not None:
            try:
                self.ball_timer.stop()
            except Exception:
                pass
            self.ball_timer = None
        if self.ball_label is not None:
            try:
                self.ball_label.hide()
                self.ball_label.deleteLater()
            except Exception:
                pass
            self.ball_label = None
        self.ball_active = False
        try:
            self.text.setExtraSelections([])
        except Exception:
            pass

    def keyPressEvent(self, event):
        if event.key() == Qt.Key.Key_Escape:
            self.stop_ball()
            self.accept()
            return
        super().keyPressEvent(event)

    def closeEvent(self, event):
        self.stop_ball()
        super().closeEvent(event)


class DevicePickerDialog(QDialog):
    def __init__(self, parent, title, items, accent_color="#FFFFFF", font=None, current_id=None):
        super().__init__(parent)
        self.setWindowTitle(title)
        self.setMinimumSize(480, 360)
        self.selected_id = None

        layout = QVBoxLayout(self)
        layout.setContentsMargins(8, 8, 8, 8)
        layout.setSpacing(6)

        self.list = QListWidget()
        if font is not None:
            self.list.setFont(font)
        self.list.setStyleSheet(
            f"QListWidget {{ background-color: #000000; color: {accent_color}; "
            f"border: 1px solid {accent_color}; }}"
        )

        default_item = QListWidgetItem("System Default")
        default_item.setData(Qt.ItemDataRole.UserRole, "")
        self.list.addItem(default_item)

        selected_row = 0
        for i, (did, name) in enumerate(items, start=1):
            it = QListWidgetItem(f"{name}")
            it.setData(Qt.ItemDataRole.UserRole, did)
            self.list.addItem(it)
            if current_id is not None and str(did) == str(current_id):
                selected_row = i
        self.list.setCurrentRow(selected_row)
        layout.addWidget(self.list, 1)

        btns = QDialogButtonBox()
        ok_btn = btns.addButton("Apply", QDialogButtonBox.ButtonRole.AcceptRole)
        cancel_btn = btns.addButton("Cancel", QDialogButtonBox.ButtonRole.RejectRole)
        ok_btn.clicked.connect(self._on_ok)
        cancel_btn.clicked.connect(self.reject)
        layout.addWidget(btns)

    def _on_ok(self):
        it = self.list.currentItem()
        if it is None:
            self.reject()
            return
        self.selected_id = it.data(Qt.ItemDataRole.UserRole)
        self.accept()


class ColourDialog(QDialog):
    """Separate window for a new colour. Mouse works only here."""

    def __init__(self, parent=None, font=None):
        super().__init__(parent)
        self.setWindowTitle("Add Colour")
        self.setModal(True)
        self.setMinimumWidth(460)
        self.mode = "hex"
        self.result_bg = None
        self.result_accent = None

        layout = QVBoxLayout(self)
        layout.setContentsMargins(12, 10, 12, 10)
        layout.setSpacing(8)

        title = QLabel("Add Colour")
        title.setAlignment(Qt.AlignmentFlag.AlignCenter)
        layout.addWidget(title)

        mode_row = QHBoxLayout()
        self.btn_hex = QPushButton("HEX")
        self.btn_rgb = QPushButton("RGB")
        self.btn_swap = QPushButton("Swap")
        self.btn_hex.clicked.connect(lambda: self._set_mode("hex"))
        self.btn_rgb.clicked.connect(lambda: self._set_mode("rgb"))
        self.btn_swap.clicked.connect(self._swap)
        mode_row.addWidget(self.btn_hex)
        mode_row.addWidget(self.btn_rgb)
        mode_row.addWidget(self.btn_swap)
        layout.addLayout(mode_row)

        self.bg_edit = QLineEdit("#000000")
        self.ac_edit = QLineEdit("#FFFFFF")
        self.bg_swatch = QLabel()
        self.ac_swatch = QLabel()
        self.bg_swatch.setMinimumSize(72, 28)
        self.ac_swatch.setMinimumSize(72, 28)
        layout.addLayout(self._colour_row("Background", self.bg_edit, self.bg_swatch))
        layout.addLayout(self._colour_row("Accent", self.ac_edit, self.ac_swatch))

        self.preview = QLabel("e.g.  Themes                         [Custom]")
        self.preview.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.preview.setMinimumHeight(64)
        layout.addWidget(self.preview)

        preset_row = QHBoxLayout()
        for label, bg, accent in (
            ("Black", "#000000", "#FFFFFF"),
            ("White", "#FFFFFF", "#000000"),
            ("Green", "#000000", "#00FF00"),
            ("Cyan", "#000000", "#00FFFF"),
            ("Red", "#000000", "#FF0000"),
            ("Yellow", "#000000", "#FFFF00"),
        ):
            btn = QPushButton(label)
            btn.setStyleSheet(
                f"background-color: {bg}; color: {accent}; border: 1px solid {accent};")
            btn.clicked.connect(lambda _=False, b=bg, a=accent: self._apply_preset(b, a))
            preset_row.addWidget(btn)
            if font is not None:
                btn.setFont(font)
        layout.addLayout(preset_row)

        self.hint = QLabel("HEX #RRGGBB    or    RGB R,G,B")
        self.hint.setAlignment(Qt.AlignmentFlag.AlignCenter)
        layout.addWidget(self.hint)

        buttons = QHBoxLayout()
        save_btn = QPushButton("Save")
        cancel_btn = QPushButton("Cancel")
        save_btn.clicked.connect(self._save)
        cancel_btn.clicked.connect(self.reject)
        buttons.addWidget(save_btn)
        buttons.addWidget(cancel_btn)
        layout.addLayout(buttons)

        if font is not None:
            for w in (title, self.btn_hex, self.btn_rgb, self.btn_swap,
                      self.bg_edit, self.ac_edit, self.preview, self.hint,
                      save_btn, cancel_btn):
                w.setFont(font)
        self.bg_edit.textChanged.connect(self._refresh)
        self.ac_edit.textChanged.connect(self._refresh)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, False)
        for child in self.findChildren(QWidget):
            child.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, False)
        self._set_mode("hex")

    def _apply_preset(self, bg, accent):
        self.mode = "hex"
        self.bg_edit.setText(bg)
        self.ac_edit.setText(accent)
        self._set_mode("hex")

    def _colour_row(self, label, edit, swatch):
        row = QHBoxLayout()
        name = QLabel(label)
        name.setMinimumWidth(90)
        row.addWidget(name)
        row.addWidget(edit, 1)
        row.addWidget(swatch)
        return row

    def _set_mode(self, mode):
        mode = "rgb" if mode == "rgb" else "hex"
        if mode != self.mode:
            old = self.mode
            self.mode = old
            bg = self._parse(self.bg_edit.text()) or "#000000"
            accent = self._parse(self.ac_edit.text()) or "#FFFFFF"
            self.mode = mode
            if mode == "rgb":
                self.bg_edit.setText(self._hex_to_csv(bg))
                self.ac_edit.setText(self._hex_to_csv(accent))
            else:
                self.bg_edit.setText(bg)
                self.ac_edit.setText(accent)
        self.mode = mode
        self.btn_hex.setEnabled(mode != "hex")
        self.btn_rgb.setEnabled(mode != "rgb")
        if mode == "hex":
            self.bg_edit.setPlaceholderText("#RRGGBB")
            self.ac_edit.setPlaceholderText("#RRGGBB")
            self.hint.setText("HEX  #RRGGBB")
        else:
            self.bg_edit.setPlaceholderText("R,G,B")
            self.ac_edit.setPlaceholderText("R,G,B")
            self.hint.setText("RGB  R,G,B    0-255")
        self._refresh()

    def _swap(self):
        bg = self.bg_edit.text()
        self.bg_edit.setText(self.ac_edit.text())
        self.ac_edit.setText(bg)

    @staticmethod
    def _hex_to_csv(hex_color):
        h = str(hex_color or "#000000").lstrip("#")
        try:
            r, g, b = int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16)
        except (ValueError, IndexError):
            r = g = b = 0
        return f"{r},{g},{b}"

    def _parse(self, text):
        text = (text or "").strip()
        if self.mode == "rgb":
            parts = [p.strip() for p in text.replace(" ", "").split(",") if p.strip() != ""]
            if len(parts) != 3:
                return None
            try:
                nums = [int(p) for p in parts]
            except ValueError:
                return None
            if any(n < 0 or n > 255 for n in nums):
                return None
            return "#{:02X}{:02X}{:02X}".format(*nums)
        if not text.startswith("#"):
            text = "#" + text
        hexdigits = set("0123456789abcdefABCDEF")
        if len(text) == 7 and all(ch in hexdigits for ch in text[1:]):
            return text.upper()
        return None

    def _refresh(self):
        bg = self._parse(self.bg_edit.text())
        accent = self._parse(self.ac_edit.text())
        bg_show = bg or "#333333"
        ac_show = accent or "#888888"
        self.bg_swatch.setStyleSheet(
            f"background-color: {bg_show}; border: 1px solid #FFFFFF; min-width: 72px;")
        self.ac_swatch.setStyleSheet(
            f"background-color: {ac_show}; border: 1px solid #FFFFFF; min-width: 72px;")
        self.preview.setText("e.g.  Themes                         [Custom]" if bg and accent else "Bad colour")
        self.preview.setStyleSheet(
            f"background-color: {bg_show}; color: {ac_show}; border: 1px solid #FFFFFF;")

    def _save(self):
        bg = self._parse(self.bg_edit.text())
        accent = self._parse(self.ac_edit.text())
        if not bg or not accent:
            self.hint.setText("Need a valid HEX or RGB colour")
            return
        self.result_bg = bg
        self.result_accent = accent
        self.accept()


# ---------- main window ----------
class _EndBridge(QObject):
    """miniaudio calls on_end on its own thread, where no Qt event loop runs.

    A bare QTimer.singleShot() from there never fires (Qt: "Timers can only be
    used with threads started with QThread"), so bounce the callback through a
    queued signal instead. update_ui() no longer has to poll for the end.
    """

    ended = Signal()
class MusicRoom(QMainWindow):
    THEMES = [
        ("Black & White",      "#000000", "#FFFFFF"),
        ("Black & Green",      "#000000", "#00FF00"),
        ("Black & Red",        "#000000", "#FF0000"),
        ("Black & Orange",     "#000000", "#FFA500"),
        ("Black & Blue",       "#000000", "#0084ff"),
        ("Black & Purple",     "#000000", "#d000ff"),
        ("Black & Cyan",       "#000000", "#00FFFF"),
        ("Black & Yellow",     "#000000", "#FFFF00"),
        ("Black & Magenta",    "#000000", "#FF00FF"),
        ("Mystic Purple & Neon Pink",       "#6a0dad", "#ff0080"),
        ("Neon Pink & Mystic Purple",       "#ff0080", "#6a0dad"),
        ("Steel Shadow & Neon cyan",     "#2c2c34", "#00d4ff"),
        ("Neon cyan & Steel Shadow",     "#00d4ff", "#2c2c34"),
        ("Lime Flash & Carbon Black",     "#bfff00", "#222222"),
        ("Royal Violet & Golden Wealth",     "#7b2cbf", "#f9d308"),
        ("Golden Wealth & Royal Violet",     "#f9d308", "#7b2cbf"),
    ]

    LEVEL_SUPPORTED_EXT = ('.mp3', '.flac', '.wav', '.ogg', '.m4a', '.aac', '.wma', '.opus', '.alac')
    AUDIO_EXTS = (
        '.mp3', '.wav', '.ogg', '.m4a', '.flac',
        '.dnm', '.ftm', '.it', '.mid', '.midi', '.mod',
        '.mptm', '.mpt', '.mt2', '.rmi', '.s3m', '.sap', '.sid',
        '.tm8', '.xm', '.vgm', '.vgz', '.mml', '.mub', '.muc', '.gwi', '.m', '.m2', '.mz', '.mdx',
        '.opus', '.alac', '.aac', '.wma', '.ac3',
    )

    def __init__(self):
        super().__init__()

        log(f"MusicRoom __init__ started (v{APP_VERSION})", 20)

        self.setWindowTitle(f"dem_player {APP_VERSION}")
        self.setWindowFlags(Qt.WindowType.FramelessWindowHint)
        self.has_custom_border = True
        self.drag_position = QPoint()
        self.setFixedSize(900, 600)

        self.drag_frame = None
        self._drag_press_pos = QPoint()
        self._drag_offset = QPoint()
        self._drag_started = False

        icon_path = resource_path("FPT.ico")
        if os.path.exists(icon_path):
            self.setWindowIcon(QIcon(icon_path))

        custom_font_family = load_custom_font()
        if custom_font_family:
            self.dos_font = QFont(custom_font_family, UI_FONT_PT)
            self.dos_font.setBold(True)
        else:
            self.dos_font = QFont("Courier New", UI_FONT_PT)
            self.dos_font.setBold(True)

        settings = migrate_old_files_if_needed()
        playlist_data = load_playlist_data()
        # One-time: absolute file paths -> paths relative to their source
        # folder (read, rewrite, verify, drop the old copy).
        for _name in migrate_to_relative_paths(playlist_data["source_paths"]):
            log(f"[Paths] {_name} now stores relative paths", 20)
        history_data = load_history_data(playlist_data["source_paths"])

        self.source_paths = playlist_data["source_paths"]
        self.favorites = playlist_data["favorites"]
        self.skip_paths = [p for p in (playlist_data.get("skip_paths") or []) if isinstance(p, str)]
        self.history_paths = history_data["history"]
        self.play_counts = history_data["play_counts"]

        self.current_theme_index = settings.get("theme_index", 0)
        self.skin_name = str(settings.get("skin_name") or "Groove")
        self.ui_style = settings.get("ui_style", "classic")
        if self.ui_style not in ("classic", "groove"):
            self.ui_style = "classic"
        self._ui_fallback = False
        if self.ui_style == "groove":
            try:
                from UI import GrooveUI
                if not GrooveUI.available(self):
                    log("[UI] Groove skin missing, using classic", 30)
                    self.ui_style = "classic"
                    self._ui_fallback = True
            except Exception as exc:
                log(f"[UI] Groove unavailable ({exc}), using classic", 30)
                self.ui_style = "classic"
                self._ui_fallback = True
        self.show_play_counts = settings.get("show_play_counts", True)
        log_enabled = settings.get("log_enabled", True)
        self.show_duration = settings.get("show_duration", True)
        self.audio_level_mode = settings.get("audio_level_mode", "all")
        self.show_cover_art = settings.get("show_cover_art", True)
        self.show_audio_level = settings.get("show_audio_level", False)
        self.audio_level_source = settings.get("audio_level_source", "file")
        self.loop_mode = settings.get("loop_mode", 0)
        if self.loop_mode not in (0, 1, 2, 3):
            self.loop_mode = 0
        self.initial_volume = settings.get("volume", 50)
        self.window_mode = settings.get("window_mode", 0)
        self.background_mode = settings.get("background_mode", "transparent")
        try:
            self.aero_opacity = max(0, min(100, int(settings.get("aero_opacity", 40))))
        except (TypeError, ValueError):
            self.aero_opacity = 40
        self.custom_background_path = settings.get("custom_background_path", "") or ""
        self.is_always_on_top = settings.get("always_on_top", False)
        self.allow_screensaver = bool(settings.get("allow_screensaver", False))
        self.time_format = settings.get("time_format", TIME_FORMAT_MM_SS_CC)
        if self.time_format not in (TIME_FORMAT_MM_SS, TIME_FORMAT_MM_SS_CC):
            self.time_format = TIME_FORMAT_MM_SS_CC

        self.output_device = str(settings.get("output_device") or "")
        if self.output_device == NO_DEVICE:
            pass
        try:
            self.out_rate = int(settings.get("out_rate", 44100))
        except (TypeError, ValueError):
            self.out_rate = 44100
        if self.out_rate not in OUT_RATES:
            self.out_rate = 44100
        try:
            self.out_bits = int(settings.get("out_bits", 16))
        except (TypeError, ValueError):
            self.out_bits = 16
        if self.out_bits not in OUT_BITS:
            self.out_bits = 16
        self.out_layout = str(settings.get("out_layout") or "")
        if self.out_layout not in dict(OUT_LAYOUTS):
            self.out_layout = "2.0"
        self.out_channels = layout_channel_count(self.out_layout)
        self.output_device_2 = settings.get("output_device_2", NO_DEVICE)
        self.output_device_2 = NO_DEVICE if self.output_device_2 is None else str(self.output_device_2)
        self.output_device_3 = settings.get("output_device_3", NO_DEVICE)
        self.output_device_3 = NO_DEVICE if self.output_device_3 is None else str(self.output_device_3)
        self.show_track_meta = bool(settings.get("show_track_meta", True))
        legacy_skips = [p for p in (settings.get("skip_paths") or []) if isinstance(p, str)]
        if legacy_skips and not self.skip_paths:
            self.skip_paths = legacy_skips
            self._save_playlist()
        self._rebuild_skip_keys()
        self.custom_themes = list(settings.get("custom_themes") or [])
        self.show_advanced_audio = False
        self.engine_mode = "auto"

        core_mod.LOG_ENABLED = bool(log_enabled)
        core_mod.LOG_LEVEL = settings.get("log_level", 20)
        if core_mod.LOG_ENABLED and core_mod.LOG_FILE is None:
            init_log()

        log(f"Settings: theme={self.current_theme_index}, loop={self.loop_mode}, "
            f"vol={self.initial_volume}, time_format={self.time_format}, "
            f"output_device='{self.output_device}'", 20)
        log(f"Sources: {len(self.source_paths)} paths, Favorites: {len(self.favorites)} lists", 20)
        log(f"History: {len(self.history_paths)} entries, {len(self.play_counts)} play counts", 20)

        themes = self.all_themes()
        if self.current_theme_index < 0 or self.current_theme_index >= len(themes):
            self.current_theme_index = 0
        self.bg_color = themes[self.current_theme_index][1]
        self.accent_color = themes[self.current_theme_index][2]

        if self.is_always_on_top:
            self.setWindowFlag(Qt.WindowType.WindowStaysOnTopHint, True)

        self.furnace_available = FurnaceConverter.available()
        self.asap_available = AsapConverter.available()
        self.zxtune_available = ZxtuneConverter.available()
        self.pmd_available = PmdConverter.available()
        self.openmpt_available = OpenMptConverter.available()
        self.midi_available = FluidSynthConverter.available()
        # The probes below only look at files and PATH. None of them CDLL-loads or
        # imports fluidsynth, so this stays cheap at startup and matches what
        # playback will actually find (a tool on PATH used to show as missing).
        self.ffmpeg_available = bool(probe_ffmpeg())
        self.libopenmpt_available = self.openmpt_available
        self.fluidsynth_available = bool(probe_fluidsynth())
        self.soundfont_available = bool(probe_soundfont())

        self._end_bridge = _EndBridge(self)
        self._end_bridge.ended.connect(
            self.on_media_end, Qt.ConnectionType.QueuedConnection)
        self.audio_engine = AudioEngine(
            device_name=self.output_device, on_end=self._end_bridge.ended.emit)
        self.audio_engine.set_output_format(self.out_rate, self.out_bits, self.out_channels)
        self._apply_output_routes(restart=False)
        self.audio_engine.set_volume(self.initial_volume)
        log(f"[Audio] engine ready miniaudio={HAS_MINIAUDIO} device='{self.output_device}'", 20)


        self.bg_pixmap = None
        self._bg_scaled = None
        self._bg_scaled_for = None

        self.folder_cache = load_cache(self.source_paths)
        self._cache_dirty = False
        self._save_cache_timer = QTimer(self)
        self._save_cache_timer.setSingleShot(True)
        self._save_cache_timer.timeout.connect(self._write_cache)

        self.current_dir = None
        self.current_playlist = []
        self.current_track_index = -1
        self._random_recent = []
        self.current_file_path = None
        self.current_track_info = None
        self.current_engine = 'miniaudio'
        self.temp_wav = None
        self.conv_thread = None
        self._decode_thread = None
        self._scan_thread = None
        self._orphan_threads = []
        self._expect_stream = None
        self.spectrum_source_path = None

        self.convert_cache = OrderedDict()
        self.cache_max_size = 10
        self._dur_verified_path = None
        self._dur_verified_ms = 0
        self._scan_queue = []
        self._scan_total = 0
        self._scan_done = 0

        self.loop_mode_names = ["OFF", "SINGLE", "LIST", "RANDOM"]

        self.show_settings = False
        self._bios_page = 0
        self._bios_kind = ""
        self._settings_resume_track = None
        self.theme_mode = "hex"
        self.left_visible = True

        self.sd_stream = None
        self._system_audio_data = None
        # PortAudio writes _system_audio_data from its callback thread; the UI
        # thread reads it 20 times a second. Swap the buffer under a lock instead
        # of letting it see a half-written array.
        self._system_audio_lock = threading.Lock()

        self._smooth_bass = 0.0
        self._smooth_mid = 0.0
        self._smooth_treble = 0.0
        self._smooth_volume = 0.0

        self._cue_end_timer = QTimer(self)
        self._cue_end_timer.setInterval(200)
        self._cue_end_timer.timeout.connect(self._check_cue_end)
        self._cue_end_ms = None

        # --- end-of-track tracking (fix for PySide6) ---
        self._media_end_handled = False
        self.ui_hides_cursor = True
        self.ui_drag_mode = "always"
        self._drag_press_ok = False

        try:
            self.build_ui()
        except Exception as e:
            log(f"build_ui CRASHED: {e}\n{traceback.format_exc()}", 40)

        self._after_build()

        # Tray
        self.tray_icon = QSystemTrayIcon(self)
        if os.path.exists(icon_path):
            self.tray_icon.setIcon(QIcon(icon_path))
        else:
            self.tray_icon.setIcon(self.style().standardIcon(QStyle.StandardPixmap.SP_MediaPlay))
        self.tray_icon.setToolTip(f"dem_player {APP_VERSION}")
        self.tray_menu = QMenu()
        self.tray_pause_action = QAction("stop")
        self.tray_pause_action.triggered.connect(self.toggle_pause)
        self.tray_prev_action = QAction("Previous song")
        self.tray_prev_action.triggered.connect(self._tray_prev)
        self.tray_next_action = QAction("Next song")
        self.tray_next_action.triggered.connect(self.play_next_in_list)
        self.tray_quit_action = QAction("quit")
        self.tray_quit_action.triggered.connect(self.close)
        self.tray_menu.addAction(self.tray_pause_action)
        self.tray_menu.addAction(self.tray_prev_action)
        self.tray_menu.addAction(self.tray_next_action)
        self.tray_menu.addAction(self.tray_quit_action)
        self.tray_icon.setContextMenu(self.tray_menu)
        self.tray_icon.activated.connect(lambda reason: None)
        self.tray_icon.show()

        if getattr(self, "_ui_fallback", False):
            try:
                self._save_settings()
            except Exception:
                pass

        try:
            self.show_source_list()
        except Exception as e:
            log(f"show_source_list failed: {e}", 40)

        try:
            self.set_normal_mode()
        except Exception as e:
            log(f"set_normal_mode failed: {e}", 40)

        self.timer = QTimer(self)
        self.timer.timeout.connect(self.update_ui)
        self.timer.start(250)

        self.spectrum_timer = QTimer(self)
        self.spectrum_timer.timeout.connect(self.update_spectrum_bars)
        self.spectrum_timer.start(50)

        if self.audio_level_source == "system":
            self.start_system_audio_capture()

        log("=== Player Init Completed Successfully ===", 20)

    # ================== AUDIO DEVICE HELPERS ==================

    def _device_label(self, device_id):
        if device_id == NO_DEVICE:
            return "no Device"
        if not device_id:
            return "System Default"
        for did, desc in list_output_devices():
            if str(did) == str(device_id) or desc == device_id:
                return desc or str(did)
        return str(device_id)

    def _main_output_device_label(self):
        return self._device_label(self.output_device)

    def _keep_device(self, device_id):
        if device_id == NO_DEVICE:
            return NO_DEVICE
        return device_id or ""

    def _active_outputs(self):
        return [d for d in (self.output_device, self.output_device_2, self.output_device_3) if d != NO_DEVICE]

    def _output_choice_rows(self):
        rows = [("no Device", NO_DEVICE), ("System Default", "")]
        for did, name in list_output_devices():
            rows.append((str(name), did))
        return rows

    def _apply_output_routes(self, restart=False):
        track = getattr(self, "current_track_info", None)
        playing = False
        if restart and track:
            try:
                playing = bool(self.audio_engine.is_playing())
            except Exception:
                playing = False

        def _push():
            active = self._active_outputs()
            if active:
                self.audio_engine.set_device_name(active[0])
                self.audio_engine.set_extra_devices(active[1:])
            else:
                self.audio_engine.set_device_name(NO_DEVICE)
                self.audio_engine.set_extra_devices([])

        if not playing:
            _push()
            return
        self.track_status.setText("Switching audio device...")
        QTimer.singleShot(500, lambda t=track: ( _push(), self.play_file(t) ))

    def _switch_output_device(self, device_id):
        self.output_device = self._keep_device(device_id)
        log(f"[Audio] Switch request: '{self.output_device}'", 20)
        self._apply_output_routes(restart=True)
        self._save_settings()
        self.update_settings_list()
        try:
            busy = self.audio_engine.is_playing()
        except Exception:
            busy = False
        if not busy:
            self.track_status.setText("Audio device changed")

    def _set_output_format(self, rate, bits, layout):
        self.out_rate = int(rate)
        self.out_bits = int(bits)
        layout = str(layout)
        if layout not in dict(OUT_LAYOUTS):
            layout = "2.0"
        self.out_layout = layout
        self.out_channels = layout_channel_count(layout)
        self.audio_engine.set_output_format(self.out_rate, self.out_bits, self.out_channels)
        self._save_settings()
        self.update_settings_list()
        self.track_status.setText(f"Output {self.out_rate} Hz / {self.out_bits} bit / {self.out_layout}")
        track = self.current_track_info
        try:
            playing = self.audio_engine.is_playing()
        except Exception:
            playing = False
        if playing and track:
            QTimer.singleShot(500, lambda t=track: self.play_file(t))

    def pick_main_device(self):
        devices = list_output_devices()
        dlg = DevicePickerDialog(
            self, "Output Device", devices,
            self.accent_color, self.dos_font, current_id=self.output_device)
        if dlg.exec() == QDialog.DialogCode.Accepted:
            new_id = dlg.selected_id or ""
            self._switch_output_device(new_id)

    def _current_settings_dict(self):
        return {
            "theme_index": self.current_theme_index,
            "show_play_counts": self.show_play_counts,
            "log_enabled": core_mod.LOG_ENABLED,
            "log_level": core_mod.LOG_LEVEL,
            "show_duration": self.show_duration,
            "audio_level_mode": self.audio_level_mode,
            "show_cover_art": self.show_cover_art,
            "show_audio_level": self.show_audio_level,
            "audio_level_source": self.audio_level_source,
            "loop_mode": self.loop_mode,
            "volume": self.volume_text.value() if hasattr(self, "volume_text") else self.initial_volume,
            "window_mode": self.window_mode,
            "background_mode": self.background_mode,
            "aero_opacity": getattr(self, "aero_opacity", 40),
            # store filename only so moving the player folder does not break the bg
            "custom_background_path": (
                CUSTOM_BACKGROUND_FILENAME if self._resolved_custom_bg() else ""
            ),
            "always_on_top": self.is_always_on_top,
            "allow_screensaver": bool(getattr(self, "allow_screensaver", False)),
            "time_format": self.time_format,
            "ui_style": self.ui_style,
            "skin_name": self.skin_name,
            "output_device": self._keep_device(getattr(self, "output_device", "")),
            "out_rate": int(getattr(self, "out_rate", 44100)),
            "out_bits": int(getattr(self, "out_bits", 16)),
            "out_channels": int(getattr(self, "out_channels", 2)),
            "out_layout": getattr(self, "out_layout", "2.0"),
            "output_device_2": self._keep_device(getattr(self, "output_device_2", NO_DEVICE)),
            "output_device_3": self._keep_device(getattr(self, "output_device_3", NO_DEVICE)),
            "output_routes_v2": True,
            "show_track_meta": bool(getattr(self, "show_track_meta", True)),
            "engine_mode": "auto",
            "custom_themes": list(getattr(self, "custom_themes", []) or []),
        }
    def _save_settings(self):
        save_settings(self._current_settings_dict())

    def _save_playlist(self):
        save_playlist_data(self.source_paths, self.favorites, self.skip_paths)

    def _save_history(self):
        save_history_data(self.history_paths, self.play_counts, self.source_paths)

    def _save_all_data(self):
        self._save_settings()
        self._save_playlist()
        self._save_history()

    # ================== CACHE ==================
    def _mark_cache_dirty(self):
        self._cache_dirty = True
        if not self._save_cache_timer.isActive():
            self._save_cache_timer.start(5000)

    def _write_cache(self):
        if self._cache_dirty:
            save_cache(self.folder_cache, self.source_paths)
            self._cache_dirty = False

    def _tray_prev(self):
        if self.current_playlist and self.current_track_index > 0:
            self.current_track_index -= 1
            self.play_file(self.current_playlist[self.current_track_index])

    def minimize_to_tray(self):
        self.showMinimized()


    def update_volume_to_actual(self):
        vol = self.volume_text.value()
        self.audio_engine.set_volume(vol)

    def _window_drag_blocked(self):
        return self.window_mode == 1 or self.isFullScreen() or self.isMaximized()

    def mousePressEvent(self, event):
        try:
            self._bring_to_front()
        except Exception:
            pass
        if self._window_drag_blocked():
            self._drag_started = False
            self._drag_press_ok = False
            super().mousePressEvent(event)
            return
        # drag modes: "always" (any empty area), "top" (top 40 px),
        # "settings" (only while the settings page is open), "never"
        mode = self.ui_drag_mode
        allowed = (mode in ("always", "top")
                   or (mode == "settings" and self.show_settings))
        in_handle = (mode in ("always", "settings")
                     or event.position().y() < 40)
        if (allowed and in_handle
                and event.button() == Qt.MouseButton.LeftButton):
            self._drag_press_pos = event.globalPosition().toPoint()
            self._drag_offset = event.globalPosition().toPoint() - self.frameGeometry().topLeft()
            self._drag_started = False
            self._drag_press_ok = True
            event.accept()
        else:
            self._drag_press_ok = False
            super().mousePressEvent(event)

    def mouseMoveEvent(self, event):
        if self._window_drag_blocked():
            if self.drag_frame is not None:
                self.drag_frame.hide()
            self._drag_started = False
            if event.position().y() < 40 or not self.ui_hides_cursor:
                self.setCursor(Qt.CursorShape.ArrowCursor)
            else:
                self.setCursor(Qt.CursorShape.BlankCursor)
            super().mouseMoveEvent(event)
            return
        if self._drag_started and (event.buttons() & Qt.MouseButton.LeftButton):
            new_tl = event.globalPosition().toPoint() - self._drag_offset
            if self.drag_frame is not None:
                self.drag_frame.move(new_tl)
            event.accept()
            return

        if (event.buttons() & Qt.MouseButton.LeftButton) and self._drag_press_ok:
            delta = event.globalPosition().toPoint() - self._drag_press_pos
            if abs(delta.x()) > 3 or abs(delta.y()) > 3:
                self._drag_started = True
                if self.drag_frame is None:
                    self.drag_frame = DragFrame(self.accent_color)
                self.drag_frame.set_accent_color(self.accent_color)
                self.drag_frame.setGeometry(self.frameGeometry())
                self.drag_frame.show()
                new_tl = event.globalPosition().toPoint() - self._drag_offset
                self.drag_frame.move(new_tl)
                event.accept()
                return

        if event.position().y() < 40 or not self.ui_hides_cursor:
            self.setCursor(Qt.CursorShape.ArrowCursor)
        else:
            self.setCursor(Qt.CursorShape.BlankCursor)

    def mouseReleaseEvent(self, event):
        if self._window_drag_blocked():
            if self.drag_frame is not None:
                self.drag_frame.hide()
            self._drag_started = False
            super().mouseReleaseEvent(event)
            return
        if self._drag_started and self.drag_frame is not None:
            target = self.drag_frame.pos()
            self.drag_frame.hide()
            self.move(target)
            self._drag_started = False
            try:
                self._bring_to_front()
            except Exception:
                pass
            event.accept()
            return
        self._drag_started = False
        self._drag_press_ok = False
        super().mouseReleaseEvent(event)

    # ================== UI ==================
    def build_ui(self):
        """Build the layout of the current style: classic (DOS) or groove."""
        old = self.centralWidget()
        if old is not None:
            old.setParent(None)
            old.deleteLater()
        if getattr(self, "bios_root", None) is not None:
            self.bios_root.setParent(None)
            self.bios_root.deleteLater()
            self.bios_root = None
        self.setStyleSheet("")
        if self.ui_style == "groove":
            from UI import GrooveUI
            GrooveUI.build(self)
        else:
            self._build_classic_ui()
        self._build_bios_overlay()
        self.apply_background_image()

    def _after_build(self):
        """Wiring that both layouts need, and that a style switch must redo."""
        try:
            self.apply_theme()
        except Exception as e:
            log(f"apply_theme failed: {e}", 40)

        self.audio_level_frame.setVisible(self.show_audio_level)
        self.text_eq.fix_widths(self.dos_font)
        self.text_eq.set_mode(self.audio_level_mode)
        self.cover_label.setVisible(False)
        self.loop_label.setText(f"Loop: {self.loop_mode_names[self.loop_mode]}")

        self.setMouseTracking(True)
        if self.ui_style == "groove":
            # the skin decides: manifest.json "hide_mouse" and "drag"
            skin = getattr(self, "groove_skin", None)
            self.ui_hides_cursor = bool(getattr(skin, "hide_mouse", False))
            self.ui_drag_mode = str(getattr(skin, "drag_mode", "settings"))
        else:
            self.ui_hides_cursor = True
            self.ui_drag_mode = "always"
        # The groove layout is clickable (tiles, rail, search); classic stays
        # keyboard-only and lets the mouse drag the window.
        interactive = self.ui_style == "groove"
        self.file_list.setAttribute(
            Qt.WidgetAttribute.WA_TransparentForMouseEvents, not interactive)
        self.settings_list.setAttribute(
            Qt.WidgetAttribute.WA_TransparentForMouseEvents, not interactive)
        self.search_input.setAttribute(
            Qt.WidgetAttribute.WA_TransparentForMouseEvents, not interactive)
        self.progress_text.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        self.volume_text.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        for lbl in self.findChildren(QLabel):
            if lbl not in (self.min_btn, self.close_btn):
                lbl.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)

        self.volume_text.setValue(self.initial_volume)
        self.update_volume_to_actual()

    def rebuild_ui(self):
        """Switch layout style without stopping playback."""
        self.build_ui()
        self._after_build()
        if self.show_settings:
            if self.ui_style == "groove":
                from UI import GrooveUI
                GrooveUI.place_settings(self)
                self.groove_settings_root.show()
                self.groove_settings_root.raise_()
                GrooveUI.refresh_settings_tabs(self)
            else:
                self._place_bios()
                self.bios_root.show()
                self.bios_root.raise_()
            self.update_settings_list()
        try:
            if self.current_dir is None:
                self.show_source_list()
            else:
                self.refresh_current_directory()
        except Exception as e:
            log(f"[UI] rebuild list failed: {e}", 40)
        self.update_now_playing_marker()
        self.file_list.setFocus()
        if not self.show_settings:
            try:
                self.set_normal_mode()
            except Exception as exc:
                log(f"[UI] normal mode after rebuild failed: {exc}", 30)

    def _build_classic_ui(self):
        from UI import ClassicUI
        ClassicUI.build(self)

    def paintEvent(self, event):
        painter = QPainter(self)
        if (self.background_mode == "image"
                and self.bg_pixmap and not self.bg_pixmap.isNull()):
            cur = self.size()
            if self._bg_scaled is None or self._bg_scaled_for != cur:
                self._bg_scaled = self.bg_pixmap.scaled(
                    cur,
                    Qt.AspectRatioMode.KeepAspectRatioByExpanding,
                    Qt.TransformationMode.SmoothTransformation)
                self._bg_scaled_for = cur
            painter.drawPixmap(0, 0, self._bg_scaled)
            painter.fillRect(self.rect(), QColor(0, 0, 0, 100))
        if self.has_custom_border:
            painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
            pen = QPen(QColor(self.accent_color), 2)
            painter.setPen(pen)
            painter.drawRect(0, 0, self.width() - 1, self.height() - 1)
        painter.end()
        super().paintEvent(event)

    def apply_background_image(self):
        self.bg_pixmap = None
        self._bg_scaled = None
        self._bg_scaled_for = None

        if self.background_mode == "image":
            # portable copy in data/backgrounds first; then legacy absolute path
            custom_path = self._resolved_custom_bg()
            if custom_path:
                pm = QPixmap(custom_path)
                if not pm.isNull():
                    self.bg_pixmap = pm
            if self.bg_pixmap is None:
                builtin = resource_path("background.png")
                if os.path.isfile(builtin):
                    pm = QPixmap(builtin)
                    if not pm.isNull():
                        self.bg_pixmap = pm
            if self.bg_pixmap is None:
                self.background_mode = "solid"

        if self.ui_style == "groove":
            # The Groove stylesheet paints the rail/panels/root; do not set a
            # central-widget stylesheet here or it overrides all of them.
            translucent = self.background_mode in ("transparent", "aero", "image")
            self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, translucent)
            self.setAttribute(Qt.WidgetAttribute.WA_NoSystemBackground,
                              self.background_mode == "aero")
            central = self.centralWidget()
            if central is not None:
                central.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
                central.setAutoFillBackground(False)
            self.update()
            QTimer.singleShot(0, self._apply_aero_blur)
            return

        if self.background_mode == "transparent":
            # 0.20: Qt alpha only. Half-black sheet, desktop shows through, no DWM blur.
            self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
            self.setAttribute(Qt.WidgetAttribute.WA_NoSystemBackground, False)
            if self.centralWidget() is not None:
                self.centralWidget().setStyleSheet("background-color: rgba(0, 0, 0, 0.5);")
        elif self.background_mode == "aero":
            self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
            self.setAttribute(Qt.WidgetAttribute.WA_NoSystemBackground, True)
            if self.centralWidget() is not None:
                a = self._aero_overlay_alpha()
                self.centralWidget().setStyleSheet(f"background-color: rgba(8, 8, 12, {a});")
        else:
            self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, False)
            self.setAttribute(Qt.WidgetAttribute.WA_NoSystemBackground, False)
            if self.centralWidget() is not None:
                if self.background_mode == "solid":
                    self.centralWidget().setStyleSheet("background-color: #000000;")
                else:
                    self.centralWidget().setStyleSheet("background-color: transparent;")
        if hasattr(self, 'right_frame'):
            self.right_frame.setStyleSheet("background-color: transparent;")
        self.update()
        QTimer.singleShot(0, self._apply_aero_blur)

    def _apply_aero_blur(self):
        mode = self.background_mode
        try:
            if mode == "aero":
                apply_window_blur(self.winId(), True, opacity=getattr(self, "aero_opacity", 40), kind="aero")
            elif mode == "transparent":
                apply_window_blur(self.winId(), False, kind="qt")
                self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
                if self.centralWidget() is not None and self.ui_style != "groove":
                    self.centralWidget().setStyleSheet("background-color: rgba(0, 0, 0, 0.5);")
            else:
                apply_window_blur(self.winId(), False, kind="off")
        except Exception as e:
            log(f"[Aero] {e}", 30)

    def showEvent(self, event):
        super().showEvent(event)
        # Win11 reapplies acrylic after show. Push the real mode again.
        QTimer.singleShot(0, self._apply_aero_blur)
        QTimer.singleShot(250, self._apply_aero_blur)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        if getattr(self, "bios_root", None) is not None and self.bios_root.isVisible():
            self._place_bios()
        root = getattr(self, "groove_settings_root", None)
        if root is not None and root.isVisible():
            from UI import GrooveUI
            GrooveUI.place_settings(self)

    # ================== SETTINGS UI ==================

    def all_themes(self):
        rows = list(self.THEMES)
        for t in self.custom_themes or []:
            rows.append((t["name"], t["bg"], t["accent"]))
        return rows

    def _theme_tuple(self, index=None):
        themes = self.all_themes()
        if index is None:
            index = self.current_theme_index
        if index < 0 or index >= len(themes):
            index = 0
        return themes[index]

    def _build_bios_overlay(self):
        self.bios_root = QFrame(self)
        self.bios_root.setObjectName("BiosRoot")
        self.bios_root.hide()
        lay = QVBoxLayout(self.bios_root)
        lay.setContentsMargins(12, 10, 12, 10)
        lay.setSpacing(6)
        self.bios_title = QLabel("SETTING")
        self.bios_title.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.bios_page_label = QLabel("")
        self.bios_page_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        lay.addWidget(self.bios_title)
        lay.addWidget(self.bios_page_label)
        self.settings_list.setParent(self.bios_root)
        self.settings_list.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.settings_list.show()
        lay.addWidget(self.settings_list, 1)
        self.bios_hint = QLabel("←/→ Page    ↑/↓ Move    Enter    Esc/F7 Back")
        self.bios_hint.setAlignment(Qt.AlignmentFlag.AlignCenter)
        lay.addWidget(self.bios_hint)

        self.bios_editor = QFrame(self.bios_root)
        self.bios_editor.setObjectName("BiosEditor")
        self.bios_editor.hide()
        el = QVBoxLayout(self.bios_editor)
        el.setContentsMargins(10, 8, 10, 8)
        self.bios_editor_title = QLabel("")
        self.bios_editor_title.setAlignment(Qt.AlignmentFlag.AlignCenter)
        el.addWidget(self.bios_editor_title)
        self.bios_editor_list = QListWidget()
        self.bios_editor_list.setFont(self.dos_font)
        self.bios_editor_list.itemActivated.connect(self._on_bios_choice)
        el.addWidget(self.bios_editor_list, 1)
        self.bios_text = QTextEdit()
        self.bios_text.setReadOnly(True)
        self.bios_text.setFont(self.dos_font)
        self.bios_text.hide()
        el.addWidget(self.bios_text, 1)
        self.bios_form = QWidget()
        form = QVBoxLayout(self.bios_form)
        form.setContentsMargins(0, 0, 0, 0)
        self.theme_mode_label = QLabel("Input: HEX    ←/→ RGB")
        self.theme_mode_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.theme_bg = QLineEdit()
        self.theme_accent = QLineEdit()
        self.theme_bg.setPlaceholderText("Background #RRGGBB")
        self.theme_accent.setPlaceholderText("Accent #RRGGBB")
        form.addWidget(self.theme_mode_label)
        for w in (self.theme_bg, self.theme_accent):
            w.setFont(self.dos_font)
            w.installEventFilter(self)
            form.addWidget(w)
        self.bios_save_btn = QPushButton("Save Colour")
        self.bios_cancel_btn = QPushButton("Cancel")
        self.bios_save_btn.setFont(self.dos_font)
        self.bios_cancel_btn.setFont(self.dos_font)
        self.bios_save_btn.clicked.connect(self._save_custom_theme)
        self.bios_cancel_btn.clicked.connect(self._close_bios_editor)
        form.addWidget(self.bios_save_btn)
        form.addWidget(self.bios_cancel_btn)
        self.bios_form.hide()
        el.addWidget(self.bios_form)
        self.bios_editor_hint = QLabel("Enter apply    Esc/F7 back")
        self.bios_editor_hint.setAlignment(Qt.AlignmentFlag.AlignCenter)
        el.addWidget(self.bios_editor_hint)
        self.settings_list.installEventFilter(self)
        self.bios_editor_list.installEventFilter(self)
        self._block_setting_mouse(self.bios_root)

    def _settings_ui(self):
        """The settings widgets of the active layout (Groove has its own)."""
        if (self.ui_style == "groove"
                and getattr(self, "groove_settings_list", None) is not None):
            return {
                "list": self.groove_settings_list,
                "page_label": None,
                "editor": self.groove_editor,
                "editor_list": self.groove_editor_list,
                "editor_title": self.groove_editor_title,
                "editor_hint": self.groove_editor_hint,
                "editor_text": self.groove_editor_text,
                "root": self.groove_settings_root,
                "groove": True,
            }
        return {
            "list": self.settings_list,
            "page_label": self.bios_page_label,
            "editor": self.bios_editor,
            "editor_list": self.bios_editor_list,
            "editor_title": self.bios_editor_title,
            "editor_hint": self.bios_editor_hint,
            "editor_text": self.bios_text,
            "root": getattr(self, "bios_root", None),
            "groove": False,
        }

    def _style_bios(self):
        if getattr(self, "bios_root", None) is None:
            return
        c = self.accent_color
        bg = "#000000"
        sheet = (
            f"QFrame#BiosRoot {{ background-color: {bg}; color: {c}; border: 2px solid {c}; }}"
            f"QFrame#BiosEditor {{ background-color: {bg}; color: {c}; border: 2px solid {c}; }}"
            f"QFrame#BiosRoot QWidget {{ background-color: {bg}; color: {c}; }}"
            f"QFrame#BiosRoot QListWidget {{ background-color: {bg}; color: {c}; border: 1px solid {c}; }}"
            f"QFrame#BiosRoot QListWidget::item:selected {{ background-color: {c}; color: {bg}; }}"
            f"QFrame#BiosRoot QLineEdit {{ background-color: {bg}; color: {c}; border: 1px solid {c}; }}"
            f"QFrame#BiosRoot QPushButton {{ background-color: {bg}; color: {c}; border: 1px solid {c}; }}"
            f"QFrame#BiosRoot QLabel {{ background-color: transparent; color: {c}; }}"
            f"QFrame#BiosRoot QTextEdit {{ background-color: {bg}; color: {c}; border: 1px solid {c}; }}"
        )
        self.bios_root.setStyleSheet(sheet)
        for w in (self.bios_title, self.bios_page_label, self.bios_hint,
                  self.bios_editor_title, self.bios_editor_hint,
                  self.settings_list, self.bios_editor_list, self.bios_text):
            w.setFont(self.dos_font)

    def _place_bios(self):
        if getattr(self, "bios_root", None) is None:
            return
        self.bios_root.setGeometry(self.rect().adjusted(8, 8, -8, -8))
        if self.bios_editor.isVisible():
            self._place_bios_editor()

    def _place_bios_editor(self):
        ui = self._settings_ui()
        host = ui["root"]
        editor = ui["editor"]
        if host is None or editor is None:
            return
        w = min(560, max(280, host.width() - 80))
        h = min(420, max(220, host.height() - 80))
        editor.setGeometry((host.width() - w) // 2, (host.height() - h) // 2, w, h)
        editor.raise_()

    def _close_bios_editor(self):
        ui = self._settings_ui()
        if ui["editor"] is None:
            return
        ui["editor"].hide()
        if not ui["groove"]:
            self.bios_form.hide()
        ui["editor_text"].hide()
        ui["editor_list"].show()
        self._bios_kind = ""
        if self.show_settings and ui["list"] is not None:
            ui["list"].setFocus()

    def _shift_bios_page(self, delta):
        pages = self._bios_pages()
        if not pages:
            return
        self._bios_page = (self._bios_page + delta) % len(pages)
        self._close_bios_editor()
        self.update_settings_list()

    def _settings_key(self, key):
        if key in (Qt.Key.Key_Escape, Qt.Key.Key_F7):
            if self._settings_ui()["editor"].isVisible():
                self._close_bios_editor()
            else:
                self.toggle_settings_page()
            return True
        if self._settings_ui()["editor"].isVisible():
            if key in (Qt.Key.Key_Left, Qt.Key.Key_Right):
                return True
            return False
        if key == Qt.Key.Key_Left:
            self._shift_bios_page(-1)
            return True
        if key == Qt.Key.Key_Right:
            self._shift_bios_page(1)
            return True
        return False

    def eventFilter(self, obj, event):
        if self.show_settings and event.type() == QEvent.Type.KeyPress:
            key = event.key()
            if obj in (getattr(self, "theme_bg", None), getattr(self, "theme_accent", None)):
                if key == Qt.Key.Key_Left:
                    self._set_theme_input_mode("hex")
                    return True
                if key == Qt.Key.Key_Right:
                    self._set_theme_input_mode("rgb")
                    return True
                if key in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
                    self._save_custom_theme()
                    return True
                if key == Qt.Key.Key_Escape:
                    self._close_bios_editor()
                    return True
            ui = self._settings_ui()
            if obj in (self.settings_list, getattr(self, "groove_settings_list", None)) \
                    and not ui["editor"].isVisible():
                if key in (Qt.Key.Key_Left, Qt.Key.Key_Right, Qt.Key.Key_Escape, Qt.Key.Key_F7):
                    self._settings_key(key)
                    return True
            if obj in (self.bios_editor_list, getattr(self, "groove_editor_list", None)) \
                    and key in (Qt.Key.Key_Escape, Qt.Key.Key_F7):
                self._close_bios_editor()
                return True
        return super().eventFilter(obj, event)

    def _bios_pages(self):
        yn = lambda v: "Y" if v else "N"
        theme_name = self._theme_tuple()[0]
        time_label = "MM:SS.CC" if self.time_format == TIME_FORMAT_MM_SS_CC else "MM:SS"
        bg_state = self.background_mode
        if self.background_mode == "image" and self._resolved_custom_bg():
            bg_state = "image (custom)"
        library = [("folder_add", "Add Music Folder", "")]
        for i, path in enumerate(self.source_paths):
            library.append((f"folder_remove:{i}", "Remove Folder", path))
        library.append(("refresh", "Refresh File List", ""))
        library.append(("scan", "Scan This Folder Durations", "F10"))
        return [
            ("General", [
                ("always_on_top", "Always on Top", yn(self.is_always_on_top)),
                ("screensaver", "Allow Screensaver While Playing", yn(self.allow_screensaver)),
                ("themes", "Themes", theme_name),
                ("ui_style", "UI Style",
                 "Classic" if self.ui_style != "groove" else f"Skin: {self.skin_name}"),
                ("time_format", "Time Format", time_label),
            ]),
            ("Audio", [
                ("output", "Output Device", self._main_output_device_label()),
                ("output_2", "Output 2", self._device_label(self.output_device_2)),
                ("output_3", "Output 3", self._device_label(self.output_device_3)),
                ("out_rate", "Sample Rate", f"{self.out_rate} Hz"),
                ("out_bits", "Bit Depth", f"{self.out_bits} bit"),
                ("out_channels", "Channels", self.out_layout),
                ("audio_level", "Audio Level", yn(self.show_audio_level)),
                ("audio_source", "Audio Level Source", self.audio_level_source),
                ("audio_mode", "Audio Level Mode", self.audio_level_mode),
            ]),
            ("Preference", [
                ("background", "Background", bg_state),
                ("aero", "Aero Opacity", f"{getattr(self, 'aero_opacity', 40)}%"),
                ("bg_image", "Background Image", "pick"),
                ("bg_clear", "Clear Background Image", ""),
                ("duration", "Show Duration", yn(self.show_duration)),
                ("meta", "Show Artist / Album / Track#", yn(self.show_track_meta)),
                ("cover", "Show Cover Art", yn(self.show_cover_art)),
                ("counts", "Show Play Counts", yn(self.show_play_counts)),
            ]),
            ("Library", library),
            ("Options", [
                ("log", "Log Save", yn(core_mod.LOG_ENABLED)),
                ("openwith", "Register Open With", ""),
                ("clear_history", "Clear History", ""),
                ("clear_counts", "Clear Play Counts", ""),
                ("clear_favs", "Clear Favorites", ""),
                ("clear_cache", "Clear Duration Cache", ""),
                ("reset", "Reset All Settings", ""),
                ("about", "About", APP_VERSION),
            ]),
        ]

    def update_settings_list(self):
        ui = self._settings_ui()
        if ui["root"] is None:
            return
        pages = self._bios_pages()
        if self._bios_page < 0 or self._bios_page >= len(pages):
            self._bios_page = 0
        title, rows = pages[self._bios_page]
        if ui["page_label"] is not None:
            ui["page_label"].setText(f"←  {title}  →     {self._bios_page + 1}/{len(pages)}")
        else:
            from UI import GrooveUI
            GrooveUI.refresh_settings_tabs(self)
        target = ui["list"]
        row = target.currentRow()
        target.clear()
        for sid, label, value in rows:
            if ui["groove"]:
                item = QListWidgetItem(label)
                item.setData(int(Qt.ItemDataRole.UserRole) + 1, str(value or ""))
            else:
                text = f"{label:<34} [{value}]" if value else label
                item = QListWidgetItem(text)
            item.setData(Qt.ItemDataRole.UserRole, sid)
            target.addItem(item)
        if target.count():
            target.setCurrentRow(max(0, min(row, target.count() - 1)))

    def on_setting_selected(self, item):
        sid = item.data(Qt.ItemDataRole.UserRole)
        if not isinstance(sid, str) or not sid:
            return
        self._edit_setting(sid)

    def _block_setting_mouse(self, root):
        root.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        for child in root.findChildren(QWidget):
            child.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)

    def _edit_setting(self, sid):
        if sid == "always_on_top":
            self.toggle_always_on_top()
            self.update_settings_list()
        elif sid == "screensaver":
            self.allow_screensaver = not self.allow_screensaver
            self._set_keep_awake(False)
            self._save_settings()
            self.update_settings_list()
        elif sid == "themes":
            self._open_theme_choices()
        elif sid == "ui_style":
            self._open_ui_style_choices()
        elif sid == "time_format":
            self._open_choice("Time Format", "time_format", [("MM:SS", TIME_FORMAT_MM_SS), ("MM:SS.CC", TIME_FORMAT_MM_SS_CC)], self.time_format)
        elif sid == "output":
            self._open_choice("Output Device", "output", self._output_choice_rows(), self.output_device or "")
        elif sid == "output_2":
            self._open_choice("Output 2", "output_2", self._output_choice_rows(), self.output_device_2 or "")
        elif sid == "output_3":
            self._open_choice("Output 3", "output_3", self._output_choice_rows(), self.output_device_3 or "")
        elif sid == "out_rate":
            rows = [(str(hz), hz) for hz in OUT_RATES]
            self._open_choice("Sample Rate (Hz)", "out_rate", rows, self.out_rate)
        elif sid == "out_bits":
            rows = [(f"{b} bit", b) for b in OUT_BITS]
            self._open_choice("Bit Depth", "out_bits", rows, self.out_bits)
        elif sid == "out_channels":
            rows = [(name, name) for name, _n in OUT_LAYOUTS]
            self._open_choice("Channels", "out_channels", rows, self.out_layout)
        elif sid == "audio_level":
            self.show_audio_level = not self.show_audio_level
            self.audio_level_frame.setVisible(self.show_audio_level)
            self._save_settings()
            self.update_settings_list()
        elif sid == "audio_source":
            self._open_choice("Audio Level Source", "audio_source", [("file", "file"), ("system", "system")], self.audio_level_source)
        elif sid == "audio_mode":
            self._open_choice("Audio Level Mode", "audio_mode", [("all", "all"), ("volume", "volume")], self.audio_level_mode)
        elif sid == "background":
            self._open_choice("Background", "background", [
                ("transparent", "transparent"), ("aero", "aero"), ("solid", "solid"), ("image", "image"),
            ], self.background_mode)
        elif sid == "aero":
            cur = int(getattr(self, "aero_opacity", 40))
            rows = [(f"{n}%", n) for n in range(0, 101, 10)]
            self._open_choice("Aero Opacity", "aero", rows, cur)
        elif sid == "bg_image":
            self.pick_background_image()
            self.update_settings_list()
        elif sid == "bg_clear":
            self._confirm_clear(
                "Clear the custom background image?",
                self.clear_background_image)
        elif sid == "duration":
            self.show_duration = not self.show_duration
            self._save_settings()
            self.update_settings_list()
        elif sid == "meta":
            self.show_track_meta = not self.show_track_meta
            self._save_settings()
            self._apply_meta_visibility()
            if self.current_track_info:
                self._update_track_display(self.current_track_info)
            self.update_settings_list()
        elif sid == "cover":
            self.show_cover_art = not self.show_cover_art
            self._save_settings()
            self.update_settings_list()
        elif sid == "counts":
            self.show_play_counts = not self.show_play_counts
            self._save_settings()
            self.update_settings_list()
        elif sid == "folder_add":
            folder = QFileDialog.getExistingDirectory(self, "Select music folder")
            if folder:
                if folder not in self.source_paths:
                    self.source_paths.append(folder)
                    self._save_playlist()
                    self.track_status.setText(f"Added: {folder}")
                    log(f"[Settings] Added folder: {folder}", 20)
                else:
                    self.track_status.setText("Folder already in list")
            self.update_settings_list()
        elif sid.startswith("folder_remove:"):
            try:
                idx = int(sid.split(":", 1)[1])
            except ValueError:
                return
            if not (0 <= idx < len(self.source_paths)):
                return
            removed = self.source_paths[idx]
            self._confirm_clear(
                f"Remove this music folder from the list?\n\n{removed}\n\n"
                "Files on disk are NOT deleted.",
                lambda i=idx: self._do_remove_folder(i))
        elif sid == "refresh":
            self.refresh_current_directory()
            self.track_status.setText("File list refreshed")
        elif sid == "scan":
            self.toggle_settings_page()
            self.start_duration_scan()
        elif sid == "log":
            self.toggle_log_enabled()
            self.update_settings_list()
        elif sid == "openwith":
            self.register_open_with_dialog()
        elif sid == "clear_history":
            self._confirm_clear("Clear all play history?", self._do_clear_history)
        elif sid == "clear_counts":
            self._confirm_clear("Clear all play counts?", self._do_clear_counts)
        elif sid == "clear_favs":
            self._confirm_clear("Clear all favorites lists?", self._do_clear_favs)
        elif sid == "clear_cache":
            self._confirm_clear("Clear duration cache? Duration labels will be re-scanned.", self._do_clear_cache)
        elif sid == "reset":
            self._confirm_clear("Reset all settings to default?", self._reset_all_settings)
        elif sid == "about":
            self.show_about_dialog()

    def _confirm_clear(self, question, fn):
        box = QMessageBox(self)
        box.setIcon(QMessageBox.Icon.Warning)
        box.setWindowTitle("Warning")
        box.setText(question)
        box.setInformativeText("This cannot be undone.\nPress Yes to delete. Press No to keep it.")
        box.setStandardButtons(QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No)
        box.setDefaultButton(QMessageBox.StandardButton.No)
        yes = box.button(QMessageBox.StandardButton.Yes)
        if yes is not None:
            yes.setText("Yes")
        if self.is_always_on_top:
            box.setWindowFlag(Qt.WindowType.WindowStaysOnTopHint, True)
        if box.exec() == QMessageBox.StandardButton.Yes:
            fn()
        self.update_settings_list()

    def _do_remove_folder(self, idx):
        if not (0 <= idx < len(self.source_paths)):
            return
        removed = self.source_paths.pop(idx)
        self._save_playlist()
        self.track_status.setText(f"Removed: {removed}")
        log(f"[Settings] Removed source folder: {removed}", 20)

    def _do_clear_history(self):
        self.history_paths = []
        self._save_history()
        self.track_status.setText("History cleared")
        log("[Settings] History cleared", 20)

    def _do_clear_counts(self):
        self.play_counts = {}
        self._save_history()
        self.track_status.setText("Play counts cleared")
        log("[Settings] Play counts cleared", 20)

    def _do_clear_favs(self):
        self.favorites = {}
        self._save_playlist()
        self.track_status.setText("Favorites cleared")
        log("[Settings] Favorites cleared", 20)

    def _do_clear_cache(self):
        self.folder_cache.clear()
        self._mark_cache_dirty()
        self._write_cache()
        self.track_status.setText("Cache cleared")
        log("[Settings] Duration cache cleared", 20)

    def _open_choice(self, title, kind, rows, current):
        ui = self._settings_ui()
        self._bios_kind = kind
        if not ui["groove"]:
            self.bios_form.hide()
            self.bios_text.hide()
        else:
            ui["editor_text"].hide()
        ui["editor_list"].show()
        ui["editor_title"].setText(title)
        ui["editor_hint"].setText("↑/↓ Move    Enter apply    Esc/F7 back")
        ui["editor_list"].clear()
        selected = 0
        for i, (label, payload) in enumerate(rows):
            item = QListWidgetItem(str(label))
            item.setData(Qt.ItemDataRole.UserRole, payload)
            ui["editor_list"].addItem(item)
            if payload == current:
                selected = i
        ui["editor"].show()
        self._place_bios_editor()
        ui["editor_list"].setCurrentRow(selected)
        ui["editor_list"].setFocus()

    def _open_theme_choices(self):
        rows = []
        for i, (name, _bg, _ac) in enumerate(self.all_themes()):
            tag = name if i < len(self.THEMES) else f"{name}  (custom)"
            rows.append((tag, f"pick:{i}"))
        if self.ui_style != "groove":
            rows.append(("Add Colour...", "add"))
        for i, t in enumerate(self.custom_themes or []):
            rows.append((f"Delete {t['name']}", f"del:{i}"))
        self._open_choice("Themes", "themes", rows, f"pick:{self.current_theme_index}")

    def _show_bios_text(self, title, text):
        ui = self._settings_ui()
        self._bios_kind = "text"
        if not ui["groove"]:
            self.bios_form.hide()
        ui["editor_list"].hide()
        ui["editor_text"].show()
        ui["editor_title"].setText(title)
        ui["editor_hint"].setText("Esc/F7 back")
        ui["editor_text"].setPlainText(text or "")
        ui["editor"].show()
        self._place_bios_editor()
        ui["editor_text"].setFocus()

    def _set_theme_input_mode(self, mode):
        mode = "rgb" if mode == "rgb" else "hex"
        old = getattr(self, "theme_mode", "hex")
        if old != mode and self.theme_bg.text().strip():
            self.theme_mode = old
            bg = self._parse_colour(self.theme_bg.text()) or "#000000"
            accent = self._parse_colour(self.theme_accent.text()) or "#FFFFFF"
            self.theme_mode = mode
            if mode == "rgb":
                self.theme_bg.setText(self._hex_to_csv(bg))
                self.theme_accent.setText(self._hex_to_csv(accent))
            else:
                self.theme_bg.setText(bg)
                self.theme_accent.setText(accent)
        self.theme_mode = mode
        if mode == "hex":
            self.theme_mode_label.setText("Input: HEX    ←/→ RGB")
            self.theme_bg.setPlaceholderText("Background #RRGGBB")
            self.theme_accent.setPlaceholderText("Accent #RRGGBB")
        else:
            self.theme_mode_label.setText("Input: RGB    ← HEX / →")
            self.theme_bg.setPlaceholderText("Background R,G,B")
            self.theme_accent.setPlaceholderText("Accent R,G,B")

    def _hex_to_csv(self, hex_color):
        h = str(hex_color or "#000000").lstrip("#")
        try:
            r, g, b = int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16)
        except (ValueError, IndexError):
            r = g = b = 0
        return f"{r},{g},{b}"

    def _parse_colour(self, text):
        text = (text or "").strip()
        if self.theme_mode == "rgb":
            parts = [p.strip() for p in text.replace(" ", "").split(",") if p.strip() != ""]
            if len(parts) != 3:
                return None
            try:
                nums = [int(p) for p in parts]
            except ValueError:
                return None
            if any(n < 0 or n > 255 for n in nums):
                return None
            return "#{:02X}{:02X}{:02X}".format(*nums)
        if not text.startswith("#"):
            text = "#" + text
        hexdigits = set("0123456789abcdefABCDEF")
        if len(text) == 7 and all(ch in hexdigits for ch in text[1:]):
            return text.upper()
        return None

    def _next_theme_name(self):
        used = {str(t.get("name") or "") for t in (self.custom_themes or [])}
        n = 1
        while f"Custom {n:02d}" in used:
            n += 1
        return f"Custom {n:02d}"

    def _open_theme_form(self):
        dlg = ColourDialog(self, self.dos_font)
        if self.is_always_on_top:
            dlg.setWindowFlag(Qt.WindowType.WindowStaysOnTopHint, True)
        if dlg.exec() != QDialog.DialogCode.Accepted:
            return
        bg = dlg.result_bg
        accent = dlg.result_accent
        if not bg or not accent:
            return
        name = self._next_theme_name()
        self.custom_themes.append({"name": name, "bg": bg, "accent": accent})
        self.custom_themes = self.custom_themes[:24]
        self.current_theme_index = len(self.THEMES) + len(self.custom_themes) - 1
        picked = self._theme_tuple()
        self.bg_color = picked[1]
        self.accent_color = picked[2]
        self.apply_theme()
        self._save_settings()
        self.track_status.setText(f"Colour saved: {name}")
        log(f"[Settings] custom theme {name} {bg} {accent}", 20)
        self._close_bios_editor()
        self.update_settings_list()

    def _save_custom_theme(self):
        bg = self._parse_colour(self.theme_bg.text())
        accent = self._parse_colour(self.theme_accent.text())
        if not bg or not accent:
            if self.theme_mode == "rgb":
                self.track_status.setText("RGB is R,G,B  each 0-255")
            else:
                self.track_status.setText("HEX is #RRGGBB")
            return
        name = self._next_theme_name()
        self.custom_themes.append({"name": name, "bg": bg, "accent": accent})
        self.custom_themes = self.custom_themes[:24]
        self.current_theme_index = len(self.THEMES) + len(self.custom_themes) - 1
        picked = self._theme_tuple()
        self.bg_color = picked[1]
        self.accent_color = picked[2]
        self.apply_theme()
        self._save_settings()
        self.track_status.setText(f"Colour saved: {name}")
        log(f"[Settings] custom theme {name} {bg} {accent}", 20)
        self._close_bios_editor()
        self.update_settings_list()

    def _register_open_with_text(self):
        if sys.platform != "win32":
            return "Windows only."
        try:
            _n, cmd = register_open_with()
        except Exception as e:
            log(f"[OpenWith] register failed: {e}", 40)
            return f"Register failed:\n{e}"
        self.track_status.setText("Registered for Open with")
        return (
            "已登錄 dem_player。\n\n"
            "在歌曲上按右鍵 → 開啟檔案方式 → 選擇其他應用程式 → dem_player\n"
            "（Windows 11：顯示更多選項 → 開啟檔案方式）\n\n"
            "這不會搶走預設播放器。\n"
            "若播放器已經開著，檔案會送到這一個視窗。\n\n"
            f"{cmd}"
        )

    def _on_bios_choice(self, item):
        payload = item.data(Qt.ItemDataRole.UserRole)
        kind = self._bios_kind
        if kind == "ui_style":
            token = str(payload or "")
            changed = False
            if token == "classic":
                changed = self.switch_ui_style("classic", keep_settings=True)
            elif token.startswith("skin:"):
                changed = self.switch_ui_style(
                    "groove", token.split(":", 1)[1], keep_settings=True)
            if not changed:
                self._close_bios_editor()
                self.update_settings_list()
            return
        if kind == "themes":
            token = str(payload or "")
            if token == "add":
                self._open_theme_form()
                return
            if token.startswith("del:"):
                try:
                    idx = int(token.split(":", 1)[1])
                except ValueError:
                    idx = -1
                if 0 <= idx < len(self.custom_themes):
                    removed = self.custom_themes.pop(idx)
                    if self.current_theme_index >= len(self.all_themes()):
                        self.current_theme_index = 0
                    picked = self._theme_tuple()
                    self.bg_color = picked[1]
                    self.accent_color = picked[2]
                    self.apply_theme()
                    self._save_settings()
                    self.track_status.setText(f"Theme deleted: {removed['name']}")
                self._close_bios_editor()
                self.update_settings_list()
                return
            if token.startswith("pick:"):
                try:
                    self.current_theme_index = int(token.split(":", 1)[1])
                except ValueError:
                    self.current_theme_index = 0
                picked = self._theme_tuple()
                self.bg_color = picked[1]
                self.accent_color = picked[2]
                self.apply_theme()
                self._save_settings()
            self._close_bios_editor()
            self.update_settings_list()
            return
        if payload is False and kind in (
            "bg_clear", "clear_history", "clear_counts", "clear_favs", "clear_cache", "reset",
            "folder_remove",
        ) or (isinstance(kind, str) and kind.startswith("folder_remove") and payload is False):
            self._close_bios_editor()
            return
        self._apply_bios_value(kind, payload)
        self._close_bios_editor()
        self.update_settings_list()

    def _apply_bios_value(self, kind, payload):
        if kind == "always_on_top":
            if bool(payload) != self.is_always_on_top:
                self.toggle_always_on_top()
        elif kind == "screensaver":
            self.allow_screensaver = bool(payload)
            self._set_keep_awake(self.audio_engine.is_playing())
            self._save_settings()
        elif kind == "time_format":
            self.time_format = payload
            self._save_settings()
            self.update_ui()
        elif kind == "output":
            self.output_device = self._keep_device(payload)
            self._apply_output_routes(restart=True)
            self._save_settings()
        elif kind == "output_2":
            self.output_device_2 = self._keep_device(payload)
            self._apply_output_routes(restart=True)
            self._save_settings()
        elif kind == "output_3":
            self.output_device_3 = self._keep_device(payload)
            self._apply_output_routes(restart=True)
            self._save_settings()
        elif kind == "out_rate":
            self._set_output_format(int(payload), self.out_bits, self.out_layout)
        elif kind == "out_bits":
            self._set_output_format(self.out_rate, int(payload), self.out_layout)
        elif kind == "out_channels":
            self._set_output_format(self.out_rate, self.out_bits, str(payload))
        elif kind == "audio_level":
            self.show_audio_level = bool(payload)
            self.audio_level_frame.setVisible(self.show_audio_level)
            self._save_settings()
        elif kind == "audio_source":
            if payload != self.audio_level_source:
                self.toggle_audio_level_source()
        elif kind == "audio_mode":
            self.audio_level_mode = payload
            self.text_eq.set_mode(self.audio_level_mode)
            self._save_settings()
        elif kind == "background":
            self.background_mode = payload
            self.apply_theme()
            self._save_settings()
            self.track_status.setText(f"Background: {self.background_mode}")
        elif kind == "aero":
            self.aero_opacity = int(payload)
            self.apply_theme()
            self._save_settings()
        elif kind == "duration":
            self.show_duration = bool(payload)
            self._save_settings()
            if self.current_dir:
                self.refresh_current_directory()
        elif kind == "meta":
            self.show_track_meta = bool(payload)
            self._save_settings()
            self._apply_meta_visibility()
            if self.current_track_info:
                self._update_track_display(self.current_track_info)
        elif kind == "cover":
            self.show_cover_art = bool(payload)
            self._save_settings()
            self.load_cover_art(self.current_file_path)
        elif kind == "counts":
            self.show_play_counts = bool(payload)
            self._save_settings()
        elif kind == "log":
            want = bool(payload)
            if want != bool(core_mod.LOG_ENABLED):
                self.toggle_log_enabled()
        elif kind == "bg_clear" and payload:
            self.clear_background_image()
        elif kind == "clear_history" and payload:
            self.history_paths = []
            self._save_history()
            self.track_status.setText("History cleared")
            log("[Settings] History cleared", 20)
        elif kind == "clear_counts" and payload:
            self.play_counts = {}
            self._save_history()
            self.track_status.setText("Play counts cleared")
        elif kind == "clear_favs" and payload:
            self.favorites = {}
            self._save_playlist()
            self.track_status.setText("Favorites cleared")
        elif kind == "clear_cache" and payload:
            self.folder_cache.clear()
            self._mark_cache_dirty()
            self._write_cache()
            self.track_status.setText("Cache cleared")
        elif kind == "reset" and payload:
            self._reset_all_settings()
        elif isinstance(kind, str) and kind.startswith("folder_remove:") and payload:
            try:
                idx = int(kind.split(":", 1)[1])
            except ValueError:
                return
            if 0 <= idx < len(self.source_paths):
                removed = self.source_paths.pop(idx)
                self._save_playlist()
                self.track_status.setText(f"Removed: {removed}")
                log(f"[Settings] Removed source folder: {removed}", 20)

    def _reset_all_settings(self):
        self.current_theme_index = 0
        self.show_play_counts = True
        self.show_duration = True
        self.audio_level_mode = "all"
        self.show_cover_art = True
        self.show_audio_level = False
        self.audio_level_source = "file"
        self.loop_mode = 0
        self.background_mode = "aero"
        self.aero_opacity = 40
        self._remove_custom_bg_file()
        self.is_always_on_top = False
        self.allow_screensaver = False
        self.time_format = TIME_FORMAT_MM_SS_CC
        self.output_device = ""
        self.output_device_2 = NO_DEVICE
        self.output_device_3 = NO_DEVICE
        self.show_track_meta = True
        self.out_rate = 44100
        self.out_bits = 16
        self.out_layout = "2.0"
        self.out_channels = 2
        self.audio_engine.set_output_format(self.out_rate, self.out_bits, self.out_channels)
        self._apply_output_routes(restart=False)
        self._apply_meta_visibility()
        self.engine_mode = "auto"
        self.bg_color = self.THEMES[0][1]
        self.accent_color = self.THEMES[0][2]
        self.volume_text.setValue(50)
        self.loop_label.setText("Loop: OFF")
        self.apply_theme()
        self._save_settings()
        self.track_status.setText("Settings reset")
        log("[Settings] All settings reset to default", 20)

    def register_open_with_dialog(self):
        if sys.platform != "win32":
            QMessageBox.information(self, "Open With", "Windows only.")
            return
        try:
            n, cmd = register_open_with()
        except Exception as e:
            log(f"[OpenWith] register failed: {e}", 40)
            QMessageBox.warning(self, "Open With", f"Register failed:\n{e}")
            return
        self.track_status.setText("Registered for Open with")
        QMessageBox.information(
            self,
            "以這個程式開啟",
            "已登錄 dem_player。\n\n"
            "在歌曲上按右鍵 → 開啟檔案方式 → 選擇其他應用程式 → dem_player\n"
            "（Windows 11：顯示更多選項 → 開啟檔案方式）\n\n"
            "這不會搶走預設播放器。\n"
            "若播放器已經開著，檔案會送到這一個視窗。\n\n"
            f"{cmd}",
        )

    def toggle_time_format(self):
        if self.time_format == TIME_FORMAT_MM_SS_CC:
            self.time_format = TIME_FORMAT_MM_SS
        else:
            self.time_format = TIME_FORMAT_MM_SS_CC
        self._save_settings()
        log(f"[Settings] Time format = {self.time_format}", 20)
        self.update_ui()

    def show_about_dialog(self):
        info = self._build_about_text()
        try:
            dlg = AboutDialog(self, info, self.accent_color, self.dos_font)
            dlg.exec()
        except Exception as e:
            log(f"[About] dialog failed: {e}", 40)
            QMessageBox.information(self, f"About dem_player {APP_VERSION}", info)


    def _build_about_text(self):
        yesno = lambda v: "yes" if v else "no"
        window_names = {0: "normal", 1: "fullscreen", 2: "mini", 3: "bar"}
        theme_name = self._theme_tuple()[0]
        log_path = ""
        try:
            if core_mod.LOG_FILE is not None:
                log_path = getattr(core_mod.LOG_FILE, "name", "") or ""
        except Exception:
            log_path = ""
        custom_ok = bool(self._resolved_custom_bg())
        backend = self.audio_engine.current_name or getattr(self, "current_engine", "") or "-"
        paused = False
        playing = False
        try:
            playing = self.audio_engine.is_playing()
            paused = self.audio_engine.is_paused()
        except Exception:
            pass
        if paused:
            play_state = "paused"
        elif playing:
            play_state = "playing"
        else:
            play_state = "stopped"

        lines = []
        lines.append(f"dem_player {APP_VERSION}")
        lines.append("https://github.com/999jjkl/dem_player")
        lines.append("")
        lines.append("--- Environment ---")
        lines.append(f"Python      : {sys.version.splitlines()[0]}")
        lines.append(f"Platform    : {sys.platform}")
        lines.append(f"Frozen      : {getattr(sys, 'frozen', False)}")
        lines.append(f"numpy       : {_ensure_numpy() is not None}")
        lines.append(f"sounddevice : {_ensure_sd() is not None}")
        lines.append(f"mutagen     : {HAS_MUTAGEN}" + ("" if HAS_MUTAGEN else "  (metadata disabled)"))
        lines.append(f"miniaudio   : {HAS_MINIAUDIO}")
        lines.append(f"executable  : {sys.executable}")
        lines.append(f"cwd         : {os.getcwd()}")
        lines.append("")
        lines.append("--- Engines (open-source) ---")
        lines.append("miniaudio   : MP3 / WAV / FLAC / OGG")
        lines.append(f"FFmpeg      : {probe_ffmpeg() or 'MISSING  (put ffmpeg.exe next to player)'}")
        lines.append(f"libopenmpt  : {probe_openmpt() or 'MISSING  (put openmpt123.exe for MOD/XM/IT/S3M/MPTM)'}")
        lines.append(f"FluidSynth  : {probe_fluidsynth() or 'MISSING  (put fluidsynth.exe or libfluidsynth-3.dll)'}")
        lines.append(f"soundfont   : {probe_soundfont() or 'MISSING  (put soundfont.sf2 for MIDI/RMI)'}")
        lines.append(f"furnace     : {self.furnace_available}")
        lines.append(f"asapconv    : {self.asap_available}")
        lines.append(f"zxtune      : {self.zxtune_available}")
        lines.append(f"pmd/mml     : {self.pmd_available}")
        lines.append(f"engine mode : {self.engine_mode}")
        lines.append(f"current     : {backend}")
        lines.append("")
        lines.append("--- Data Files ---")
        lines.append(f"app_dir        : {app_dir()}")
        lines.append(f"settings.dpj   : {SETTINGS_FILE}")
        lines.append(f"play_list.dpj  : {PLAYLIST_FILE}")
        lines.append(f"play_history   : {HISTORY_FILE}")
        lines.append(f"cache.dpj      : {CACHE_FILE}")
        lines.append(f"log dir        : {logs_dir()}")
        lines.append(f"log file       : {log_path or '-'}")
        lines.append("")
        lines.append("--- Playback ---")
        lines.append(f"current engine : {backend}")
        lines.append(f"play state     : {play_state}")
        lines.append(f"current dir    : {self.current_dir}")
        lines.append(f"current file   : {self.current_file_path}")
        lines.append(f"playlist len   : {len(self.current_playlist)}")
        lines.append(f"track index    : {self.current_track_index}")
        lines.append(f"loop mode      : {self.loop_mode_names[self.loop_mode]}")
        lines.append(f"volume         : {self.volume_text.value()}")
        lines.append(f"output device  : {self._main_output_device_label()}")
        lines.append(f"  actual       : {self._device_label(self.audio_engine.device_name)}")
        lines.append(f"output 2       : {self._device_label(self.output_device_2)}")
        lines.append(f"output 3       : {self._device_label(self.output_device_3)}")
        lines.append(f"output format  : {self.out_rate} Hz / {self.out_bits} bit / {self.out_layout}")
        lines.append(f"engine         : {'rust (cpal)' if HAS_RUST_AUDIO else 'miniaudio'}"
                     f"{' / active: ' + str(self.audio_engine.current_name) if self.audio_engine.current_name else ''}")
        lines.append(f"skip list      : {len(self.skip_paths)}")
        lines.append("")
        lines.append("--- Audio Level ---")
        lines.append(f"show audio lvl : {self.show_audio_level}")
        lines.append(f"level source   : {self.audio_level_source}")
        lines.append(f"level mode     : {self.audio_level_mode}")
        lines.append("")
        lines.append("--- Settings Snapshot ---")
        lines.append(f"theme          : {theme_name}")
        lines.append(f"time format    : {self.time_format}")
        lines.append(f"window mode    : {window_names.get(self.window_mode, self.window_mode)}")
        lines.append(f"background     : {self.background_mode}")
        lines.append(f"aero opacity   : {getattr(self, 'aero_opacity', 40)}%")
        lines.append(f"custom bg      : {yesno(custom_ok)}")
        if custom_ok:
            lines.append(f"custom bg path : {self.custom_background_path}")
        lines.append(f"always on top  : {self.is_always_on_top}")
        lines.append(f"screensaver ok : {getattr(self, 'allow_screensaver', False)}")
        lines.append(f"show duration  : {self.show_duration}")
        lines.append(f"show meta      : {self.show_track_meta}")
        lines.append(f"show cover art : {self.show_cover_art}")
        lines.append(f"show play cnt  : {self.show_play_counts}")
        lines.append(f"log enabled    : {core_mod.LOG_ENABLED}")
        # core.log() writes every level; the old line printed a stored number that
        # nothing ever compared against, which looked like a working filter.
        lines.append("log levels     : DEBUG..ERROR (no filter)")
        lines.append("")
        lines.append("--- Session ---")
        lines.append(f"sources       : {len(self.source_paths)}")
        lines.append(f"favorites     : {len(self.favorites)} lists")
        lines.append(f"history       : {len(self.history_paths)} entries")
        lines.append(f"play_counts   : {len(self.play_counts)} entries")
        lines.append(f"cache dirs    : {len(self.folder_cache)}")
        return "\n".join(lines)

    def cycle_background_mode(self):
        has_img = bool(self._resolved_custom_bg() or os.path.isfile(resource_path("background.png")))
        order = ["transparent", "aero", "solid", "image"] if has_img else ["transparent", "aero", "solid"]
        cur = self.background_mode if self.background_mode in order else "aero"
        self.background_mode = order[(order.index(cur) + 1) % len(order)]
        self.apply_theme()
        self._save_settings()
        self.track_status.setText(f"Background: {self.background_mode}")

    def _aero_overlay_alpha(self):
        op = max(0, min(100, int(getattr(self, "aero_opacity", 40))))
        return max(16, min(220, int(round(16 + op * 2.04))))

    def cycle_aero_opacity(self):
        cur = int(getattr(self, "aero_opacity", 40))
        nxt = cur + 10
        if nxt > 100:
            nxt = 0
        self.aero_opacity = nxt
        self.apply_theme()
        self._save_settings()
        self.track_status.setText(f"Aero opacity {self.aero_opacity}%")

    def _portable_custom_bg_path(self):
        return os.path.join(BACKGROUND_DIR, CUSTOM_BACKGROUND_FILENAME)

    def _resolved_custom_bg(self):
        """Always prefer data/backgrounds/custom_background.png (survives move/rename)."""
        portable = self._portable_custom_bg_path()
        if os.path.isfile(portable):
            return portable
        stored = getattr(self, "custom_background_path", "") or ""
        if stored and stored != CUSTOM_BACKGROUND_FILENAME and os.path.isfile(stored):
            return stored
        return ""

    def _remove_custom_bg_file(self):
        """Clear + Reset both call this: delete portable file, forget settings path."""
        _p = self._portable_custom_bg_path()
        try:
            if os.path.isfile(_p):
                os.remove(_p)
        except Exception as e:
            log(f"[BG] remove failed: {e}", 30)
        self.custom_background_path = ""

    def pick_background_image(self):
        src, _ = QFileDialog.getOpenFileName(
            self, "Select Background Image (PNG only, <= 5MB)", "", "PNG Image (*.png)")
        if not src:
            return

        if os.path.splitext(src)[1].lower() != ".png":
            QMessageBox.warning(self, "Cannot Use This Image", "Only PNG files are accepted")
            return

        try:
            src_size = os.path.getsize(src)
        except OSError as e:
            QMessageBox.warning(self, "Cannot Use This Image", f"Cannot read file: {e}")
            return
        if src_size > BG_MAX_BYTES:
            QMessageBox.warning(self, "Cannot Use This Image", "PNG file exceeds 5MB")
            return

        reader = QImageReader(src)
        reader.setAutoTransform(True)
        if not reader.canRead():
            QMessageBox.warning(self, "Cannot Use This Image", "Not a valid PNG image")
            return
        size = reader.size()
        if not size.isValid() or size.width() <= 0 or size.height() <= 0:
            QMessageBox.warning(self, "Cannot Use This Image", "Not a valid PNG image")
            return

        try:
            os.makedirs(BACKGROUND_DIR, exist_ok=True)
        except OSError as e:
            QMessageBox.warning(self, "Cannot Use This Image", f"Cannot create directory: {e}")
            return

        dst = os.path.join(BACKGROUND_DIR, CUSTOM_BACKGROUND_FILENAME)
        tmp = dst + ".tmp"
        try:
            if os.path.exists(tmp):
                os.remove(tmp)
        except OSError:
            pass

        w, h = size.width(), size.height()
        need_resize = (w > BG_MAX_DIM) or (h > BG_MAX_DIM)

        if need_resize:
            img = reader.read()
            if img.isNull():
                QMessageBox.warning(self, "Cannot Use This Image", "PNG decode failed")
                return
            if w >= h:
                new_w, new_h = BG_MAX_DIM, max(1, int(round(h * BG_MAX_DIM / w)))
            else:
                new_h, new_w = BG_MAX_DIM, max(1, int(round(w * BG_MAX_DIM / h)))
            img = img.scaled(new_w, new_h,
                             Qt.AspectRatioMode.KeepAspectRatio,
                             Qt.TransformationMode.SmoothTransformation)
            if not img.save(tmp, "PNG"):
                QMessageBox.warning(self, "Cannot Use This Image", "PNG save failed")
                return
        else:
            try:
                shutil.copyfile(src, tmp)
            except Exception as e:
                QMessageBox.warning(self, "Cannot Use This Image", f"Copy failed: {e}")
                return

        try:
            final_size = os.path.getsize(tmp)
        except OSError:
            final_size = -1
        if final_size < 0 or final_size > BG_MAX_BYTES:
            try:
                os.remove(tmp)
            except OSError:
                pass
            QMessageBox.warning(self, "Cannot Use This Image", "PNG file exceeds 5MB")
            return

        try:
            os.replace(tmp, dst)
        except OSError as e:
            try:
                os.remove(tmp)
            except OSError:
                pass
            QMessageBox.warning(self, "Cannot Use This Image", f"Replace failed: {e}")
            return

        # save the filename only (not an absolute path) so settings stay portable
        self.custom_background_path = CUSTOM_BACKGROUND_FILENAME
        if self.background_mode != "image":
            self.background_mode = "image"
        self.apply_background_image()
        self.update()
        self._save_settings()
        self.track_status.setText(
            f"Background: {os.path.basename(src)} ({final_size/1024:.0f} KB"
            + (", resized" if need_resize else "") + ")")
        log(f"[BG] set custom background: {src} -> {dst} "
            f"({final_size} bytes, resized={need_resize})", 20)

    def clear_background_image(self):
        if not self._resolved_custom_bg():
            QMessageBox.information(self, "Info", "No custom background image is set")
            return
        reply = QMessageBox.question(
            self, "Confirm", "Clear the custom background image?",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No)
        if reply != QMessageBox.StandardButton.Yes:
            return

        self._remove_custom_bg_file()
        self.apply_background_image()
        self.update()
        self._save_settings()
        self.track_status.setText("Custom background cleared")
        log("[BG] custom background cleared", 20)

    def toggle_audio_level_mode(self):
        self.audio_level_mode = "volume" if self.audio_level_mode == "all" else "all"
        self.text_eq.set_mode(self.audio_level_mode)
        self._save_settings()


    def toggle_log_enabled(self):
        core_mod.LOG_ENABLED = not core_mod.LOG_ENABLED
        if core_mod.LOG_ENABLED:
            if core_mod.LOG_FILE is None:
                init_log()
        else:
            close_log()
        self._save_settings()

    def toggle_audio_level_source(self):
        if self.audio_level_source == "file":
            if _ensure_sd() is None:
                self.track_status.setText("sounddevice not installed")
                return
            self.audio_level_source = "system"
            self.start_system_audio_capture()
        else:
            self.audio_level_source = "file"
            self.stop_system_audio_capture()
        self._save_settings()
    def start_system_audio_capture(self):
        sd = _ensure_sd()
        if sd is None:
            return
        try:
            devices = sd.query_devices()
            loopback_device = None
            for i, dev in enumerate(devices):
                if dev['max_input_channels'] > 0 and (
                    'loopback' in dev['name'].lower() or
                    '立體聲混音' in dev['name'] or
                    'Stereo Mix' in dev['name']
                ):
                    loopback_device = i
                    break
            if loopback_device is None:
                loopback_device = sd.default.device[0]
            self.sd_stream = sd.InputStream(
                device=loopback_device, channels=2, samplerate=44100, blocksize=2048,
                callback=self._system_audio_callback, dtype='float32', latency='low')
            self.sd_stream.start()
            log("[SystemAudio] Capture started", 20)
        except Exception as e:
            log(f"[SystemAudio] Failed: {e}", 40)
            self.audio_level_source = "file"
            self._save_settings()

    def stop_system_audio_capture(self):
        if self.sd_stream is not None:
            try:
                self.sd_stream.stop()
                self.sd_stream.close()
            except Exception:
                pass
            self.sd_stream = None

    def _system_audio_callback(self, indata, frames, time, status):
        with getattr(self, "_system_audio_lock", threading.Lock()):
            self._system_audio_data = indata.copy()

    def _calculate_system_spectrum(self):
        np = _ensure_numpy()
        with getattr(self, "_system_audio_lock", threading.Lock()):
            data = None if self._system_audio_data is None else self._system_audio_data.copy()
        if np is None or data is None:
            return (0.0, 0.0, 0.0, 0.0)
        try:
            if data.shape[0] == 0:
                return (0.0, 0.0, 0.0, 0.0)
            if data.ndim > 1 and data.shape[1] > 1:
                mono = np.mean(data, axis=1)
            else:
                mono = data.flatten()
            fft_size = len(mono)
            if fft_size < 2048:
                return (0.0, 0.0, 0.0, 0.0)
            fft_result = np.fft.rfft(mono)
            amp = np.abs(fft_result)[:fft_size // 2]
            sample_rate = 44100
            freq_res = sample_rate / fft_size
            low_end = int(20 / freq_res)
            mid_end = int(4000 / freq_res)
            high_end = len(amp)

            def safe_avg(start, end):
                if start >= end:
                    return 0.0
                return float(np.mean(amp[start:end]))

            bass_val = safe_avg(low_end, mid_end // 4) if low_end < mid_end // 4 else 0.0
            mid_val = safe_avg(mid_end // 4, mid_end) if mid_end // 4 < mid_end else 0.0
            treble_val = safe_avg(mid_end, high_end) if mid_end < high_end else 0.0
            vol_val = float(np.sqrt(np.mean(mono ** 2)))
            scale = 0.5
            return (min(1.0, bass_val / scale),
                    min(1.0, mid_val / scale),
                    min(1.0, treble_val / scale),
                    min(1.0, vol_val * 2))
        except Exception as e:
            log(f"[SystemAudio] Spectrum error: {e}", 30)
            return (0.0, 0.0, 0.0, 0.0)

    def toggle_audio_level_display(self):
        if self.window_mode == 2:
            return
        self.show_audio_level = not self.show_audio_level
        self.audio_level_frame.setVisible(self.show_audio_level)
        self._save_settings()

    def cycle_theme(self):
        themes = self.all_themes()
        self.current_theme_index = (self.current_theme_index + 1) % len(themes)
        self.bg_color = themes[self.current_theme_index][1]
        self.accent_color = themes[self.current_theme_index][2]
        self.apply_theme()
        self._save_settings()
        if self.show_settings:
            self.update_settings_list()

    def _available_skins(self):
        try:
            from UI import GrooveUI
            return GrooveUI.list_skins()
        except Exception:
            return []

    def _open_ui_style_choices(self):
        rows = [("Classic", "classic")]
        for name, _path in self._available_skins():
            rows.append((name, f"skin:{name}"))
        current = "classic" if self.ui_style != "groove" else f"skin:{self.skin_name}"
        self._open_choice("UI Style", "ui_style", rows, current)


    def switch_ui_style(self, new_style, new_skin=None, keep_settings=False):
        """Apply a UI choice; returns True when the window is being reopened."""
        new_skin = new_skin or self.skin_name
        if new_style not in ("classic", "groove"):
            return False
        if new_style == "groove":
            try:
                from UI import GrooveUI
                ok = GrooveUI.available(name=new_skin)
            except Exception:
                ok = False
            if not ok:
                self.track_status.setText(f"{new_skin}_UI.zip not found")
                log(f"[UI] skin missing: {new_skin}", 30)
                return False
        if new_style == self.ui_style and new_skin == self.skin_name:
            return False
        self.ui_style = new_style
        self.skin_name = new_skin
        self._save_settings()
        self._save_all_data()
        geometry = self.geometry()
        fullscreen = self.isFullScreen()
        log(f"[UI] switching to {new_style} / {new_skin}: reopen window", 20)
        QTimer.singleShot(
            0, lambda: self._reopen_with_style(geometry, fullscreen, keep_settings))
        return True

    def cycle_ui_style(self):
        """Cycle Classic -> every UI/*_UI.zip -> Classic."""
        skins = [name for name, _path in self._available_skins()]
        order = ["Classic"] + skins
        current = "Classic" if self.ui_style != "groove" else self.skin_name
        if current not in order:
            current = "Classic"
        nxt = order[(order.index(current) + 1) % len(order)]
        if nxt == "Classic":
            self.switch_ui_style("classic", self.skin_name)
        else:
            self.switch_ui_style("groove", nxt)

    def toggle_ui_style(self):
        self.cycle_ui_style()

    def _reopen_with_style(self, geometry, fullscreen, open_settings=False):
        import main as main_module
        new = main_module.MusicRoom()
        main_module._WINDOWS.append(new)
        if geometry is not None and not fullscreen:
            new.move(geometry.topLeft())
        new.show()
        QTimer.singleShot(0, new._apply_aero_blur)
        if fullscreen:
            QTimer.singleShot(0, new.set_fullscreen_mode)
        if open_settings:
            QTimer.singleShot(0, new.toggle_settings_page)
        hub = getattr(main_module, "_HUB", None)
        if hub is not None:
            hub.win = new
        self.close()

    def _set_keep_awake(self, playing: bool):
        # N = block screensaver while a track is playing (old behavior).
        if playing and not getattr(self, "allow_screensaver", False):
            prevent_sleep(True)
        else:
            prevent_sleep(False)

    def _set_topmost(self, enabled: bool):
        """Change WS_EX_TOPMOST without setWindowFlag (which hides/re-shows
        the window and drops it behind everything on Windows)."""
        self.is_always_on_top = bool(enabled)
        if sys.platform == "win32":
            try:
                import ctypes
                HWND_TOPMOST = ctypes.c_void_p(-1)
                HWND_NOTOPMOST = ctypes.c_void_p(-2)
                SWP_NOSIZE, SWP_NOMOVE, SWP_NOACTIVATE = 0x0001, 0x0002, 0x0010
                user32 = ctypes.windll.user32
                user32.SetWindowPos.argtypes = [
                    ctypes.c_void_p, ctypes.c_void_p,
                    ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
                    ctypes.c_uint]
                user32.SetWindowPos.restype = ctypes.c_bool
                user32.SetWindowPos(
                    ctypes.c_void_p(int(self.winId())),
                    HWND_TOPMOST if enabled else HWND_NOTOPMOST,
                    0, 0, 0, 0, SWP_NOSIZE | SWP_NOMOVE | SWP_NOACTIVATE)
                return
            except Exception as exc:
                log(f"[UI] topmost: {exc}", 30)
        self.setWindowFlag(Qt.WindowType.WindowStaysOnTopHint, bool(enabled))
        self.show()

    def toggle_always_on_top(self):
        self._set_topmost(not self.is_always_on_top)
        self._save_settings()

    def toggle_show_play_counts(self):
        self.show_play_counts = not self.show_play_counts
        self._save_settings()
        if self.current_dir == "MOST_PLAYED":
            self.show_most_played_list()

    def apply_theme(self):
        if self.ui_style == "groove":
            from UI import GrooveUI
            c = self.accent_color
            GrooveUI.apply_theme(self)
            if hasattr(self, "text_eq"):
                self.text_eq.set_accent_color(c)
            if hasattr(self, "progress_text"):
                self.progress_text.set_accent_color(c)
            if hasattr(self, "volume_text"):
                self.volume_text.set_accent_color(c)
            if hasattr(self, "min_btn"):
                for btn in (self.min_btn, self.close_btn):
                    # the Groove stylesheet owns these; an inline colour here
                    # would use the theme accent and vanish on light themes
                    btn.setStyleSheet("")
            if self.drag_frame is not None:
                self.drag_frame.set_accent_color(c)
            self.apply_background_image()
            self._style_bios()
            return
        bg = self.bg_color
        c = self.accent_color
        font_family = self.dos_font.family()
        if self.background_mode == "aero":
            win_bg = "transparent"
            list_bg = f"rgba(0, 0, 0, {max(20, self._aero_overlay_alpha() - 16)})"
        elif self.background_mode == "image":
            win_bg = "transparent"
            list_bg = "transparent"
        elif self.background_mode == "transparent":
            # See-through. An opaque theme color here paints every QWidget solid.
            win_bg = "transparent"
            list_bg = "transparent"
        else:
            win_bg = bg
            list_bg = "transparent"
        pt = UI_FONT_PT
        style = f"""
            QMainWindow {{ background-color: {win_bg}; }}
            QWidget {{ background-color: {win_bg}; color: {c}; font-family: '{font_family}', monospace; font-size: {pt}pt; font-weight: bold; }}
            QFrame {{ border: 2px solid {c}; padding: 4px; background-color: {list_bg}; }}
            QListWidget {{ border: 2px solid {c}; background-color: {list_bg}; color: {c}; outline: none; font-size: {pt}pt; }}
            QListWidget::item:selected {{ background-color: {c}; color: {bg}; }}
            QSlider::groove:horizontal {{ border: 1px solid {c}; height: 6px; background: transparent; }}
            QSlider::handle:horizontal {{ background: {c}; border: 1px solid {c}; width: 10px; margin: -4px 0; }}
            QLineEdit {{ background-color: {list_bg}; color: {c}; border: 1px solid {c}; padding: 2px; font-family: '{font_family}', monospace; font-size: {pt}pt; font-weight: bold; }}
            QLabel {{ background-color: transparent; font-size: {pt}pt; }}
            QPushButton {{ font-size: {pt}pt; }}
        """
        self.setStyleSheet(style)
        if hasattr(self, 'text_eq'):
            self.text_eq.set_accent_color(c)
        if hasattr(self, 'progress_text'):
            self.progress_text.set_accent_color(c)
        if hasattr(self, 'volume_text'):
            self.volume_text.set_accent_color(c)
        self.apply_background_image()
        if hasattr(self, 'min_btn'):
            for btn in (self.min_btn, self.close_btn):
                btn.setStyleSheet(f"color: {c}; background: transparent; border: 1px solid {c};")
        if self.drag_frame is not None:
            self.drag_frame.set_accent_color(c)
        self._style_bios()

    # ================== TRACK MODEL ==================
    # UI-only: hide emoji in song titles. Real filenames / cache keys stay unchanged.
    _EMOJI_RE = re.compile(
        "["
        "\U0001F1E6-\U0001F1FF"
        "\U0001F300-\U0001F5FF"
        "\U0001F600-\U0001F64F"
        "\U0001F680-\U0001F6FF"
        "\U0001F700-\U0001FAFF"
        "\U00002600-\U000026FF"
        "\U00002700-\U000027BF"
        "\U00002300-\U000023FF"
        "\U00002B50\U00002B55"
        "\U0000FE0F\U0000200D\U000020E3"
        "]+"
    )

    @staticmethod
    def _mask_emoji_for_ui(text):
        if not text:
            return text
        out = MusicRoom._EMOJI_RE.sub("☒", text)
        while "☒☒" in out:
            out = out.replace("☒☒", "☒")
        return out

    @staticmethod
    def get_display_name(path):
        if path.startswith("http://") or path.startswith("https://"):
            name = path.rstrip('/').split('/')[-1]
            return name if name else path
        return os.path.basename(path)

    def make_track_key(self, track):
        if not isinstance(track, dict):
            return str(track)
        if track.get("cue_path"):
            return f"{track['cue_path']}#{track.get('cue_track_number', 0)}"
        return os.path.normcase(os.path.normpath(track.get("path", "")))

    def _track_from_path(self, path, cue_info=None):
        return {
            "path": path,
            "cue_path": cue_info.get("cue_path") if cue_info else None,
            "cue_track_number": cue_info.get("number") if cue_info else None,
            "cue_title": cue_info.get("title") if cue_info else None,
            "cue_performer": cue_info.get("performer") if cue_info else None,
            "start_ms": cue_info.get("index01", 0) if cue_info else 0,
            "end_ms": cue_info.get("end_ms") if cue_info else None,
        }

    def format_track_display(self, track):
        path = track.get("path", "")
        if track.get("cue_path"):
            title = track.get("cue_title") or f"Track {track.get('cue_track_number', 0)}"
            performer = track.get("cue_performer") or ""
            base = f"{title}"
            if performer:
                base = f"{performer} - {title}"
            return self._mask_emoji_for_ui(base)
        name = self.get_display_name(path)
        if not path.startswith("http"):
            name = name.lower()
        return self._mask_emoji_for_ui(name)

    def read_metadata(self, track):
        return core_read_metadata(track)

    # ================== KEYS ==================
    def keyPressEvent(self, event: QKeyEvent):
        key = event.key()
        if self.show_settings and self._settings_key(key):
            return
        if key == Qt.Key.Key_Backspace:
            if self.search_input.hasFocus():
                self.search_input.keyPressEvent(event)
                return
            self.go_back()
            return
        if key in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
            if self.search_input.hasFocus():
                self.search_input.keyPressEvent(event)
                return
            item = self.file_list.currentItem()
            if item:
                self.handle_selection(item)
        elif key == Qt.Key.Key_F1:
            self.toggle_pause()
        elif key == Qt.Key.Key_F2:
            self.adjust_volume(-1)
        elif key == Qt.Key.Key_F3:
            self.adjust_volume(1)
        elif key == Qt.Key.Key_F4:
            if self.window_mode != 2:
                self.toggle_left_visibility()
        elif key == Qt.Key.Key_F5:
            self.loop_mode = (self.loop_mode + 1) % 4
            self.loop_label.setText(f"Loop: {self.loop_mode_names[self.loop_mode]}")
            self._save_settings()
        elif key == Qt.Key.Key_F6:
            self.cycle_window_mode()
        elif key == Qt.Key.Key_F7:
            if self.window_mode not in (2, 3):
                self.toggle_settings_page()
        elif key == Qt.Key.Key_F8:
            if self.window_mode == 2:
                return
            if self.search_input.hasFocus():
                self.search_input.clearFocus()
                self.file_list.setFocus()
            else:
                if self.show_settings:
                    self.toggle_settings_page()
                self.search_input.setFocus()
                self.search_input.selectAll()
        elif key == Qt.Key.Key_F9:
            if self.search_input.hasFocus():
                self.search_input.clearFocus()
                self.file_list.setFocus()
            self.handle_f9()
        elif key == Qt.Key.Key_F10:
            self.start_duration_scan()
        elif key == Qt.Key.Key_F11:
            self.toggle_skip_selected()
        elif key == Qt.Key.Key_Escape:
            self.reset_player()
        elif key == Qt.Key.Key_Left:
            self.seek_relative(-1000)
        elif key == Qt.Key.Key_Right:
            self.seek_relative(1000)
        else:
            if self.search_input.hasFocus():
                self.search_input.keyPressEvent(event)
            else:
                super().keyPressEvent(event)

    def handle_f9(self):
        item = self.file_list.currentItem()
        if not item:
            return
        track = item.data(Qt.ItemDataRole.UserRole)
        if not isinstance(track, dict):
            return
        target = track.get("path")
        if not target:
            return
        if not target.startswith("http") and not os.path.isfile(target):
            return
        if self.current_dir and self.current_dir.startswith("FAVORITES:"):
            lid = self.current_dir.split(":")[1]
            if lid in self.favorites and target in self.favorites[lid]:
                reply = QMessageBox.question(self, "Confirm deletion",
                    "Remove this track from the favorites list?",
                    QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                    QMessageBox.StandardButton.No)
                if reply == QMessageBox.StandardButton.Yes:
                    self.favorites[lid].remove(target)
                    self._save_playlist()
                    self.track_status.setText(f"Removed from {lid}")
                    self.show_favorites_list(lid)
            else:
                self.track_status.setText("Not in this list")
        else:
            num, ok = QInputDialog.getInt(self, "Favorites", "Enter favorites list number (0-512):", 1, 0, 512, 1)
            if not ok:
                return
            list_id = f"{num:03d}"
            if list_id not in self.favorites:
                self.favorites[list_id] = []
            if target not in self.favorites[list_id]:
                self.favorites[list_id].append(target)
                self._save_playlist()
                self.track_status.setText(f"Added to {list_id}")
            else:
                self.track_status.setText(f"Already in {list_id}")

    def toggle_left_visibility(self):
        if self.ui_style == "groove":
            from UI import GrooveUI
            GrooveUI.toggle_nav(self)
            return
        self.left_visible = not self.left_visible
        if self.left_visible:
            self.left_stack.setVisible(True)
            self.browser_label.setVisible(True)
            self.left_frame.setStyleSheet("")
            self.file_list.setFocus()
        else:
            self.left_stack.setVisible(False)
            self.browser_label.setVisible(False)
            self.left_frame.setStyleSheet("background: transparent; border: none;")
            self.setFocus()

    def toggle_settings_page(self):
        if self.ui_style == "groove":
            from UI import GrooveUI
            GrooveUI.toggle_settings(self)
            return
        if self.show_settings:
            self._close_bios_editor()
            if getattr(self, "bios_root", None) is not None:
                self.bios_root.hide()
            self.left_stack.setCurrentIndex(0)
            self.show_settings = False
            self.file_list.setFocus()
        else:
            if self.window_mode in (2, 3):
                return
            if self.search_input.hasFocus():
                self.search_input.clearFocus()
            self.show_settings = True
            self._place_bios()
            self.bios_root.show()
            self.bios_root.raise_()
            self.update_settings_list()
            self.settings_list.setFocus()
            self.settings_list.setCurrentRow(0)

    def do_search(self):
        keyword = self.search_input.text().strip().lower()
        if not keyword:
            for idx in range(self.file_list.count()):
                self.file_list.item(idx).setHidden(False)
        else:
            for idx in range(self.file_list.count()):
                item = self.file_list.item(idx)
                txt = item.text().lower()
                item.setHidden(keyword not in txt)
        self.search_input.setFocus()

    def reset_player(self):
        self.stop_current_engine()
        self._set_keep_awake(False)
        self.current_file_path = None
        self.current_track_info = None
        self.spectrum_source_path = None
        self.loop_mode = 0
        self.loop_label.setText("Loop: OFF")
        self.track_title.setText("------------------------")
        self.meta_label.setText("Artist: -   Album: -   Track#: -")
        self.track_status.setText("Stopped")
        self.progress_text.setValue(0)
        self.cover_label.clear()
        self.cover_label.setVisible(False)
        if self.show_settings:
            self.toggle_settings_page()
        self.search_input.clear()
        for idx in range(self.file_list.count()):
            self.file_list.item(idx).setHidden(False)
        if self.search_input.hasFocus():
            self.search_input.clearFocus()
        if self.window_mode != 0:
            self.window_mode = 0
            self.set_normal_mode()
        else:
            self.show_source_list()
            self.set_normal_mode()
        self.file_list.setFocus()
        self.current_theme_index = 0
        self.bg_color = self.THEMES[0][1]
        self.accent_color = self.THEMES[0][2]
        self.apply_theme()
        self._save_settings()

    def cycle_window_mode(self):
        if self.ui_style == "groove":
            # Mini and Bar are classic-layout modes; groove keeps two sizes.
            self.window_mode = 1 if self.window_mode == 0 else 0
            if self.window_mode == 0:
                self.set_normal_mode()
            else:
                self.set_fullscreen_mode()
            self._save_settings()
            return
        self.window_mode = (self.window_mode + 1) % 4
        if self.window_mode == 0:
            self.set_normal_mode()
        elif self.window_mode == 1:
            self.set_fullscreen_mode()
        elif self.window_mode == 2:
            self.set_mini_mode()
        else:
            self.set_bar_mode()
        self._save_settings()

    def set_normal_mode(self):
        if self.ui_style == "groove":
            if self.isFullScreen():
                self.showNormal()
            skin = getattr(self, "groove_skin", None)
            if skin is not None and getattr(skin, "resizable", False):
                self.setMinimumSize(*getattr(skin, "min_size", (560, 420)))
                self.setMaximumSize(QWIDGETSIZE_MAX, QWIDGETSIZE_MAX)
                self.resize(skin.width, skin.height)
            elif skin is not None:
                self.setFixedSize(skin.width, skin.height)
            else:
                self.setFixedSize(900, 600)
            self.window_mode = 0
            self.mini_keys_label.setVisible(False)
            if hasattr(self, "groove_rail"):
                self.groove_rail.setVisible(True)
            self.file_list.setFocus()
            self.update_now_playing_marker()
            return
        if self.isFullScreen():
            self.showNormal()
        self.setFixedSize(900, 600)
        self.left_frame.setMinimumWidth(500)
        self.right_frame.setMaximumWidth(360)
        self.left_frame.setVisible(True)
        self.right_frame.setVisible(True)
        self.track_title.setVisible(True)
        self.meta_label.setVisible(self.show_track_meta)
        self.status_frame.setVisible(True)
        self.progress_text.setVisible(True)
        self.volume_text.setVisible(True)
        self.audio_level_frame.setVisible(self.show_audio_level)
        self.keys_label.setVisible(True)
        self.search_frame.setVisible(True)
        self.mini_keys_label.setVisible(False)
        self.cover_label.setVisible(self.show_cover_art and self.current_file_path is not None)
        self.setFontSize(10)
        self.apply_font_to_all()
        self.track_title.fixed_visible_chars = 40
        self.track_title.setText(self.track_title.full_text)
        self.text_eq.fix_widths(self.dos_font)
        self.progress_text.setBarLength(18)
        self.volume_text.setBarLength(17)
        if hasattr(self, 'right_stretch_item') and self.right_stretch_item:
            self.right_stretch_item.changeSize(0, 0, QSizePolicy.Policy.Minimum, QSizePolicy.Policy.Expanding)
        if not self.left_visible:
            self.toggle_left_visibility()
        if self.show_settings:
            self.toggle_settings_page()
        self.file_list.setFocus()
        self.load_cover_art(self.current_file_path)
        self.update_now_playing_marker()

    def set_fullscreen_mode(self):
        if self.ui_style == "groove":
            self.window_mode = 1
            self.showFullScreen()
            self.mini_keys_label.setVisible(False)
            self.file_list.setFocus()
            self.update_now_playing_marker()
            return
        self.left_frame.setMinimumWidth(0)
        self.right_frame.setMaximumWidth(QWIDGETSIZE_MAX)
        self.left_frame.setVisible(True)
        self.right_frame.setVisible(True)
        self.track_title.setVisible(True)
        self.meta_label.setVisible(self.show_track_meta)
        self.status_frame.setVisible(True)
        self.progress_text.setVisible(True)
        self.volume_text.setVisible(True)
        self.audio_level_frame.setVisible(self.show_audio_level)
        self.keys_label.setVisible(True)
        self.search_frame.setVisible(True)
        self.mini_keys_label.setVisible(False)
        self.cover_label.setVisible(self.show_cover_art and self.current_file_path is not None)
        self.setFontSize(12)
        self.apply_font_to_all()
        self.track_title.fixed_visible_chars = 60
        self.track_title.setText(self.track_title.full_text)
        self.text_eq.fix_widths(self.dos_font)
        self.progress_text.setBarLength(50)
        self.volume_text.setBarLength(50)
        if hasattr(self, 'right_stretch_item') and self.right_stretch_item:
            self.right_stretch_item.changeSize(0, 0, QSizePolicy.Policy.Minimum, QSizePolicy.Policy.Expanding)
        if not self.left_visible:
            self.toggle_left_visibility()
        if self.show_settings:
            self.toggle_settings_page()
        self.showFullScreen()
        self.update_now_playing_marker()

    def set_mini_mode(self):
        if self.ui_style == "groove":
            return
        if self.isFullScreen():
            self.showNormal()
        self.left_frame.setMinimumWidth(0)
        self.right_frame.setMaximumWidth(QWIDGETSIZE_MAX)
        self.audio_level_frame.setVisible(False)
        if self.show_settings:
            self.toggle_settings_page()
        self.left_frame.setVisible(False)
        self.right_frame.setVisible(True)
        self.track_title.setVisible(True)
        self.meta_label.setVisible(False)
        self.status_frame.setVisible(True)
        self.progress_text.setVisible(True)
        self.volume_text.setVisible(True)
        self.keys_label.setVisible(False)
        self.search_frame.setVisible(False)
        self.mini_keys_label.setVisible(True)
        self.cover_label.setVisible(False)
        self.setFixedSize(380, 230)
        self.setFontSize(9)
        self.apply_font_to_all()
        self.track_title.fixed_visible_chars = 25
        self.track_title.setText(self.track_title.full_text)
        self.text_eq.fix_widths(self.dos_font)
        self.progress_text.setBarLength(18)
        self.volume_text.setBarLength(18)
        if hasattr(self, 'right_stretch_item') and self.right_stretch_item:
            self.right_stretch_item.changeSize(0, 0, QSizePolicy.Policy.Minimum, QSizePolicy.Policy.Expanding)
        self.setFocus()

    def set_bar_mode(self):
        if self.ui_style == "groove":
            return
        if self.isFullScreen():
            self.showNormal()
        self.left_frame.setMinimumWidth(0)
        self.right_frame.setMaximumWidth(QWIDGETSIZE_MAX)
        self.audio_level_frame.setVisible(False)
        if self.show_settings:
            self.toggle_settings_page()
        self.left_frame.setVisible(False)
        self.right_frame.setVisible(True)
        self.track_title.setVisible(True)
        self.meta_label.setVisible(False)
        self.status_frame.setVisible(True)
        self.progress_text.setVisible(True)
        self.volume_text.setVisible(True)
        self.keys_label.setVisible(False)
        self.search_frame.setVisible(False)
        self.mini_keys_label.setVisible(False)
        self.cover_label.setVisible(False)
        self.audio_level_frame.setVisible(False)
        self.setFixedSize(900, 200)
        self.setFontSize(10)
        self.apply_font_to_all()
        self.track_title.fixed_visible_chars = 90
        self.track_title.setText(self.track_title.full_text)
        self.text_eq.fix_widths(self.dos_font)
        self.progress_text.setBarLength(80)
        self.volume_text.setBarLength(75)
        if hasattr(self, 'right_stretch_item') and self.right_stretch_item:
            self.right_stretch_item.changeSize(0, 0, QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
            self.right_stretch_item.setSpacing(0)
        self.setFocus()

    def setFontSize(self, size=None):
        self.dos_font.setPointSize(UI_FONT_PT)

    def apply_font_to_all(self):
        for widget in self.findChildren(QLabel):
            widget.setFont(self.dos_font)
        self.file_list.setFont(self.dos_font)
        self.search_input.setFont(self.dos_font)
        for lbl in self.text_eq.labels:
            lbl.setFont(self.dos_font)
        self.text_eq.fix_widths(self.dos_font)
        if hasattr(self, 'progress_text'):
            self.progress_text.setFont(self.dos_font)
        if hasattr(self, 'volume_text'):
            self.volume_text.setFont(self.dos_font)
        if hasattr(self, 'meta_label'):
            self.meta_label.setFont(self.dos_font)

    # ================== COVER ==================
    def load_cover_art(self, filepath):
        if not self.show_cover_art or not filepath or filepath.startswith("http"):
            self.cover_label.clear()
            self.cover_label.setVisible(False)
            return
        folder = os.path.dirname(filepath)
        candidates = ["cover.jpg", "cover.png", "folder.jpg", "folder.png", "front.jpg", "front.png"]
        pixmap = None
        for name in candidates:
            cover_path = os.path.join(folder, name)
            if os.path.isfile(cover_path):
                pixmap = QPixmap(cover_path)
                break
        if pixmap and not pixmap.isNull():
            max_h = 180
            self.cover_label.setPixmap(pixmap.scaled(
                self.cover_label.width(), max_h,
                Qt.AspectRatioMode.KeepAspectRatio,
                Qt.TransformationMode.SmoothTransformation))
            self.cover_label.setVisible(self.window_mode not in (2, 3))
        else:
            self.cover_label.clear()
            self.cover_label.setVisible(False)

    # ================== ENGINE SELECT ==================

    def _get_engine_for_file(self, path):
        ext = os.path.splitext(path)[1].lower()
        if ext in (".dnm", ".ftm"):
            return "chiptune_cli" if self.furnace_available else None
        if ext in (".sid", ".vgm", ".vgz"):
            return "zxtune" if self.zxtune_available else None
        if ext in (".mml", ".mub", ".muc", ".gwi", ".m", ".m2", ".mz", ".mdx"):
            if self.pmd_available:
                return "pmd"
            # No compiler/player, but a WAV rendered beside the .M2 still plays:
            # PmdConverter.convert() falls back to it.
            if ext in (".m", ".m2", ".mz") and os.path.isfile(
                    os.path.splitext(path)[0] + ".wav"):
                return "pmd"
            return None
        # Tracker modules and MIDI have to be rendered to a WAV first. That takes
        # seconds, so it goes through ConversionThread instead of the GUI thread.
        if ext in OPENMPT_EXT:
            return "openmpt" if self.openmpt_available else None
        if ext in MIDI_EXT:
            return "fluidsynth" if self.midi_available else None
        # .mpt is OpenMPT / MultiTracker — not ASAP.
        if ext in (".sap", ".cmc", ".cm3", ".cmr", ".cms", ".dmc", ".dlt",
                   ".mpd", ".rmt", ".tmc", ".tm8", ".tm2", ".fc"):
            return "asap" if self.asap_available else None
        return "audio"

    def stop_current_engine(self):
        self._media_end_handled = True
        self._expect_stream = None
        self._cue_end_timer.stop()
        self._cue_end_ms = None
        self._drop_bg_thread("conv_thread")
        self._drop_bg_thread("_decode_thread")
        self.audio_engine.stop()

    def _drop_bg_thread(self, attr):
        th = getattr(self, attr, None)
        if th is None:
            return
        for name in ("decoded", "finished", "progress", "done"):
            sig = getattr(th, name, None)
            if sig is None:
                continue
            try:
                sig.disconnect()
            except Exception:
                pass
        if th.isRunning():
            th.requestInterruption()
            self._orphan_threads.append(th)
        setattr(self, attr, None)

    def _join_bg_threads(self, timeout_ms=3000):
        threads = list(self._orphan_threads)
        for attr in ("conv_thread", "_decode_thread", "_scan_thread"):
            th = getattr(self, attr, None)
            if th is not None and th not in threads:
                threads.append(th)
        for th in threads:
            try:
                if th.isRunning():
                    th.requestInterruption()
                    if not th.wait(timeout_ms):
                        log(f"[Close] thread still running after {timeout_ms}ms", 40)
            except Exception as e:
                log(f"[Close] thread join: {e}", 40)
        self._orphan_threads = []
    def _add_to_cache(self, original_key, wav_path):
        if original_key in self.convert_cache:
            old_wav = self.convert_cache.pop(original_key)
            if os.path.exists(old_wav):
                try:
                    os.remove(old_wav)
                except Exception:
                    pass
        self.convert_cache[original_key] = wav_path
        self._trim_convert_cache()

    def _trim_convert_cache(self):
        """Drop the oldest renders. A PMD/MOD WAV is ~440 KB per second, so a
        count-only limit of 10 could hold several hundred MB in %TEMP%."""
        while len(self.convert_cache) > self.cache_max_size:
            _, oldest = self.convert_cache.popitem(last=False)
            if os.path.exists(oldest):
                try:
                    os.remove(oldest)
                except Exception:
                    pass
        while len(self.convert_cache) > 1 and self._convert_cache_bytes() > CACHE_MAX_BYTES:
            _, oldest = self.convert_cache.popitem(last=False)
            if os.path.exists(oldest):
                try:
                    os.remove(oldest)
                except Exception:
                    pass

    def _convert_cache_bytes(self):
        total = 0
        for path in self.convert_cache.values():
            try:
                total += os.path.getsize(path)
            except OSError:
                pass
        return total

    # ================== PLAY ==================

    def open_external_files(self, paths):
        """Explorer Open-with: show that folder and play the first file."""
        paths = [p for p in (paths or []) if p and os.path.isfile(p)]
        if not paths:
            return
        if len(paths) == 1 and paths[0].lower().endswith((".m3u", ".m3u8")):
            self._open_m3u(paths[0])
            self._bring_to_front()
            return
        folder = os.path.dirname(paths[0])
        if folder and os.path.isdir(folder):
            self.show_directory(folder)
        self.play_file(self._track_from_path(paths[0]))
        self._bring_to_front()
        self.track_status.setText(f"Opened {os.path.basename(paths[0])}")

    def _open_m3u(self, path):
        self.show_m3u_list(path)
        if not self.current_playlist:
            self.track_status.setText("M3U has no playable stream or file")
            return
        self.play_file(self.current_playlist[0])

    def _bring_to_front(self):
        try:
            if self.isMinimized():
                self.showNormal()
            self.show()
            self.raise_()
            self.activateWindow()
        except Exception:
            pass
        if sys.platform == "win32":
            try:
                import ctypes
                ctypes.windll.user32.SetForegroundWindow(int(self.winId()))
            except Exception:
                pass

    def handle_ipc(self, text):
        """Second launch sends a path here. No extra window."""
        text = (text or "").strip()
        self._bring_to_front()
        paths = []
        lines = text.splitlines()
        if lines and lines[0].strip() == "PLAY":
            lines = lines[1:]
        elif lines and lines[0].strip() == "ACTIVATE":
            self.track_status.setText("Already running")
            return
        for line in lines:
            p = line.strip().strip('"')
            if p and os.path.isfile(p):
                paths.append(os.path.abspath(p))
        if paths:
            self.open_external_files(paths)

    def dragEnterEvent(self, event):
        if event.mimeData().hasUrls():
            event.acceptProposedAction()
        else:
            super().dragEnterEvent(event)

    def dropEvent(self, event):
        paths = []
        for url in event.mimeData().urls():
            local = url.toLocalFile()
            if local and os.path.isfile(local):
                paths.append(local)
        if paths:
            self.open_external_files(paths)
            event.acceptProposedAction()
        else:
            super().dropEvent(event)

    def play_file(self, track_or_path):
        if isinstance(track_or_path, dict):
            track = track_or_path
        else:
            track = self._track_from_path(track_or_path)

        path = track.get("path")
        if not path:
            self.track_status.setText("Cannot play - missing path")
            return

        if (not str(path).lower().startswith(("http://", "https://", "mms://", "rtmp://", "rtsp://"))
                and str(path).lower().endswith((".m3u", ".m3u8"))
                and os.path.isfile(path)):
            self._open_m3u(path)
            return

        if not path.startswith("http") and not path.lower().startswith(("mms://", "rtmp://", "rtsp://")) and not os.path.isfile(path):
            log(f"[Play] Missing file skipped: {path}", 30)
            self.track_status.setText(f"Missing: {self.get_display_name(path)}")
            self._mark_now_playing(None)
            if self.current_playlist and self.loop_mode in (2, 3):
                QTimer.singleShot(500, self.play_next_in_list)
            return

        engine = self._get_engine_for_file(path)
        if track.get("cue_path") and track.get("end_ms"):
            self._cue_end_ms = track.get("end_ms")
            self._cue_end_timer.start()
        else:
            self._cue_end_ms = None
            self._cue_end_timer.stop()

        cache_key = self.make_track_key(track)
        if cache_key in self.convert_cache:
            cached_wav = self.convert_cache[cache_key]
            if os.path.exists(cached_wav):
                self.stop_current_engine()
                ok = self.audio_engine.play(cached_wav, start_ms=0)
                if not ok:
                    err = self.audio_engine.last_error or "Cannot play"
                    self.track_status.setText(f"Cannot play - {err}")
                    return
                QTimer.singleShot(200, self.update_volume_to_actual)
                self.current_file_path = path
                self.current_track_info = track
                self._note_played(track)
                self._dur_verified_path = None
                self._dur_verified_ms = 0
                self.current_engine = self.audio_engine.current_name or "cached"
                self.spectrum_source_path = cached_wav
                self._update_track_display(track)
                self.track_status.setText("Playing (cached)")
                self._set_keep_awake(True)
                self.add_to_history(path)
                QTimer.singleShot(1000, lambda: self._fetch_and_cache_duration(path))
                if self.current_playlist:
                    for i, t in enumerate(self.current_playlist):
                        if self.make_track_key(t) == cache_key:
                            self.current_track_index = i
                            break
                self.load_cover_art(path)
                self.update_now_playing_marker()
                self._media_end_handled = False
                return
            else:
                del self.convert_cache[cache_key]

        self.stop_current_engine()
        cached_wavs = set(self.convert_cache.values())
        if self.temp_wav and self.temp_wav not in cached_wavs:
            try:
                os.remove(self.temp_wav)
            except Exception:
                pass
        self.temp_wav = None

        self.current_file_path = path
        self.current_track_info = track
        self._note_played(track)
        self._dur_verified_path = None
        self._dur_verified_ms = 0

        if engine is None:
            ext = os.path.splitext(path)[1].lower()
            if ext in (".sid", ".vgm", ".vgz"):
                msg = "Need zxtune123.exe next to the player for SID/VGM"
            elif ext in (".dnm", ".ftm"):
                msg = "Need furnace.exe next to the player for DNM/FTM"
            elif ext in (".sap", ".tm8", ".tm2"):
                msg = "Need asapconv.exe next to the player for SAP/TM8"
            elif ext in (".mml", ".mub", ".muc", ".gwi", ".m", ".m2", ".mz", ".mdx"):
                msg = "Need a compiler next to the player (PMD, mucom, mvc, or mml2mdx)"
            elif ext in OPENMPT_EXT:
                msg = "Need openmpt123.exe (or libopenmpt.dll) next to the player for tracker modules"
            elif ext in MIDI_EXT:
                msg = "Need a SoundFont and fluidsynth.exe (or libfluidsynth-3.dll) for MIDI"
            else:
                msg = "Cannot play - required engine missing"
            log(f"[Play] missing engine for {path}", 40)
            self.track_status.setText(msg)
            self._mark_now_playing(None)
            return

        if self.current_playlist:
            for i, t in enumerate(self.current_playlist):
                if self.make_track_key(t) == cache_key:
                    self.current_track_index = i
                    break
            else:
                self.current_track_index = -1

        log(f"[Play] {path} engine={engine} start_ms={track.get('start_ms', 0)}", 20)

        start_ms = track.get("start_ms", 0) or 0
        ext = os.path.splitext(str(path))[1].lower()
        is_url = str(path).lower().startswith(("http://", "https://", "mms://", "mmsh://", "rtmp://", "rtmps://", "rtsp://"))
        if engine == "audio" and ext in FFMPEG_EXT and not is_url:
            fname = os.path.basename(path)
            self.track_status.setText(f"Loading [{fname}]")
            self._update_track_display(track)
            self._media_end_handled = True
            self._decode_thread = FfmpegDecodeThread(path)
            self._decode_thread.decoded.connect(
                lambda wav, p=path, t=track, sm=start_ms: self._on_ffmpeg_decoded(p, t, sm, wav)
            )
            self._decode_thread.start()
            return

        if engine in ("chiptune_cli", "asap", "zxtune", "pmd", "openmpt", "fluidsynth"):
            fname = os.path.basename(path)
            self.track_status.setText(f"Loading [{fname}]")
            self._update_track_display(track)
            self.current_engine = engine
            self._media_end_handled = True
            self.conv_thread = ConversionThread(engine, path)
            self.conv_thread.finished.connect(
                lambda wav, eng=engine, p=path: self.on_conversion_finished(wav, eng, p)
            )
            self.conv_thread.start()
            return

        ok = self.audio_engine.play(path, start_ms=start_ms)
        if not ok:
            err = self.audio_engine.last_error or "unsupported format"
            log(f"[Play] failed: {err} path={path}", 40)
            self.track_status.setText(f"Cannot play - {err}")
            self._mark_now_playing(None)
            return
        self.current_engine = self.audio_engine.current_name or "audio"
        self.spectrum_source_path = path
        QTimer.singleShot(200, self.update_volume_to_actual)
        QTimer.singleShot(1000, lambda: self._fetch_and_cache_duration(path))
        self._update_track_display(track)
        self.track_status.setText("Playing")
        self._set_keep_awake(True)
        self.add_to_history(path)
        self.increment_play_count(path)
        self.load_cover_art(path)
        self.update_now_playing_marker()
        self._media_end_handled = False
        if is_url:
            self._expect_stream = path
            QTimer.singleShot(2000, lambda p=path: self._check_stream_died(p))

    def _on_ffmpeg_decoded(self, path, track, start_ms, wav):
        if self.current_file_path != path:
            if wav and os.path.isfile(wav):
                try:
                    os.remove(wav)
                except Exception:
                    pass
            return
        if not wav or not os.path.isfile(wav):
            if not probe_ffmpeg():
                msg = "Need ffmpeg.exe next to the player for M4A/AAC/WMA/OPUS"
            else:
                msg = ffmpeg_last_error() or "Cannot decode (file damaged or unsupported)"
            if msg == "cancelled":
                return
            log(f"[Play] {msg}: {path}", 40)
            self.track_status.setText(msg)
            self._mark_now_playing(None)
            return
        self._add_to_cache(self.make_track_key(track), wav)
        ok = self.audio_engine.play(wav, start_ms=start_ms or 0)
        if not ok:
            err = self.audio_engine.last_error or "Cannot play decoded wav"
            log(f"[Play] decoded wav failed: {err}", 40)
            self.track_status.setText(f"Cannot play - {err}")
            self._mark_now_playing(None)
            return
        self.current_engine = self.audio_engine.current_name or "ffmpeg"
        self.spectrum_source_path = wav
        QTimer.singleShot(200, self.update_volume_to_actual)
        QTimer.singleShot(1000, lambda p=path: self._fetch_and_cache_duration(p))
        self._update_track_display(track)
        self.track_status.setText("Playing")
        self._set_keep_awake(True)
        self.add_to_history(path)
        self.increment_play_count(path)
        self.load_cover_art(path)
        self.update_now_playing_marker()
        self._media_end_handled = False

    def _check_stream_died(self, path):
        if self._expect_stream != path or self.current_file_path != path:
            return
        self._expect_stream = None
        try:
            if self.audio_engine.is_playing() or self.audio_engine.is_paused():
                return
            curr, _total = self.audio_engine.get_time()
            if curr and curr > 800:
                return
        except Exception:
            pass
        log(f"[Play] stream ended immediately: {path}", 40)
        self.track_status.setText("Stream ended immediately (bad URL or ffmpeg)")
        self._mark_now_playing(None)

    def _update_track_display(self, track):
        path = track.get("path", "")
        if track.get("cue_path"):
            title = track.get("cue_title") or f"Track {track.get('cue_track_number', 0)}"
            performer = track.get("cue_performer") or ""
            if performer:
                shown = f"{performer} - {title}"
            else:
                shown = title
            self.track_title.setText(self._mask_emoji_for_ui(shown))
        else:
            self.track_title.setText(self._mask_emoji_for_ui(self.get_display_name(path)))
        if not self.show_track_meta or self.window_mode in (2, 3):
            self.meta_label.clear()
            self.meta_label.setVisible(False)
            return
        self.meta_label.setVisible(True)
        meta = self.read_metadata(track)
        if meta:
            artist = meta.get("artist") or "-"
            album = meta.get("album") or "-"
            tn = meta.get("tracknumber") or "-"
            self.meta_label.setText(f"Artist: {artist}   Album: {album}   Track#: {tn}")
        else:
            self.meta_label.setText("Artist: -   Album: -   Track#: -")


    def _apply_meta_visibility(self):
        show = bool(self.show_track_meta) and self.window_mode in (0, 1)
        if hasattr(self, "meta_label"):
            self.meta_label.setVisible(show)

    def _note_played(self, track):
        if not isinstance(track, dict):
            return
        key = self.make_track_key(track)
        if not key:
            return
        self._random_recent = [k for k in self._random_recent if k != key]
        self._random_recent.append(key)
        if len(self._random_recent) > 200:
            self._random_recent = self._random_recent[-200:]

    def _random_next_index(self):
        """Avoid the last 1/5 of what random already played. A 5-song list blocks only the last one."""
        playable = []
        for i, track in enumerate(self.current_playlist):
            path = self._track_path(track)
            if self._is_skipped(path):
                continue
            if path and (str(path).startswith("http") or os.path.isfile(path)):
                playable.append(i)
        if not playable:
            return None
        block = 0 if len(playable) <= 1 else min(max(1, len(playable) // 5), len(playable) - 1)
        blocked = set(self._random_recent[-block:]) if block else set()
        fresh = []
        for i in playable:
            track = self.current_playlist[i]
            key = self.make_track_key(track) if isinstance(track, dict) else self._track_path(track)
            if key not in blocked:
                fresh.append(i)
        pool = fresh or [i for i in playable if i != self.current_track_index] or playable
        return random.choice(pool)

    def _check_cue_end(self):
        if self._cue_end_ms is None:
            return
        try:
            curr_ms, _ = self.audio_engine.get_time()
            if curr_ms is not None and curr_ms >= 0 and curr_ms >= self._cue_end_ms:
                self._cue_end_timer.stop()
                self._cue_end_ms = None
                self.on_media_end()
        except Exception:
            pass

    def _fetch_and_cache_duration(self, filepath, live_ms=None):
        if not filepath or str(filepath).startswith("http"):
            return
        if not os.path.isfile(filepath):
            return
        folder = os.path.dirname(filepath) + "/"
        fname = os.path.basename(filepath)
        if live_ms is None:
            try:
                if not self.audio_engine.stream_failed():
                    _, total_ms = self.audio_engine.get_time()
                    if total_ms and total_ms > 0:
                        live_ms = int(total_ms)
            except Exception:
                live_ms = None
        probed = 0
        try:
            probed = int(probe_file_duration_ms(filepath) or 0)
        except Exception:
            probed = 0
        # The file's own length wins. A crashed stream must not overwrite the cache.
        if probed > 0:
            live_ms = probed
        if not live_ms or live_ms <= 0:
            return

        try:
            mtime = os.path.getmtime(filepath)
        except OSError:
            return

        cached = None
        if folder in self.folder_cache:
            for cf in self.folder_cache[folder].get("files") or []:
                if cf.get("filename") == fname:
                    cached = cf
                    break

        if (
            cached
            and cached.get("mtime") == mtime
            and cached.get("duration_ms", -1) >= 0
            and abs(int(cached["duration_ms"]) - int(live_ms)) <= 1000
        ):
            return

        old = cached.get("duration_ms") if cached else None
        log(f"[cache] rewrite duration {fname}: cached={old} live={live_ms} mtime={mtime}", 20)

        if folder not in self.folder_cache:
            try:
                scanned = os.path.getmtime(folder.rstrip("\\/"))
            except OSError:
                scanned = mtime
            self.folder_cache[folder] = {"scanned_mtime": scanned, "files": []}
        cache_entry = self.folder_cache[folder]
        cache_entry["files"] = [cf for cf in cache_entry.get("files") or [] if cf.get("filename") != fname]
        cache_entry["files"].append({
            "filename": fname,
            "duration_ms": int(live_ms),
            "mtime": mtime,
        })
        try:
            cache_entry["scanned_mtime"] = os.path.getmtime(folder.rstrip("\\/"))
        except OSError:
            cache_entry["scanned_mtime"] = mtime
        self._mark_cache_dirty()
        self._update_item_duration(fname, int(live_ms), filepath=filepath)

    def _collect_scan_paths(self):
        # F10: only the folder the user is currently browsing (not All / Cached Songs).
        folder = self.current_dir
        if not folder or not os.path.isdir(folder):
            return []
        paths = []
        try:
            names = os.listdir(folder)
        except OSError:
            return []
        for name in names:
            p = os.path.join(folder, name)
            if not os.path.isfile(p):
                continue
            if not name.lower().endswith(self.AUDIO_EXTS):
                continue
            paths.append(p)
        paths.sort(key=lambda x: os.path.basename(x).lower())
        return paths

    def start_duration_scan(self):
        if self._scan_thread and self._scan_thread.isRunning():
            self._scan_thread.requestInterruption()
            self.track_status.setText("Duration scan cancelled")
            log("[Scan] cancelled", 30)
            return
        if not self.current_dir or not os.path.isdir(self.current_dir):
            self.track_status.setText("F10: open a music folder first")
            return
        paths = self._collect_scan_paths()
        if not paths:
            self.track_status.setText("No audio files in this folder")
            return
        self._scan_total = len(paths)
        folder_name = os.path.basename(self.current_dir.rstrip("\\/")) or self.current_dir
        self.track_status.setText(f"Scan {folder_name}: 0/{self._scan_total}")
        log(f"[Scan] folder={self.current_dir} files={self._scan_total}", 20)
        self._scan_thread = DurationScanThread(paths)
        self._scan_thread.progress.connect(self._on_scan_progress)
        self._scan_thread.done.connect(self._on_scan_done)
        self._scan_thread.start()

    def _on_scan_progress(self, done, total, path, ms):
        self.track_status.setText(f"Scan this folder: {done}/{total}")
        if ms and ms > 0:
            self._fetch_and_cache_duration(path, live_ms=ms)

    def _on_scan_done(self, ok, total):
        cancelled = bool(self._scan_thread and self._scan_thread.isInterruptionRequested())
        if cancelled:
            self.track_status.setText("Duration scan cancelled")
            log(f"[Scan] cancelled ok={ok}/{total}", 30)
            return
        self._write_cache()
        self.track_status.setText(
            f"Cached {ok}/{total} in this folder  (MOD/MIDI when played)")
        log(f"[Scan] done ok={ok}/{total} dir={self.current_dir}", 20)
    def increment_play_count(self, filepath):
        if filepath:
            self.play_counts[filepath] = self.play_counts.get(filepath, 0) + 1
            self._save_history()


    def on_conversion_finished(self, wav, engine, path=None):
        if path and self.current_file_path:
            a = os.path.normcase(os.path.normpath(path))
            b = os.path.normcase(os.path.normpath(self.current_file_path))
            if a != b:
                if wav and wav not in self.convert_cache.values() and os.path.isfile(wav):
                    try:
                        os.remove(wav)
                    except Exception:
                        pass
                return
        if wav:
            self.temp_wav = wav
            track = self.current_track_info or self._track_from_path(self.current_file_path)
            self._add_to_cache(self.make_track_key(track), wav)
            ok = self.audio_engine.play(wav)
            if not ok:
                self.track_status.setText("Cannot play - conversion output failed")
                return
            self.current_engine = self.audio_engine.current_name or engine
            self.spectrum_source_path = wav
            QTimer.singleShot(200, self.update_volume_to_actual)
            QTimer.singleShot(1500, lambda: self._fetch_and_cache_duration(self.current_file_path))
            self.load_cover_art(self.current_file_path)
            if self.current_track_info:
                self._update_track_display(self.current_track_info)
            self.track_status.setText("Playing")
            self._set_keep_awake(True)
            self._media_end_handled = False
        else:
            log(f"[Play] converter failed engine={engine} path={self.current_file_path}", 40)
            if engine == "zxtune":
                msg = "ZXTune failed — file damaged, or zxtune123.exe missing"
            elif engine in ("chiptune_cli", "furnace"):
                msg = "Furnace failed — file damaged, or furnace.exe missing"
            elif engine == "asap":
                msg = "ASAP failed — file damaged, or asapconv.exe missing"
            elif engine == "pmd":
                msg = "MML player failed — no WAV. See the log; a .wav beside the song is used when present"
            elif engine == "openmpt":
                msg = "OpenMPT failed — file damaged, or openmpt123.exe / libopenmpt.dll missing"
            elif engine == "fluidsynth":
                msg = "FluidSynth failed — file damaged, or the SoundFont / fluidsynth is missing"
            else:
                msg = "Cannot play - converter failed"
            self.track_status.setText(msg)

    def toggle_pause(self):
        if self.audio_engine.is_playing():
            self.audio_engine.pause()
            self._set_keep_awake(False)
            self.track_status.setText("Paused")
        elif self.audio_engine.is_paused():
            self.audio_engine.resume()
            self._set_keep_awake(True)
            self.track_status.setText("Playing")

    def adjust_volume(self, delta):
        new_vol = max(0, min(100, self.volume_text.value() + delta))
        self.volume_text.setValue(new_vol)
        self.audio_engine.set_volume(new_vol)
        self._save_settings()

    def seek_relative(self, delta_ms):
        pos_ms, len_ms = self.audio_engine.get_time()
        if pos_ms is None or pos_ms < 0 or not len_ms or len_ms <= 0:
            return
        target_ratio = max(0.0, min(1.0, (pos_ms + delta_ms) / len_ms))
        self.audio_engine.set_position(target_ratio)

    @Slot()
    def on_media_end(self):
        if self._media_end_handled:
            return
        self._media_end_handled = True
        if self.loop_mode == 1 and self.current_track_info:
            self.play_file(self.current_track_info)
        elif self.loop_mode in (2, 3) and self.current_playlist:
            self.play_next_in_list()
        else:
            self._set_keep_awake(False)
            self.track_status.setText("Stopped")
            self._mark_now_playing(None)

    def _track_path(self, track):
        if isinstance(track, dict):
            return track.get("path") or ""
        return str(track or "")

    def _skip_key(self, path):
        text = str(path or "")
        if not text:
            return ""
        if text.startswith("http://") or text.startswith("https://"):
            return os.path.normcase(text)
        try:
            return os.path.normcase(os.path.abspath(text))
        except Exception:
            return os.path.normcase(text)

    def _rebuild_skip_keys(self):
        """Normalise the skip list once, so a folder listing is O(files)."""
        self._skip_keys = {
            key for key in (self._skip_key(p) for p in self.skip_paths if p) if key
        }

    def _is_skipped(self, path):
        key = self._skip_key(path)
        return bool(key) and key in self._skip_keys

    def toggle_skip_selected(self):
        item = self.file_list.currentItem()
        if item is None:
            return
        track = item.data(Qt.ItemDataRole.UserRole)
        if not isinstance(track, dict):
            return
        path = track.get("path") or ""
        if not path or track.get("is_source") or path in ("HISTORY", "MOST_PLAYED", "ALL_SONGS") or str(path).startswith(("FAVORITES:", "CUE:", "M3U:", "ACTION_")):
            self.track_status.setText("F11: choose a song")
            return
        key = self._skip_key(path)
        if self._is_skipped(path):
            self.skip_paths = [p for p in self.skip_paths if self._skip_key(p) != key]
            self.track_status.setText("Skip off")
        else:
            self.skip_paths.append(path)
            self.track_status.setText("Skip on — list and random will pass it")
        self._save_playlist()
        self._rebuild_skip_keys()
        log(f"[Skip] {path} skipped={self._is_skipped(path)}", 20)
        self.refresh_current_directory()

    def play_next_in_list(self):
        if not self.current_playlist:
            return
        n = len(self.current_playlist)
        if n <= 0:
            return
        if self.loop_mode == 3:
            idx = self._random_next_index()
            if idx is None:
                self.track_status.setText("List tracks are skipped (F11)")
                self._mark_now_playing(None)
                self._set_keep_awake(False)
                return
            self.current_track_index = idx
            self.play_file(self.current_playlist[idx])
            return
        order = [((self.current_track_index + step) % n) for step in range(1, n + 1)]
        order = [i for i in order if not self._is_skipped(self._track_path(self.current_playlist[i]))]
        if not order:
            self.track_status.setText("List tracks are skipped (F11)")
            self._mark_now_playing(None)
            self._set_keep_awake(False)
            return
        for idx in order:
            track = self.current_playlist[idx]
            p = track.get("path") if isinstance(track, dict) else track
            if p and (str(p).startswith("http") or os.path.isfile(p)):
                self.current_track_index = idx
                self.play_file(track)
                return
        self.track_status.setText("No playable track in list")
        self._mark_now_playing(None)

    def add_to_history(self, filepath):
        if filepath in self.history_paths:
            self.history_paths.remove(filepath)
        self.history_paths.insert(0, filepath)
        if len(self.history_paths) > 100:
            self.history_paths = self.history_paths[:100]
        self._save_history()

    @staticmethod
    def _make_audio_tag(duration_ms=None, show_duration=True):
        if not show_duration:
            return "[AUD]"
        if duration_ms is not None and duration_ms >= 0:
            s, _ = divmod(duration_ms, 1000)
            m, s = divmod(s, 60)
            return f"[AUD {m:02d}:{s:02d}]"
        return "[AUD]"

    def _get_file_cached_duration(self, filepath):
        folder = os.path.dirname(filepath) + "/"
        if folder in self.folder_cache:
            fname = os.path.basename(filepath)
            for cf in self.folder_cache[folder]["files"]:
                if cf["filename"] == fname:
                    if os.path.exists(filepath) and os.path.getmtime(filepath) == cf["mtime"]:
                        return cf["duration_ms"]
                    return None
        return None

    def _make_item(self, track, prefix_text=""):
        path = track["path"]
        display = self.format_track_display(track)
        if path.startswith("http"):
            text = f"[WEB] {prefix_text}{display}"
        elif not os.path.isfile(path):
            text = f"[MISS] {prefix_text}{display}"
        else:
            if track.get("cue_path"):
                text = f"[CUE] {prefix_text}{display}"
            else:
                dur = self._get_file_cached_duration(path)
                tag = self._make_audio_tag(dur, self.show_duration)
                text = f"{tag} {prefix_text}{display}"
        if self._is_skipped(path):
            text = "[SKIP] " + text
        item = QListWidgetItem(text)
        item.setData(Qt.ItemDataRole.UserRole, track)
        # Structured copy for the Groove tile delegate (no text parsing there).
        if path.startswith("http"):
            sub = "stream"
        elif track.get("cue_path"):
            sub = os.path.basename(os.path.dirname(track.get("cue_path") or ""))
        else:
            sub = os.path.basename(os.path.dirname(path))
        item.setData(int(Qt.ItemDataRole.UserRole) + 1, {
            "path": path,
            "title": display,
            "sub": sub or "",
        })
        return item

    def update_now_playing_marker(self):
        current_key = self.make_track_key(self.current_track_info) if self.current_track_info else None
        for idx in range(self.file_list.count()):
            item = self.file_list.item(idx)
            t = item.data(Qt.ItemDataRole.UserRole)
            if not isinstance(t, dict):
                continue
            text = item.text()
            if text.startswith("▶ "):
                text = text[2:]
            key = self.make_track_key(t)
            if current_key and key == current_key:
                item.setText("▶ " + text)
            else:
                item.setText(text)

    def _mark_now_playing(self, track):
        self.current_track_info = track
        self.update_now_playing_marker()

    def show_source_list(self):
        log("[UI] show_source_list", 20)
        self.current_dir = None
        self.file_list.setUpdatesEnabled(False)
        self.file_list.clear()
        self.current_playlist = []
        for p in self.source_paths:
            if p.startswith("http://") or p.startswith("https://"):
                item = QListWidgetItem(f"[WEB] {self.get_display_name(p)}")
            else:
                name = os.path.basename(p.rstrip('\\/')) or p
                item = QListWidgetItem(f"[FILE] {name.lower()}")
            item.setData(Qt.ItemDataRole.UserRole, {"path": p, "is_source": True})
            self.file_list.addItem(item)
        for lid in sorted(self.favorites.keys()):
            if self.favorites[lid]:
                item = QListWidgetItem(f"[LIST{lid}] favorites")
                item.setData(Qt.ItemDataRole.UserRole, {"path": f"FAVORITES:{lid}", "is_source": True})
                self.file_list.addItem(item)
        if self.history_paths:
            item = QListWidgetItem("[HISTORY]HISTORY")
            item.setData(Qt.ItemDataRole.UserRole, {"path": "HISTORY", "is_source": True})
            self.file_list.addItem(item)
        if self.play_counts:
            item = QListWidgetItem("[MOST] Most Played")
            item.setData(Qt.ItemDataRole.UserRole, {"path": "MOST_PLAYED", "is_source": True})
            self.file_list.addItem(item)
        if self.folder_cache:
            n_cached = 0
            for payload in self.folder_cache.values():
                if isinstance(payload, dict):
                    n_cached += len(payload.get("files") or [])
            item = QListWidgetItem(f"[CACHE] Cached Songs ({n_cached})")
            item.setData(Qt.ItemDataRole.UserRole, {"path": "ALL_SONGS", "is_source": True})
            self.file_list.addItem(item)
        if self.file_list.count() > 0:
            self.file_list.setCurrentRow(0)
        self.path_label.setText("-")
        self.file_list.setUpdatesEnabled(True)

    def show_most_played_list(self):
        log("[UI] show_most_played_list", 20)
        self.current_dir = "MOST_PLAYED"
        self.file_list.setUpdatesEnabled(False)
        self.file_list.clear()
        self.current_playlist = []
        self.current_track_index = -1
        back = QListWidgetItem("[..]  (GO BACK)")
        back.setData(Qt.ItemDataRole.UserRole, {"path": "ACTION_BACK"})
        self.file_list.addItem(back)
        sorted_counts = sorted(self.play_counts.items(), key=lambda x: x[1], reverse=True)
        for filepath, count in sorted_counts:
            track = self._track_from_path(filepath)
            prefix = f"({count}) " if self.show_play_counts else ""
            self.file_list.addItem(self._make_item(track, prefix))
            self.current_playlist.append(track)
        if self.file_list.count() > 0:
            self.file_list.setCurrentRow(0)
        self.path_label.setText("MOST PLAYED")
        self.file_list.setUpdatesEnabled(True)
        self.update_now_playing_marker()

    def show_all_songs_list(self):
        # Lists files already in duration cache — not a live scan of every music folder.
        log("[UI] show_all_songs_list", 20)
        self.current_dir = "ALL_SONGS"
        self.file_list.setUpdatesEnabled(False)
        self.file_list.clear()
        self.current_playlist = []
        self.current_track_index = -1
        back = QListWidgetItem("[..]  (GO BACK)")
        back.setData(Qt.ItemDataRole.UserRole, {"path": "ACTION_BACK"})
        self.file_list.addItem(back)

        seen = set()
        tracks = []
        for folder, payload in (self.folder_cache or {}).items():
            if not isinstance(payload, dict):
                continue
            base = str(folder).rstrip("\\/")
            for cf in payload.get("files") or []:
                fname = cf.get("filename") if isinstance(cf, dict) else None
                if not fname:
                    continue
                if not fname.lower().endswith(self.AUDIO_EXTS):
                    continue
                path = os.path.join(base, fname)
                if not os.path.isfile(path):
                    continue
                try:
                    key = os.path.normcase(os.path.abspath(path))
                except Exception:
                    key = path
                if key in seen:
                    continue
                seen.add(key)
                tracks.append(self._track_from_path(path))
        tracks.sort(key=lambda t: self.get_display_name(t.get("path", "")).lower())
        for track in tracks:
            self.file_list.addItem(self._make_item(track))
            self.current_playlist.append(track)
        if self.file_list.count() > 0:
            self.file_list.setCurrentRow(0)
        self.path_label.setText(f"CACHED SONGS ({len(tracks)})")
        self.track_status.setText("From duration cache" if tracks else "Cache empty — browse folders first")
        self.file_list.setUpdatesEnabled(True)
        self.update_now_playing_marker()

    def show_favorites_list(self, lid):
        log(f"[UI] show_favorites_list lid={lid}", 20)
        self.current_dir = f"FAVORITES:{lid}"
        self.file_list.setUpdatesEnabled(False)
        self.file_list.clear()
        self.current_playlist = []
        self.current_track_index = -1
        back = QListWidgetItem("[..]  (GO BACK)")
        back.setData(Qt.ItemDataRole.UserRole, {"path": "ACTION_BACK"})
        self.file_list.addItem(back)
        paths = list(self.favorites.get(lid, []))
        if paths:
            exp = QListWidgetItem("[EXPORT] save this list as M3U")
            exp.setData(Qt.ItemDataRole.UserRole, {"path": "ACTION_EXPORT_M3U", "list_id": lid})
            self.file_list.addItem(exp)
        for filepath in paths:
            track = self._track_from_path(filepath)
            self.file_list.addItem(self._make_item(track))
            self.current_playlist.append(track)
        if self.file_list.count() > 0:
            self.file_list.setCurrentRow(0)
        self.path_label.setText(f"FAVORITES {lid}")
        if not paths:
            self.track_status.setText(f"Favorites {lid} is empty")
        self.file_list.setUpdatesEnabled(True)
        self.update_now_playing_marker()

    def export_favorites_m3u(self, lid=None):
        if not lid:
            if not (self.current_dir or "").startswith("FAVORITES:"):
                self.track_status.setText("Open a favorites list first")
                return
            lid = self.current_dir.split(":", 1)[1]
        paths = [p for p in (self.favorites.get(lid) or []) if p]
        if not paths:
            self.track_status.setText(f"Favorites {lid} is empty")
            return
        default = os.path.join(app_dir(), f"favorites_{lid}.m3u")
        dest, _ = QFileDialog.getSaveFileName(
            self, "Export favorites", default, "M3U playlist (*.m3u)")
        if not dest:
            return
        if not dest.lower().endswith(".m3u"):
            dest += ".m3u"
        try:
            write_m3u(dest, paths)
        except Exception as e:
            log(f"[M3U] export failed: {e}", 40)
            self.track_status.setText(f"Export failed: {e}")
            return
        log(f"[M3U] exported favorites {lid} -> {dest} n={len(paths)}", 20)
        self.track_status.setText(f"Exported favorites {lid} ({len(paths)})")

    def show_history_list(self):
        log("[UI] show_history_list", 20)
        self.current_dir = "HISTORY"
        self.file_list.setUpdatesEnabled(False)
        self.file_list.clear()
        self.current_playlist = []
        self.current_track_index = -1
        back = QListWidgetItem("[..]  (GO BACK)")
        back.setData(Qt.ItemDataRole.UserRole, {"path": "ACTION_BACK"})
        self.file_list.addItem(back)
        for filepath in self.history_paths:
            track = self._track_from_path(filepath)
            self.file_list.addItem(self._make_item(track))
            self.current_playlist.append(track)
        if self.file_list.count() > 0:
            self.file_list.setCurrentRow(0)
        self.path_label.setText("PLAY HISTORY")
        self.file_list.setUpdatesEnabled(True)
        self.update_now_playing_marker()

    def show_m3u_list(self, m3u_path):
        log(f"[UI] show_m3u_list {m3u_path}", 20)
        self.current_dir = "M3U:" + m3u_path
        self.file_list.setUpdatesEnabled(False)
        self.file_list.clear()
        self.current_playlist = []
        self.current_track_index = -1
        back = QListWidgetItem("[..]  (GO BACK)")
        back.setData(Qt.ItemDataRole.UserRole, {"path": "ACTION_BACK"})
        self.file_list.addItem(back)
        for it in parse_m3u(m3u_path):
            track = self._track_from_path(it)
            self.file_list.addItem(self._make_item(track))
            self.current_playlist.append(track)
        if self.file_list.count() > 0:
            self.file_list.setCurrentRow(0)
        self.path_label.setText(f"M3U: {os.path.basename(m3u_path)}")
        if not self.current_playlist:
            self.track_status.setText("M3U has no playable stream or file")
        self.file_list.setUpdatesEnabled(True)
        self.update_now_playing_marker()

    def show_cue_list(self, cue_path):
        log(f"[UI] show_cue_list {cue_path}", 20)
        self.current_dir = "CUE:" + cue_path
        self.file_list.setUpdatesEnabled(False)
        self.file_list.clear()
        self.current_playlist = []
        self.current_track_index = -1
        back = QListWidgetItem("[..]  (GO BACK)")
        back.setData(Qt.ItemDataRole.UserRole, {"path": "ACTION_BACK"})
        self.file_list.addItem(back)

        cue_tracks = parse_cue_file(cue_path)
        if not cue_tracks:
            self.track_status.setText("CUE parse failed")
        for c in cue_tracks:
            audio_file = c.get("file")
            if not audio_file:
                continue
            if not os.path.isabs(audio_file):
                audio_file = os.path.join(os.path.dirname(cue_path), audio_file)
            track = self._track_from_path(audio_file, cue_info={
                "cue_path": cue_path,
                "number": c["number"],
                "title": c.get("title", ""),
                "performer": c.get("performer", ""),
                "index01": c.get("index01", 0),
                "end_ms": c.get("end_ms"),
            })
            self.file_list.addItem(self._make_item(track))
            self.current_playlist.append(track)
        if self.file_list.count() > 0:
            self.file_list.setCurrentRow(0)
        self.path_label.setText(f"CUE: {os.path.basename(cue_path)}")
        self.file_list.setUpdatesEnabled(True)
        self.update_now_playing_marker()

    def show_directory(self, path):
        log(f"[UI] show_directory {path}", 20)
        self.current_dir = path
        self.current_playlist = []
        self.current_track_index = -1
        self.file_list.setUpdatesEnabled(False)
        self.file_list.clear()
        back = QListWidgetItem("[..]  (GO BACK)")
        back.setData(Qt.ItemDataRole.UserRole, {"path": "ACTION_BACK"})
        self.file_list.addItem(back)

        try:
            entries = sorted(os.listdir(path))
            valid_ext = self.AUDIO_EXTS
            folders = [e for e in entries if os.path.isdir(os.path.join(path, e))]
            files = [e for e in entries if e.lower().endswith(valid_ext)]
            cue_files = [e for e in entries if e.lower().endswith(('.cue', '.cue.txt'))]
            m3u_files = [e for e in entries if e.lower().endswith(('.m3u', '.m3u8'))]

            for f in folders:
                item = QListWidgetItem(f"[DIR]  {f.lower()}/")
                item.setData(Qt.ItemDataRole.UserRole, {"path": os.path.join(path, f), "is_dir": True})
                self.file_list.addItem(item)

            for f in cue_files:
                cue_path = os.path.join(path, f)
                item = QListWidgetItem(f"[CUE]  {f.lower()}")
                item.setData(Qt.ItemDataRole.UserRole, {"path": cue_path, "is_cue": True})
                self.file_list.addItem(item)

            for f in files:
                fpath = os.path.join(path, f)
                track = self._track_from_path(fpath)
                self.file_list.addItem(self._make_item(track))
                self.current_playlist.append(track)

            for f in m3u_files:
                item = QListWidgetItem(f"[M3U]  {f.lower()}")
                item.setData(Qt.ItemDataRole.UserRole, {"path": os.path.join(path, f), "is_m3u": True})
                self.file_list.addItem(item)

        except Exception as e:
            log(f"[Dir] Failed to list {path}: {e}", 30)
            self.show_source_list()
            self.file_list.setUpdatesEnabled(True)
            return

        if self.file_list.count() > 0:
            self.file_list.setCurrentRow(0)
        self.path_label.setText(path)
        self.file_list.setUpdatesEnabled(True)

    def _update_item_duration(self, filename, dur_ms, filepath=None):
        want = None
        if filepath:
            try:
                want = os.path.normcase(os.path.abspath(filepath))
            except Exception:
                want = filepath
        for idx in range(self.file_list.count()):
            item = self.file_list.item(idx)
            t = item.data(Qt.ItemDataRole.UserRole)
            if not isinstance(t, dict):
                continue
            target = t.get("path")
            if not target:
                continue
            hit = False
            if want:
                try:
                    hit = os.path.normcase(os.path.abspath(target)) == want
                except Exception:
                    hit = target == filepath
            else:
                hit = os.path.basename(target) == filename
            if not hit:
                continue
            text = item.text()
            prefix = ""
            if text.startswith("▶ "):
                prefix = "▶ "
                text = text[2:]
            if text.startswith("[AUD"):
                rest = text.split("]", 1)[1] if "]" in text else " " + filename.lower()
            else:
                rest = " " + filename.lower()
            tag = self._make_audio_tag(dur_ms, self.show_duration)
            item.setText(f"{prefix}{tag}{rest}")
            break

    def refresh_current_directory(self):
        if self.current_dir and os.path.isdir(self.current_dir):
            self.show_directory(self.current_dir)
        elif self.current_dir and self.current_dir.startswith("CUE:"):
            self.show_cue_list(self.current_dir[4:])
        elif self.current_dir and self.current_dir.startswith("M3U:"):
            self.show_m3u_list(self.current_dir[4:])
        elif self.current_dir == "HISTORY":
            self.show_history_list()
        elif self.current_dir == "MOST_PLAYED":
            self.show_most_played_list()
        elif self.current_dir == "ALL_SONGS":
            self.show_all_songs_list()
        elif self.current_dir and self.current_dir.startswith("FAVORITES:"):
            self.show_favorites_list(self.current_dir.split(":")[1])
        else:
            self.show_source_list()

    def handle_selection(self, item):
        data = item.data(Qt.ItemDataRole.UserRole)
        if not isinstance(data, dict):
            log(f"[UI] handle_selection non-dict data: {data!r}", 30)
            return
        log(f"[UI] handle_selection path={data.get('path')}", 20)
        if data.get("path") == "ACTION_BACK":
            self.go_back()
            return
        if data.get("path") == "ACTION_EXPORT_M3U":
            self.export_favorites_m3u(data.get("list_id"))
            return
        if data.get("is_source"):
            p = data["path"]
            if p == "HISTORY":
                self.show_history_list()
            elif p == "MOST_PLAYED":
                self.show_most_played_list()
            elif p == "ALL_SONGS":
                self.show_all_songs_list()
            elif p.startswith("FAVORITES:"):
                self.show_favorites_list(p.split(":")[1])
            elif p.startswith("http"):
                self.play_file(self._track_from_path(p))
            elif os.path.isdir(p):
                self.show_directory(p)
            elif os.path.isfile(p):
                self.play_file(self._track_from_path(p))
            else:
                log(f"[UI] handle_selection unknown source path: {p}", 30)
                self.track_status.setText(f"Missing: {self.get_display_name(p)}")
            return
        if data.get("is_dir"):
            self.show_directory(data["path"])
            return
        if data.get("is_m3u"):
            self.show_m3u_list(data["path"])
            return
        if data.get("is_cue"):
            self.show_cue_list(data["path"])
            return
        self.play_file(data)

    def go_back(self):
        if self.current_dir is None:
            return
        if self.current_dir in ("HISTORY", "MOST_PLAYED", "ALL_SONGS") or self.current_dir.startswith("FAVORITES:"):
            self.show_source_list()
        elif self.current_dir.startswith("CUE:"):
            cue_path = self.current_dir[4:]
            parent_dir = os.path.dirname(cue_path)
            if any(same_path(parent_dir, p) for p in self.source_paths) or parent_dir == cue_path:
                self.show_source_list()
            else:
                self.show_directory(parent_dir)
        elif self.current_dir.startswith("M3U:"):
            m3u_path = self.current_dir[4:]
            parent_dir = os.path.dirname(m3u_path)
            if any(same_path(parent_dir, p) for p in self.source_paths) or parent_dir == m3u_path:
                self.show_source_list()
            else:
                self.show_directory(parent_dir)
        else:
            parent = os.path.dirname(self.current_dir)
            if any(same_path(self.current_dir, p) for p in self.source_paths) or parent == self.current_dir:
                self.show_source_list()
            else:
                self.show_directory(parent)

    # ================== SPECTRUM ==================

    def update_spectrum_bars(self):
        if not self.show_audio_level:
            self.text_eq.set_levels(0.0, 0.0, 0.0, 0.0)
            return
        if self.audio_level_source == "system":
            b, m, t, v = self._calculate_system_spectrum()
        else:
            b, m, t = self.audio_engine.get_spectrum_bands()
            left, right = self.audio_engine.get_level()
            v = (left + right) / 2.0
        smoothing = 0.3
        self._smooth_bass = self._smooth_bass + (b - self._smooth_bass) * smoothing
        self._smooth_mid = self._smooth_mid + (m - self._smooth_mid) * smoothing
        self._smooth_treble = self._smooth_treble + (t - self._smooth_treble) * smoothing
        self._smooth_volume = self._smooth_volume + (v - self._smooth_volume) * smoothing
        self.text_eq.set_levels(self._smooth_bass, self._smooth_mid, self._smooth_treble, self._smooth_volume)
    def format_time(self, ms):
        if ms is None or ms < 0:
            return self._time_placeholder()
        total_seconds = ms // 1000
        m, s = divmod(total_seconds, 60)
        if self.time_format == TIME_FORMAT_MM_SS_CC:
            centis = (ms % 1000) // 10
            return f"{m:02d}:{s:02d}.{centis:02d}"
        else:
            return f"{m:02d}:{s:02d}"

    def _time_placeholder(self):
        if self.time_format == TIME_FORMAT_MM_SS_CC:
            return "--:--.--"
        return "--:--"


    def update_ui(self):
        if self.ui_style == "groove" and hasattr(self, "groove_title"):
            try:
                from UI import GrooveUI
                title = GrooveUI._view_title(self)
                if title != self.groove_title.text():
                    self.groove_title.setText(title)
                GrooveUI.sync(self)
            except Exception:
                pass
        curr_ms = 0
        total_ms = -1
        pos = 0.0
        playing = self.audio_engine.is_playing()
        paused = self.audio_engine.is_paused()
        if playing or paused:
            try:
                pos = self.audio_engine.get_position() or 0
                curr_ms, total_ms = self.audio_engine.get_time()
            except Exception:
                pos = 0
            self.progress_text.setValue(int(pos * 1000))
            if paused:
                self.track_status.setText("Paused")
            else:
                status = self.track_status.text() or ""
                if status not in ("Paused", "Playing (cached)") and not status.startswith("Loading") and not status.startswith("Scan") and not status.startswith("Exported"):
                    self.track_status.setText("Playing")
        else:
            status = self.track_status.text() or ""
            converting = bool(
                (self.conv_thread and self.conv_thread.isRunning())
                or (self._decode_thread and self._decode_thread.isRunning())
            )
            if (
                self.current_file_path
                and not self._media_end_handled
                and not converting
                and not status.startswith("Loading")
                and not status.startswith("Scan")
                and status not in ("Paused",)
            ):
                QTimer.singleShot(0, self.on_media_end)
        curr_str = self.format_time(curr_ms if curr_ms is not None else 0)
        total_str = self.format_time(total_ms) if total_ms and total_ms > 0 else self._time_placeholder()
        bar_text = self.progress_text.text().split("]")[0] + "]"
        self.progress_text.setText(f"{bar_text} {curr_str} / {total_str}")
        if (
            self.current_file_path
            and total_ms
            and total_ms > 1000
            and (
                self._dur_verified_path != self.current_file_path
                or abs(getattr(self, "_dur_verified_ms", 0) - int(total_ms)) > 1000
            )
        ):
            self._dur_verified_path = self.current_file_path
            self._dur_verified_ms = int(total_ms)
            self._fetch_and_cache_duration(self.current_file_path, live_ms=int(total_ms))
        if self.current_file_path:
            track_name = self._mask_emoji_for_ui(self.get_display_name(self.current_file_path))
            self.tray_icon.setToolTip(f"dem_player - {track_name}")
        else:
            self.tray_icon.setToolTip(f"dem_player {APP_VERSION}")

    def closeEvent(self, event):
        log("=== Player closing ===", 20)
        self.timer.stop()
        self.spectrum_timer.stop()
        self._save_cache_timer.stop()
        self._cue_end_timer.stop()
        self._write_cache()
        self.stop_system_audio_capture()
        self.stop_current_engine()
        self._drop_bg_thread("_scan_thread")
        self._join_bg_threads(3000)
        self.audio_engine.free()
        for wav in self.convert_cache.values():
            if os.path.exists(wav):
                try:
                    os.remove(wav)
                except Exception:
                    pass
        try:
            self.tray_icon.hide()
        except Exception:
            pass
        if self.drag_frame is not None:
            try:
                self.drag_frame.hide()
                self.drag_frame.deleteLater()
            except Exception:
                pass
            self.drag_frame = None
        self._save_all_data()
        close_log()
        super().closeEvent(event)


def _files_from_argv(argv):
    """Paths passed by Explorer 'Open with' / drag onto the exe."""
    found = []
    for arg in argv[1:]:
        if not arg or arg.startswith("-"):
            continue
        path = os.path.abspath(os.path.expanduser(arg.strip('"')))
        if os.path.isfile(path):
            found.append(path)
    return found


def _ipc_send(paths) -> bool:
    """True if another dem_player is already open and accepted this request."""
    try:
        from PySide6.QtNetwork import QLocalSocket
        sock = QLocalSocket()
        sock.connectToServer(IPC_NAME)
        if not sock.waitForConnected(300):
            return False
        if sys.platform == "win32":
            try:
                import ctypes
                ctypes.windll.user32.AllowSetForegroundWindow(0xFFFFFFFF)
            except Exception:
                pass
        body = ("PLAY\n" + "\n".join(paths)) if paths else "ACTIVATE"
        sock.write(body.encode("utf-8"))
        sock.flush()
        sock.waitForBytesWritten(500)
        # The server answers "OK" as soon as it has the message. If nothing
        # comes back the pipe was stale (a killed instance), so this process
        # should start normally instead of exiting and losing the file.
        acked = False
        try:
            if sock.waitForReadyRead(1200):
                acked = b"OK" in bytes(sock.readAll())
        except Exception:
            acked = False
        try:
            sock.disconnectFromServer()
        except Exception:
            pass
        return acked
    except Exception as e:
        log(f"[IPC] send failed: {e}", 30)
        return False


class _IpcHub(QObject):
    def __init__(self):
        super().__init__()
        from PySide6.QtNetwork import QLocalServer
        self.win = None
        self.pending = []
        QLocalServer.removeServer(IPC_NAME)
        self.server = QLocalServer(self)
        self.server.newConnection.connect(self._on_conn)
        if not self.server.listen(IPC_NAME):
            log(f"[IPC] listen failed: {self.server.errorString()}", 30)

    def _on_conn(self):
        sock = self.server.nextPendingConnection()
        if sock is None:
            return
        sock.waitForReadyRead(800)
        text = bytes(sock.readAll()).decode("utf-8", "replace")
        # Ack before doing any work: the sender needs to know the message
        # arrived, and a stale pipe must not swallow the request.
        try:
            sock.write(b"OK\n")
            sock.flush()
            sock.waitForBytesWritten(300)
        except Exception:
            pass
        try:
            sock.disconnectFromServer()
        except Exception:
            pass
        if self.win is None:
            self.pending.append(text)
        else:
            self.win.handle_ipc(text)


if __name__ == "__main__":
    try:
        apply_cpu_affinity()
        init_log()
        log("=== Player Starting ===", 20)
        log(f"Version {APP_VERSION}", 20)
        log(f"app_dir = {app_dir()}", 20)
        log(f"SETTINGS_FILE = {SETTINGS_FILE}", 20)
        log(f"PLAYLIST_FILE = {PLAYLIST_FILE}", 20)
        log(f"HISTORY_FILE = {HISTORY_FILE}", 20)
        log(f"CACHE_FILE = {CACHE_FILE}", 20)
        log(f"Python {sys.version}, Platform: {sys.platform}", 20)
        log(f"Frozen={getattr(sys, 'frozen', False)}, mutagen={HAS_MUTAGEN}", 20)
        os.environ["QT_OPENGL"] = "software"
        if sys.platform == "win32":
            os.environ["QT_QPA_PLATFORM"] = "windows"
        os.environ["QT_SCALE_FACTOR"] = "1"
        log("Qt environment set", 20)
        app = QApplication(sys.argv)
        opened = _files_from_argv(sys.argv)
        if _ipc_send(opened):
            log("[IPC] handed off to the open window", 20)
            sys.exit(0)
        hub = _IpcHub()
        _set_hub(hub)
        icon_path = resource_path("FPT.ico")
        if os.path.exists(icon_path):
            app.setWindowIcon(QIcon(icon_path))
        win = MusicRoom()
        _WINDOWS.append(win)
        hub.win = win
        win.show()
        QTimer.singleShot(50, win._apply_aero_blur)
        if opened:
            QTimer.singleShot(150, lambda paths=opened: win.open_external_files(paths))
        for msg in hub.pending:
            win.handle_ipc(msg)
        log("Window shown successfully", 20)
        sys.exit(app.exec())
    except Exception as e:
        log(f"Fatal error: {e}\n{traceback.format_exc()}", 40)
        print(f"\n程序崩潰: {e}")
        print(traceback.format_exc())
        sys.exit(1)





