# SPDX-License-Identifier: GPL-3.0-or-later
"""Validate a skin (folder or zip) and render a preview image.

    python tools/check_skin.py UI/skins/template
    python tools/check_skin.py UI/my_skin.zip

Checks the manifest/layout schema, sprite frames and assets, prints a summary,
and writes <path>.preview.png next to the skin using the offscreen platform.
"""
from __future__ import annotations

import json
import os
import sys
import zipfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtGui import QFontDatabase, QPixmap  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

from UI import skin as skin_engine  # noqa: E402

KNOWN_TYPES = {"panel", "label", "button", "image", "progress", "volume", "slot", "visualizer"}
KNOWN_ACTIONS = {
    "library", "history", "most", "all", "settings", "back",
    "play", "prev", "next", "shuffle", "repeat", "minimize", "maximize", "close",
}
REQUIRED_IDS = {
    "file_list": None,  # filled by the layout module, not the skin
    "nav": "panel", "title": "label", "sub": "label", "track": "label",
    "meta": "label", "cover": "image", "progress": "progress",
    "volume": "volume", "min": "button", "close": "button",
}


class FakeApp:
    accent_color = "#00D4FF"
    bg_color = "#2C2C34"
    ui_style = "groove"
    loop_mode = 0


def _read_zip_json(path, name):
    with zipfile.ZipFile(path) as z:
        return json.loads(z.read(name).decode("utf-8"))


def check(path):
    errors, warnings = [], []
    if not os.path.exists(path):
        print("missing:", path)
        return 1

    if path.lower().endswith(".zip"):
        with zipfile.ZipFile(path) as z:
            names = set(z.namelist())
        for required in ("manifest.json", "layout.json"):
            if required not in names:
                errors.append(f"zip is missing {required}")
        try:
            manifest = _read_zip_json(path, "manifest.json")
            layout = _read_zip_json(path, "layout.json")
        except Exception as exc:
            errors.append(f"cannot read json: {exc}")
            manifest, layout = {}, {}
    else:
        for required in ("manifest.json", "layout.json"):
            if not os.path.isfile(os.path.join(path, required)):
                errors.append(f"folder is missing {required}")
        try:
            manifest = json.loads(open(os.path.join(path, "manifest.json"),
                                       encoding="utf-8").read())
            layout = json.loads(open(os.path.join(path, "layout.json"),
                                     encoding="utf-8").read())
        except Exception as exc:
            errors.append(f"cannot read json: {exc}")
            manifest, layout = {}, {}

    print(f"skin      : {path}")
    print(f"name      : {manifest.get('name', '?')}")
    win = manifest.get("window", {})
    print(f"window    : {win.get('width', 900)}x{win.get('height', 600)} "
          f"irregular={win.get('irregular', True)} hide_mouse={manifest.get('hide_mouse', False)}")
    print(f"theme     : {manifest.get('theme', {})}")
    window_count = win.get("count", 1)
    if window_count not in (1, None):
        warnings.append(f"window.count={window_count}: only one window is opened today")

    widgets = layout.get("widgets", [])
    print(f"widgets   : {len(widgets)}")
    ids = {}
    for spec in widgets:
        wid = spec.get("id")
        kind = spec.get("type", "panel")
        rect = spec.get("rect")
        if not wid:
            errors.append("a widget has no id")
            continue
        if wid in ids:
            errors.append(f"duplicate id: {wid}")
        ids[wid] = spec
        if kind not in KNOWN_TYPES:
            errors.append(f"{wid}: unknown type {kind!r}")
        if not (isinstance(rect, list) and len(rect) == 4):
            errors.append(f"{wid}: rect must be [x, y, w, h]")
        elif any(not isinstance(v, (int, float)) for v in rect):
            errors.append(f"{wid}: rect values must be numbers")
        action = spec.get("action")
        if action and "." in action:
            pass
        elif action and action not in KNOWN_ACTIONS:
            warnings.append(f"{wid}: unknown action {action!r}")
        sprite = spec.get("sprite") or {}
        image = sprite.get("image")
        if image:
            if path.lower().endswith(".zip"):
                with zipfile.ZipFile(path) as z:
                    has = ("assets/" + image) in z.namelist()
            else:
                has = os.path.isfile(os.path.join(path, "assets", image))
            if not has:
                errors.append(f"{wid}: sprite image missing: assets/{image}")
            frames = sprite.get("frames") or {}
            for state in ("normal", "hover", "pressed", "disabled"):
                if state not in frames:
                    warnings.append(f"{wid}: sprite has no {state} frame")
    print(f"slots     : {sorted(k for k, v in ids.items() if v.get('type') == 'slot')}")
    print(f"actions   : {sorted({v.get('action') for v in ids.values() if v.get('action')})}")

    for wid, kind in REQUIRED_IDS.items():
        if kind is None:
            continue
        if wid in ids and ids[wid].get("type") != kind:
            warnings.append(f"{wid}: expected type {kind}, got {ids[wid].get('type')}")

    for message in errors:
        print("ERROR  ", message)
    for message in warnings:
        print("WARN   ", message)
    if errors:
        print("result    : FAILED")
        return 1

    try:
        app = QApplication.instance() or QApplication([])
        for font in (r"C:\Windows\Fonts\msyh.ttc", r"C:\Windows\Fonts\segoeui.ttf"):
            if os.path.isfile(font):
                QFontDatabase.addApplicationFont(font)
        skin = skin_engine.load(path)
        win = skin_engine.SkinWindow(FakeApp(), skin)
        win.show()
        app.processEvents()
        out = path + ".preview.png"
        pm = win.grab()
        pm.save(out)
        print(f"preview   : {out} ({pm.width()}x{pm.height()})")
        win.close()
    except Exception as exc:
        print("preview   : FAILED", exc)
        return 1

    print("result    : OK")
    return 0


if __name__ == "__main__":
    if len(sys.argv) < 2:
        print(__doc__)
        sys.exit(2)
    sys.exit(check(sys.argv[1]))
