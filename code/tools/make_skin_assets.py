# SPDX-License-Identifier: GPL-3.0-or-later
"""Generate the sprite sheets used by UI/skins/groove.

    python tools/make_skin_assets.py

Writes UI/skins/groove/assets/buttons.png: 24x24 frames, one row per state
(normal / hover / pressed / disabled), so layout.json can slice it with
"frames": {"normal": [0,0,24,24], ...}.
"""
from __future__ import annotations

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from PySide6.QtGui import QColor, QPainter, QPixmap
from PySide6.QtWidgets import QApplication

OUT = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                   "UI", "skins", "groove", "assets", "buttons.png")

STATES = [
    ("normal", QColor(255, 255, 255, 0)),
    ("hover", QColor(255, 255, 255, 16)),
    ("pressed", QColor(255, 255, 255, 30)),
    ("disabled", QColor(255, 255, 255, 6)),
]


def main():
    app = QApplication.instance() or QApplication([])
    pm = QPixmap(24, 24 * len(STATES))
    pm.fill(QColor(0, 0, 0, 0))
    p = QPainter(pm)
    for i, (name, fill) in enumerate(STATES):
        y = i * 24
        p.fillRect(0, y, 24, 24, fill)
        if name == "disabled":
            p.setPen(QColor(255, 255, 255, 8))
            p.drawRect(0, y, 23, 23)
    p.end()
    os.makedirs(os.path.dirname(OUT), exist_ok=True)
    pm.save(OUT)
    print("wrote", OUT, os.path.getsize(OUT), "bytes")


if __name__ == "__main__":
    main()
