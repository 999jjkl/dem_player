# SPDX-License-Identifier: GPL-3.0-or-later
"""Pack a skin folder into a zip the player can read.

    python tools/make_skin_zip.py                      # groove -> UI/GrooveUI.zip
    python tools/make_skin_zip.py UI/skins/template    # -> UI/template.zip
    python tools/make_skin_zip.py UI/skins/x UI/x.zip  # explicit output

The zip keeps manifest.json / layout.json / assets at its root.
"""
from __future__ import annotations

import os
import sys
import zipfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def pack(src, out):
    if not os.path.isdir(src):
        print("missing", src)
        return 1
    os.makedirs(os.path.dirname(os.path.abspath(out)) or ".", exist_ok=True)
    if os.path.exists(out):
        os.remove(out)
    count = 0
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
        for base, _dirs, files in os.walk(src):
            for name in sorted(files):
                if name.endswith((".pyc", ".preview.png")):
                    continue
                full = os.path.join(base, name)
                rel = os.path.relpath(full, src).replace("\\", "/")
                z.write(full, rel)
                count += 1
    print(f"wrote {out} ({count} files, {os.path.getsize(out)} bytes)")
    return 0


def main(argv):
    if len(argv) >= 3:
        src, out = argv[1], argv[2]
    elif len(argv) == 2:
        src = argv[1]
        out = os.path.join(ROOT, "UI", os.path.basename(os.path.normpath(src)) + ".zip")
    else:
        src = os.path.join(ROOT, "UI", "skins", "groove")
        out = os.path.join(ROOT, "UI", "GrooveUI.zip")
    return pack(src, out)


if __name__ == "__main__":
    sys.exit(main(sys.argv))
