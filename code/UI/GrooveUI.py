# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026000 999jjkl
"""GrooveUI.py — the Groove layout, built from a declarative skin.

The chrome (nav pane, title bar, player bar, transport buttons, volume) comes
from `UI/skins/groove/`:

    manifest.json   name, window size, irregular window, theme
    layout.json     widgets with rect / z-index / sprite frames / actions
    script.lua      optional hooks (needs lupa)
    assets/         sprite sheets

This module supplies the parts that are data-driven rather than decorative:

    tiles list     QListWidget in IconMode with TileDelegate
    tabs           Songs / Albums (filters the same list)
    settings page  its own page (not the BIOS overlay)
    nav folders    the source paths

See ui_api.py for the controller contract.
"""
from __future__ import annotations

import os

from PySide6.QtCore import QRect, QSize, Qt, QTimer
from PySide6.QtGui import QColor, QFont, QFontDatabase, QLinearGradient, QPainter, QPixmap
from PySide6.QtWidgets import (
    QFrame, QHBoxLayout, QLabel, QLineEdit, QListWidget, QListWidgetItem,
    QPushButton, QSizePolicy, QStackedWidget, QStyle, QStyledItemDelegate,
    QTextEdit, QVBoxLayout, QWidget,
)

ROLE_INFO = int(Qt.ItemDataRole.UserRole) + 1
ROLE_VALUE = int(Qt.ItemDataRole.UserRole) + 1
COVER_NAMES = ("cover.jpg", "cover.png", "folder.jpg", "folder.png", "front.jpg", "front.png")
_cover_cache: dict = {}
URL_PREFIXES = ("http://", "https://", "mms://", "mmsh://", "rtmp://", "rtmps://", "rtsp://")


# ---------------------------------------------------------------- colours
def _rgb(hex_color):
    s = str(hex_color or "").lstrip("#")
    if len(s) == 3:
        s = "".join(c * 2 for c in s)
    if len(s) != 6:
        return (0, 0, 0)
    try:
        return (int(s[0:2], 16), int(s[2:4], 16), int(s[4:6], 16))
    except ValueError:
        return (0, 0, 0)


def palette(app):
    """Colours for the Python-drawn parts (tiles, settings page).

    Follows the skin's manifest theme, so a light skin (dark text) gets dark
    labels on white and a dark skin keeps the white labels.
    """
    from UI.skin import rgb as _skin_rgb
    skin = getattr(app, "groove_skin", None)
    theme = skin.theme() if skin is not None else {}
    text = str(theme.get("text") or "#F2F2F5")
    sub = str(theme.get("sub") or "rgba(255,255,255,0.62)")
    line = str(theme.get("line") or "rgba(255,255,255,0.12)")
    tr, tg, tb = _skin_rgb(text)
    # a light skin uses dark text, so low luminance means light mode
    light = (0.2126 * tr + 0.7152 * tg + 0.0722 * tb) / 255.0 < 0.5

    raw_accent = theme.get("accent")
    if raw_accent and str(raw_accent) != "app.accent_color":
        accent = str(raw_accent)
    else:
        accent = getattr(app, "accent_color", "#00D4FF") or "#00D4FF"
        bg = getattr(app, "bg_color", "#000000") or "#000000"
        r, g, b = _skin_rgb(accent)
        if (0.2126 * r + 0.7152 * g + 0.0722 * b) / 255.0 < 0.35:
            r2, g2, b2 = _skin_rgb(bg)
            if (0.2126 * r2 + 0.7152 * g2 + 0.0722 * b2) / 255.0 > 0.45:
                accent = bg
    family = (getattr(app, "groove_font_family", None)
              or getattr(app, "skin_font_family", None) or "Segoe UI")
    return {
        "light": light,
        "text": text,
        "sub": sub,
        "line": line,
        "accent": accent,
        "family": family,
    }


def font(app, pt=10.0, weight=QFont.Weight.Normal):
    f = QFont(getattr(app, "groove_font_family", None) or "Segoe UI")
    f.setPointSizeF(pt)
    f.setWeight(weight)
    return f


def _pick_family(app):
    try:
        families = set(QFontDatabase.families())
    except Exception:
        families = set()
    for name in ("Microsoft YaHei UI", "Microsoft YaHei", "Segoe UI", "Arial"):
        if name in families:
            return name
    return getattr(app, "dos_font", QFont()).family()


# ---------------------------------------------------------------- covers
def _folder_cover(path):
    if not path or str(path).lower().startswith(URL_PREFIXES):
        return None
    folder = os.path.dirname(str(path))
    if folder in _cover_cache:
        return _cover_cache[folder]
    found = None
    for name in COVER_NAMES:
        candidate = os.path.join(folder, name)
        if os.path.isfile(candidate):
            found = candidate
            break
    _cover_cache[folder] = found
    return found


def _cover_pixmap(path, size):
    src = _folder_cover(path)
    if not src:
        return None
    key = (src, size)
    if key in _cover_cache:
        return _cover_cache[key]
    pm = QPixmap(src)
    if pm.isNull():
        _cover_cache[key] = None
        return None
    scaled = pm.scaled(size, size, Qt.AspectRatioMode.KeepAspectRatioByExpanding,
                       Qt.TransformationMode.SmoothTransformation)
    x = max(0, (scaled.width() - size) // 2)
    y = max(0, (scaled.height() - size) // 2)
    scaled = scaled.copy(x, y, size, size)
    _cover_cache[key] = scaled
    return scaled


# ---------------------------------------------------------------- tiles
class TileDelegate(QStyledItemDelegate):
    def __init__(self, app):
        super().__init__(app)
        self.app = app

    def sizeHint(self, option, index):
        return QSize(132, 182)

    def paint(self, painter, option, index):
        pal = palette(self.app)
        rect = option.rect.adjusted(6, 6, -6, -6)
        selected = (QColor(0, 0, 0, 34) if pal["light"] else QColor(255, 255, 255, 42))
        hovered = (QColor(0, 0, 0, 12) if pal["light"] else QColor(255, 255, 255, 12))
        if option.state & QStyle.StateFlag.State_Selected:
            painter.fillRect(option.rect.adjusted(2, 2, -2, -2), selected)
        elif option.state & QStyle.StateFlag.State_MouseOver:
            painter.fillRect(option.rect.adjusted(2, 2, -2, -2), hovered)

        info = index.data(ROLE_INFO) or {}
        path = info.get("path") or ""
        side = int(rect.width())
        cover = QRect(rect.x(), rect.y(), side, side)

        pm = _cover_pixmap(path, side) if path else None
        if pm is not None:
            painter.drawPixmap(cover, pm)
        else:
            grad = QLinearGradient(cover.topLeft(), cover.bottomRight())
            hue = (index.row() * 47) % 360
            grad.setColorAt(0.0, QColor.fromHsv(hue, 110, 150))
            grad.setColorAt(1.0, QColor.fromHsv(hue, 150, 70))
            painter.fillRect(cover, grad)

        painter.setPen(QColor(pal["text"]))
        painter.setFont(font(self.app, 9, QFont.Weight.DemiBold))
        title = str(info.get("title") or index.data(Qt.ItemDataRole.DisplayRole) or "")
        fm = painter.fontMetrics()
        title_rect = cover.adjusted(0, side + 6, 0, 0)
        title_rect.setHeight(15)
        painter.drawText(title_rect, Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
                         fm.elidedText(title, Qt.TextElideMode.ElideRight, int(title_rect.width())))

        sub = str(info.get("sub") or "")
        if sub:
            painter.setPen(QColor(pal["sub"]))
            painter.setFont(font(self.app, 8))
            sub_rect = cover.adjusted(0, side + 21, 0, 0)
            sub_rect.setHeight(13)
            painter.drawText(sub_rect, Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
                             painter.fontMetrics().elidedText(
                                 sub, Qt.TextElideMode.ElideRight, int(sub_rect.width())))


# ---------------------------------------------------------------- settings
def settings_style(app):
    skin = getattr(app, "groove_skin", None)
    style = dict(getattr(skin, "settings_style", {}) or {})
    style.setdefault("row_height", 40)
    style.setdefault("row_font", 9.5)
    style.setdefault("value_font", 9.0)
    style.setdefault("title_size", 21)
    style.setdefault("hint_size", 7.5)
    if "background" not in style:
        style["background"] = "#FFFFFF" if palette(app)["light"] else "rgba(10, 10, 14, 0.985)"
    return style


class SettingsDelegate(QStyledItemDelegate):
    def __init__(self, app):
        super().__init__(app)
        self.app = app

    def sizeHint(self, option, index):
        return QSize(120, int(settings_style(self.app).get("row_height", 40)))

    def paint(self, painter, option, index):
        pal = palette(self.app)
        r = option.rect
        if option.state & QStyle.StateFlag.State_Selected:
            painter.fillRect(r, QColor(0, 0, 0, 18) if pal["light"] else QColor(255, 255, 255, 20))
            painter.fillRect(QRect(r.x(), r.y() + 6, 2, r.height() - 12), QColor(pal["accent"]))
        style = settings_style(self.app)
        painter.setFont(font(self.app, float(style.get("row_font", 9.5))))
        painter.setPen(QColor(pal["text"]))
        label = str(index.data(Qt.ItemDataRole.DisplayRole) or "")
        value = str(index.data(ROLE_VALUE) or "")
        label_rect = r.adjusted(14, 0, -int(r.width() * 0.38), 0)
        fm = painter.fontMetrics()
        painter.drawText(label_rect, Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
                         fm.elidedText(label, Qt.TextElideMode.ElideRight, int(label_rect.width())))
        if value:
            painter.setPen(QColor(pal["accent"]))
            painter.setFont(font(self.app, float(style.get("value_font", 9.0))))
            painter.drawText(r.adjusted(0, 0, -14, 0),
                             Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter, value)


def _build_settings(app, central):
    root = QFrame(central)
    root.setObjectName("GrooveSettings")
    root.hide()
    app.groove_settings_root = root
    lay = QVBoxLayout(root)
    lay.setContentsMargins(30, 20, 30, 18)
    lay.setSpacing(10)

    head = QHBoxLayout()
    head.setSpacing(8)
    strings = dict(getattr(getattr(app, "groove_skin", None), "strings", {}) or {})
    title = QLabel(strings.get("settings", "Settings"))
    title.setObjectName("GrooveSettingsTitle")
    title.setFont(font(app, float(settings_style(app).get("title_size", 21)),
                       QFont.Weight.DemiBold))
    head.addWidget(title)
    head.addStretch()
    close = QPushButton("×")
    close.setObjectName("GrooveIconButton")
    close.setFixedSize(28, 28)
    close.setFont(font(app, 12))
    close.setCursor(Qt.CursorShape.ArrowCursor)
    close.setFocusPolicy(Qt.FocusPolicy.NoFocus)
    close.clicked.connect(lambda: toggle_settings(app))
    head.addWidget(close)
    lay.addLayout(head)

    app.groove_settings_tabs = {}
    tabs = QHBoxLayout()
    tabs.setSpacing(4)
    for index, (name, _rows) in enumerate(app._bios_pages()):
        tab = QPushButton(name)
        tab.setObjectName("GrooveSettingsTab")
        tab.setFont(font(app, 9.5))
        tab.setCheckable(True)
        tab.setFlat(True)
        tab.setCursor(Qt.CursorShape.ArrowCursor)
        tab.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        tab.clicked.connect(lambda _c=False, i=index: set_settings_page(app, i))
        tabs.addWidget(tab)
        app.groove_settings_tabs[name] = tab
    tabs.addStretch()
    lay.addLayout(tabs)

    app.groove_settings_list = QListWidget()
    app.groove_settings_list.setObjectName("GrooveSettingsList")
    app.groove_settings_list.setItemDelegate(SettingsDelegate(app))
    app.groove_settings_list.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
    app.groove_settings_list.itemActivated.connect(app.on_setting_selected)
    app.groove_settings_list.itemClicked.connect(
        lambda item: (app.groove_settings_list.setCurrentItem(item),
                      app.on_setting_selected(item)))
    lay.addWidget(app.groove_settings_list, 1)

    hint = QLabel("Up / Down  move      Left / Right  page      Enter  change      Esc / F7  close")
    hint.setObjectName("GrooveHint")
    hint.setFont(font(app, float(settings_style(app).get("hint_size", 7.5))))
    lay.addWidget(hint)

    editor = QFrame(root)
    editor.setObjectName("GrooveEditor")
    editor.hide()
    app.groove_editor = editor
    el = QVBoxLayout(editor)
    el.setContentsMargins(16, 14, 16, 12)
    el.setSpacing(8)
    app.groove_editor_title = QLabel("")
    app.groove_editor_title.setObjectName("GrooveEditorTitle")
    app.groove_editor_title.setFont(font(app, 12, QFont.Weight.DemiBold))
    el.addWidget(app.groove_editor_title)
    app.groove_editor_list = QListWidget()
    app.groove_editor_list.setObjectName("GrooveEditorList")
    app.groove_editor_list.setFont(font(app, 9.5))
    app.groove_editor_list.itemActivated.connect(app._on_bios_choice)
    app.groove_editor_list.itemClicked.connect(
        lambda item: (app.groove_editor_list.setCurrentItem(item),
                      app._on_bios_choice(item)))
    el.addWidget(app.groove_editor_list, 1)
    app.groove_editor_text = QTextEdit()
    app.groove_editor_text.setObjectName("GrooveEditorText")
    app.groove_editor_text.setReadOnly(True)
    app.groove_editor_text.setFont(font(app, 8.5))
    app.groove_editor_text.hide()
    el.addWidget(app.groove_editor_text, 1)
    app.groove_editor_hint = QLabel("Up / Down  move      Enter  apply      Esc  back")
    app.groove_editor_hint.setObjectName("GrooveHint")
    app.groove_editor_hint.setFont(font(app, 7.5))
    el.addWidget(app.groove_editor_hint)


def place_settings(app):
    root = getattr(app, "groove_settings_root", None)
    central = app.centralWidget()
    if root is None or central is None:
        return
    root.setGeometry(0, 0, central.width(), central.height())
    editor = getattr(app, "groove_editor", None)
    if editor is not None and editor.isVisible():
        w = min(560, max(300, root.width() - 120))
        h = min(420, max(240, root.height() - 120))
        editor.setGeometry((root.width() - w) // 2, (root.height() - h) // 2, w, h)
        editor.raise_()


def refresh_settings_tabs(app):
    page = getattr(app, "_bios_page", 0)
    for index, name in enumerate(getattr(app, "groove_settings_tabs", {})):
        tab = app.groove_settings_tabs[name]
        tab.setChecked(index == page)
        tab.style().unpolish(tab)
        tab.style().polish(tab)


def set_settings_page(app, index):
    app._bios_page = index
    refresh_settings_tabs(app)
    app.update_settings_list()


def toggle_settings(app):
    root = getattr(app, "groove_settings_root", None)
    if root is None:
        return
    if app.show_settings:
        close_settings(app)
        return
    if app.window_mode in (2, 3):
        return
    if app.search_input.hasFocus():
        app.search_input.clearFocus()
    app.show_settings = True
    app._bios_page = 0
    refresh_settings_tabs(app)
    place_settings(app)
    root.show()
    root.raise_()
    app.update_settings_list()
    app.groove_settings_list.setFocus()
    app.groove_settings_list.setCurrentRow(0)


def close_settings(app):
    app._close_bios_editor()
    root = getattr(app, "groove_settings_root", None)
    if root is not None:
        root.hide()
    app.show_settings = False
    app.file_list.setFocus()


# ---------------------------------------------------------------- skin
def _ui_dirs():
    """Folders that may hold skins: next to the exe, UI/, and the source tree."""
    out = []
    try:
        from core import resource_candidates
        for candidate in resource_candidates("UI"):
            out.append(candidate if os.path.isdir(candidate) else os.path.dirname(candidate))
    except Exception:
        pass
    here = os.path.dirname(os.path.abspath(__file__))
    out.append(here)
    out.append(os.path.dirname(here))
    seen, unique = set(), []
    for path in out:
        if path and os.path.isdir(path) and path not in seen:
            seen.add(path)
            unique.append(path)
    return unique


def list_skins():
    """[(display_name, path)] for every *UI.zip in UI/ plus UI/skins/<name>/."""
    found = []
    seen = set()
    for base in _ui_dirs():
        try:
            names = sorted(os.listdir(base))
        except OSError:
            continue
        for name in names:
            low = name.lower()
            if low.endswith("_ui.zip"):
                display = name[:-7]
                path = os.path.join(base, name)
                if display.lower() not in seen:
                    seen.add(display.lower())
                    found.append((display, path))
        skins = os.path.join(base, "skins")
        if os.path.isdir(skins):
            for name in sorted(os.listdir(skins)):
                path = os.path.join(skins, name)
                if (os.path.isdir(path)
                        and os.path.isfile(os.path.join(path, "manifest.json"))
                        and name.lower() not in seen):
                    seen.add(name.lower())
                    found.append((name, path))
    return found


def _skin_source(app=None, name=None):
    want = (name or getattr(app, "skin_name", "") or "Groove").strip().lower()
    skins = list_skins()
    for display, path in skins:
        if display.lower() == want:
            return path
    # legacy names before the *_UI.zip convention
    for legacy in ("GrooveUI.zip",):
        try:
            from core import resource_candidates
            for candidate in resource_candidates("UI/" + legacy):
                if os.path.isfile(candidate):
                    return candidate
        except Exception:
            pass
    return None


def available(app=None, name=None):
    """True when the requested skin (or the saved one) exists."""
    return _skin_source(app, name) is not None


def skin_settings(app):
    skin = getattr(app, "groove_skin", None)
    return skin


def apply_window_options(app):
    """Apply manifest window behaviour (border, size, controls, opacity)."""
    skin = getattr(app, "groove_skin", None)
    if skin is None:
        return
    from PySide6.QtCore import Qt
    app.ui_drag_mode = getattr(skin, "drag_mode", "settings")
    visible = app.isVisible()
    if bool(app.windowFlags() & Qt.WindowType.FramelessWindowHint) != bool(skin.custom_border):
        app.setWindowFlag(Qt.WindowType.FramelessWindowHint, bool(skin.custom_border))
        if visible:
            # setWindowFlag hides the window; put it back in front afterwards
            app.show()
            app.raise_()
            app.activateWindow()
    if getattr(skin, "always_on_top", False):
        try:
            app._set_topmost(True)
        except Exception:
            pass
    try:
        app.setWindowOpacity(float(skin.opacity))
    except Exception:
        pass
    for wid, key in (("min", "minimize"), ("max", "maximize"), ("close", "close")):
        widget = app.groove_window.widget(wid)
        if widget is not None:
            widget.setVisible(bool(skin.controls.get(key, True)))


def toggle_nav(app):
    win = getattr(app, "groove_window", None)
    if win is None:
        return
    collapsed = not getattr(app, "groove_nav_collapsed", False)
    app.groove_nav_collapsed = collapsed
    win.set_collapsed(collapsed)
    host = getattr(app, "groove_folders_host", None)
    if host is not None:
        host.setVisible(not collapsed)


def _set_nav_active(app, key):
    for name, button in getattr(app, "groove_rail_buttons", {}).items():
        button.set_active(name == key)


# ---------------------------------------------------------------- tabs
def set_tab(app, key):
    app.groove_tab = key
    for name, button in getattr(app, "groove_tabs", {}).items():
        button.setChecked(name == key)
        button.style().unpolish(button)
        button.style().polish(button)
    apply_tab(app)


def apply_tab(app):
    """Songs = files, Albums = folders. Back / source rows stay in both."""
    if getattr(app, "ui_style", "") != "groove":
        return
    tab = getattr(app, "groove_tab", "songs")
    shown = 0
    for i in range(app.file_list.count()):
        item = app.file_list.item(i)
        data = item.data(Qt.ItemDataRole.UserRole)
        path = data.get("path") if isinstance(data, dict) else None
        if path in ("ACTION_BACK", "ACTION_EXPORT_M3U"):
            item.setHidden(False)
            continue
        if isinstance(data, dict) and data.get("is_source"):
            item.setHidden(False)
            shown += 1
            continue
        is_dir = isinstance(data, dict) and bool(data.get("is_dir"))
        hidden = (tab == "albums" and not is_dir) or (tab == "songs" and is_dir)
        item.setHidden(hidden)
        if not hidden:
            shown += 1
    sub = getattr(app, "groove_sub", None)
    if sub is not None:
        strings = dict(getattr(getattr(app, "groove_skin", None), "strings", {}) or {})
        items_text = str(strings.get("items", "{count} items")).format(count=shown)
        sort_text = str(strings.get("sort", "Sort: name"))
        sub.setText(f"{items_text}  ·  {sort_text}")


def toggle_shuffle(app):
    app.loop_mode = 0 if app.loop_mode == 3 else 3
    app._save_settings()
    sync(app)


def cycle_repeat(app):
    order = [0, 2, 1]
    try:
        app.loop_mode = order[(order.index(app.loop_mode) + 1) % len(order)]
    except ValueError:
        app.loop_mode = 0
    app._save_settings()
    sync(app)


# ---------------------------------------------------------------- folders
def refresh_folders(app):
    box = getattr(app, "groove_folders_box", None)
    if box is None:
        return
    while box.count():
        item = box.takeAt(0)
        widget = item.widget()
        if widget is not None:
            widget.deleteLater()
    app.groove_folders_count = len(getattr(app, "source_paths", []))
    app.groove_folder_labels = []
    for path in list(getattr(app, "source_paths", []))[:8]:
        text = str(path)
        label = QLabel(app.groove_font_family and text or text)
        label.setText(text)
        label.ensurePolished()
        label.setFixedWidth(198)
        label.setObjectName("GrooveFolder")
        label.setFont(font(app, 8))
        label.setToolTip(str(path))
        box.addWidget(label)
        app.groove_folder_labels.append(label)


# ---------------------------------------------------------------- build
def build(app):
    from UI import skin as skin_engine

    source = _skin_source(app)
    if source is None:
        raise FileNotFoundError("no *_UI.zip found in UI/ (or UI/skins/<name>)")
    win, skin = skin_engine.build_window(app, source)
    app.setCentralWidget(win)
    app.setAcceptDrops(True)
    app.groove_window = win
    app.groove_skin = skin
    app.groove_font_family = win.font_family
    app.groove_nav_collapsed = False
    app.groove_tab = "songs"
    app.left_frame = win.widget("nav")
    app.groove_nav = app.left_frame
    app.groove_rail = app.left_frame
    app.right_frame = win
    app.status_frame = win.widget("bottom")
    app.groove_title = win.widget("title")
    app.groove_sub = win.widget("sub")
    # controller-owned text holders; the skin labels are templates fed by the
    # binder ({title}, {meta}, ...), so main.py can keep writing here
    holder = QWidget(win)
    holder.hide()
    app.groove_data_holder = holder
    app.track_title = QLabel(holder)
    app.track_title.hide()
    app.meta_label = QLabel(holder)
    app.meta_label.hide()
    app.cover_label = win.widget("cover")
    app.progress_text = win.widget("progress")
    app.volume_text = win.widget("volume")
    app.min_btn = win.widget("min")
    app.close_btn = win.widget("close")

    # ---- tiles
    app.file_list = QListWidget()
    app.file_list.setObjectName("GrooveTiles")
    app.file_list.setViewMode(QListWidget.ViewMode.IconMode)
    app.file_list.setResizeMode(QListWidget.ResizeMode.Adjust)
    app.file_list.setMovement(QListWidget.Movement.Static)
    app.file_list.setWrapping(True)
    app.file_list.setUniformItemSizes(True)
    app.file_list.setSpacing(4)
    app.file_list.setIconSize(QSize(120, 120))
    app.file_list.setGridSize(QSize(132, 182))
    app.file_list.setSelectionMode(QListWidget.SelectionMode.SingleSelection)
    app.file_list.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
    app.file_list.setMouseTracking(True)
    app.file_list.setItemDelegate(TileDelegate(app))
    app.file_list.setCursor(Qt.CursorShape.ArrowCursor)
    app.file_list.itemDoubleClicked.connect(app.handle_selection)
    app.file_list.itemClicked.connect(lambda item: app.file_list.setCurrentItem(item))
    app.file_list.model().rowsInserted.connect(
        lambda *_: QTimer.singleShot(0, lambda: apply_tab(app)))
    win.slot("tiles").attach(app.file_list)

    # ---- search
    app.search_frame = QWidget()
    sf = QHBoxLayout(app.search_frame)
    sf.setContentsMargins(0, 0, 0, 0)
    app.search_input = QLineEdit()
    app.search_input.setObjectName("GrooveSearch")
    app.search_input.setFont(font(app, 8.5))
    app.search_input.setPlaceholderText("Search   (F8)")
    app.search_input.textChanged.connect(app.do_search)
    sf.addWidget(app.search_input)
    win.slot("search").attach(app.search_frame)

    # ---- tabs
    tabs_host = QWidget()
    th = QHBoxLayout(tabs_host)
    th.setContentsMargins(0, 0, 0, 0)
    th.setSpacing(18)
    app.groove_tabs = {}
    strings = dict(getattr(getattr(app, "groove_skin", None), "strings", {}) or {})
    for key, label in (("songs", strings.get("songs", "Songs")),
                       ("albums", strings.get("albums", "Albums"))):
        tab = QPushButton(label)
        tab.setObjectName("GrooveTab")
        tab.setFont(font(app, 10))
        tab.setCheckable(True)
        tab.setChecked(key == app.groove_tab)
        tab.setFlat(True)
        tab.setCursor(Qt.CursorShape.ArrowCursor)
        tab.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        tab.clicked.connect(lambda _checked=False, k=key: set_tab(app, k))
        th.addWidget(tab)
        app.groove_tabs[key] = tab
    th.addStretch()
    win.slot("tabs").attach(tabs_host)

    # ---- folders
    folders_host = QWidget()
    app.groove_folders_host = folders_host
    app.groove_folders_box = QVBoxLayout(folders_host)
    app.groove_folders_box.setContentsMargins(8, 0, 4, 0)
    app.groove_folders_box.setSpacing(1)
    app.groove_folder_labels = []
    refresh_folders(app)
    win.slot("folders").attach(folders_host)

    # ---- nav / transport actions
    app.groove_rail_buttons = {
        "library": win.widget("nav_library"),
        "history": win.widget("nav_history"),
        "most": win.widget("nav_most"),
        "all": win.widget("nav_all"),
        "settings": win.widget("nav_settings"),
    }
    win.widget("nav_library").set_active(True)
    win.bind_actions(_dispatch_table(app))

    # one timer for the whole window: every 40 ms the binder swaps {title} /
    # {currentTime} and the visualizer pulls one spectrum frame
    tick = QTimer(win)
    tick.setInterval(40)

    def _on_tick():
        values = binder_values(app)
        win.set_vars(values)
        win.set_playing(values["playing"])
        win.tick()

    tick.timeout.connect(_on_tick)
    tick.start()
    app.groove_tick = tick

    # ---- hidden parts the controller expects
    app.left_stack = QStackedWidget()
    app.left_stack.hide()
    app.browser_label = QLabel("")
    app.browser_label.hide()
    app.path_label = QLabel("")
    app.path_label.hide()
    app.settings_list = QListWidget()
    app.settings_list.setFont(app.dos_font)
    app.settings_list.hide()
    app.settings_list.itemActivated.connect(app.on_setting_selected)
    app.keys_label = QLabel("")
    app.keys_label.hide()
    app.mini_keys_label = QLabel("")
    app.mini_keys_label.hide()
    app.track_status = QLabel("")
    app.track_status.hide()
    app.loop_label = QLabel("")
    app.loop_label.hide()
    app.audio_level_frame = QFrame()
    app.audio_level_frame.hide()
    from main import TextEQWidget
    eq = QVBoxLayout(app.audio_level_frame)
    eq.setContentsMargins(0, 0, 0, 0)
    app.text_eq = TextEQWidget(app.audio_level_frame, app.accent_color)
    eq.addWidget(app.text_eq)

    _build_settings(app, win)
    app.groove_settings_root.hide()
    app.groove_title.setText(_view_title(app))
    apply_theme(app)
    apply_window_options(app)


def _fmt_time(ms):
    try:
        ms = max(0, int(ms))
    except (TypeError, ValueError):
        return "00:00"
    seconds = ms // 1000
    return f"{seconds // 60:02d}:{seconds % 60:02d}"


def binder_values(app):
    """Everything a skin label may reference as {name}."""
    engine = getattr(app, "audio_engine", None)
    try:
        pos, total = engine.get_time() if engine is not None else (-1, -1)
    except Exception:
        pos, total = -1, -1
    playing = bool(engine.is_playing()) if engine is not None else False
    paused = False
    try:
        paused = bool(engine.is_paused()) if engine is not None else False
    except Exception:
        paused = False
    if playing:
        status = "Playing"
    elif paused:
        status = "Paused"
    elif getattr(app, "current_file_path", None):
        status = "Stopped"
    else:
        status = "Stopped"
    try:
        index = app.file_list.currentRow() + 1 if app.file_list.count() else 0
    except Exception:
        index = 0
    try:
        count = app.file_list.count()
    except Exception:
        count = 0
    try:
        volume = app.volume_text.value()
    except Exception:
        volume = 0
    loop = getattr(app, "loop_mode_names", ["OFF"])[getattr(app, "loop_mode", 0)]
    return {
        "title": app.track_title.text() or "—",
        "meta": app.meta_label.text(),
        "status": status,
        "time": _fmt_time(pos),
        "currentTime": _fmt_time(pos),
        "total": _fmt_time(total),
        "totalTime": _fmt_time(total),
        "index": index,
        "count": count,
        "volume": volume,
        "loop": loop,
        "playing": playing,
    }


def _dispatch_table(app):
    """Action name -> controller function. Namespaced names are the public API."""
    table = {
        # player.*
        "player.togglePlay": app.toggle_pause,
        "player.next": app.play_next_in_list,
        "player.prev": app._tray_prev,
        "player.shuffle": lambda: toggle_shuffle(app),
        "player.repeat": lambda: cycle_repeat(app),
        "player.volumeUp": lambda: app.adjust_volume(1),
        "player.volumeDown": lambda: app.adjust_volume(-1),
        # ui.*
        "ui.back": app.go_back,
        "ui.toggleSettings": app.toggle_settings_page,
        "ui.toggleNav": lambda: toggle_nav(app),
        "ui.search": lambda: (app.search_input.setFocus(), app.search_input.selectAll()),
        # nav.*
        "nav.library": lambda: (_set_nav_active(app, "library"), app.show_source_list()),
        "nav.history": lambda: (_set_nav_active(app, "history"), app.show_history_list()),
        "nav.most": lambda: (_set_nav_active(app, "most"), app.show_most_played_list()),
        "nav.all": lambda: (_set_nav_active(app, "all"), app.show_all_songs_list()),
        # app.*
        "app.minimize": app.minimize_to_tray,
        "app.maximize": lambda: (app.showNormal() if app.isMaximized() else app.showMaximized()),
        "app.close": app.close,
    }
    # legacy short names, so older skins keep working
    table.update({
        "library": table["nav.library"],
        "history": table["nav.history"],
        "most": table["nav.most"],
        "all": table["nav.all"],
        "settings": table["ui.toggleSettings"],
        "back": table["ui.back"],
        "minimize": table["app.minimize"],
        "maximize": table["app.maximize"],
        "close": table["app.close"],
        "play": table["player.togglePlay"],
        "next": table["player.next"],
        "prev": table["player.prev"],
        "shuffle": table["player.shuffle"],
        "repeat": table["player.repeat"],
    })
    return table


def _view_title(app):
    d = app.current_dir
    if not d:
        return "Library"
    if d == "HISTORY":
        return "History"
    if d == "MOST_PLAYED":
        return "Most Played"
    if d == "ALL_SONGS":
        return "All Songs"
    if d.startswith("FAVORITES:"):
        return "Favorites " + d.split(":", 1)[1]
    name = os.path.basename(str(d).rstrip("\\/"))
    return name or str(d)


def sync(app):
    win = getattr(app, "groove_window", None)
    if win is None:
        return
    try:
        title = _view_title(app)
        if getattr(app, "groove_title", None) is not None:
            if app.groove_title.text() != title:
                app.groove_title.setText(title)
        win.refresh()
    except Exception:
        pass
    if len(getattr(app, "source_paths", [])) != getattr(app, "groove_folders_count", -1):
        refresh_folders(app)


def apply_theme(app):
    win = getattr(app, "groove_window", None)
    if win is None:
        return
    win.apply_theme()
    pal = palette(app)
    fam = win.font_family
    field_bg = "rgba(0,0,0,0.06)" if pal["light"] else "rgba(255,255,255,0.10)"
    settings_bg = settings_style(app).get("background") or pal.get("settings_bg")
    editor_bg = "#FFFFFF" if pal["light"] else "rgba(18, 18, 24, 1.0)"
    app.setStyleSheet(f"""
        QLineEdit#GrooveSearch {{
            background: {field_bg};
            border: 1px solid {pal['line']};
            padding: 4px 8px; color: {pal['text']};
            font-family: "{fam}"; font-size: 8.5pt;
        }}
        QListWidget#GrooveTiles {{ background: transparent; border: none; outline: none; }}
        QListWidget#GrooveTiles QScrollBar:vertical {{
            background: transparent; width: 8px; margin: 0;
        }}
        QListWidget#GrooveTiles QScrollBar::handle:vertical {{
            background: {'rgba(0,0,0,0.22)' if pal['light'] else 'rgba(255,255,255,0.22)'};
            min-height: 30px;
        }}
        QListWidget#GrooveTiles QScrollBar::add-line:vertical,
        QListWidget#GrooveTiles QScrollBar::sub-line:vertical {{ height: 0; }}
        QLabel#GrooveFolder {{ color: {pal['sub']}; font-family: "{fam}"; }}
        QPushButton#GrooveTab {{
            background: transparent; border: none; border-bottom: 2px solid transparent;
            color: {pal['sub']}; padding: 4px 2px 5px 2px;
            font-family: "{fam}"; font-size: 10pt;
        }}
        QPushButton#GrooveTab:checked {{
            color: {pal['text']}; border-bottom: 2px solid {pal['accent']};
        }}
        QFrame#GrooveSettings {{ background: {settings_bg}; }}
        QLabel#GrooveSettingsTitle {{ color: {pal['text']}; font-family: "{fam}"; }}
        QLabel#GrooveHint {{ color: {pal['sub']}; font-family: "{fam}"; }}
        QPushButton#GrooveSettingsTab {{
            background: transparent; border: none; border-bottom: 2px solid transparent;
            color: {pal['sub']}; padding: 5px 4px 6px 4px; font-family: "{fam}";
        }}
        QPushButton#GrooveSettingsTab:checked {{
            color: {pal['text']}; border-bottom: 2px solid {pal['accent']};
        }}
        QPushButton#GrooveIconButton {{
            background: transparent; border: none; color: {pal['sub']}; font-family: "{fam}";
        }}
        QListWidget#GrooveSettingsList, QListWidget#GrooveEditorList {{
            background: transparent; border: none; outline: none;
        }}
        QFrame#GrooveEditor {{
            background: {editor_bg}; border: 1px solid {pal['line']};
        }}
        QLabel#GrooveEditorTitle {{ color: {pal['text']}; font-family: "{fam}"; }}
        QTextEdit#GrooveEditorText {{
            background: transparent; border: none; color: {pal['text']};
        }}
    """)
