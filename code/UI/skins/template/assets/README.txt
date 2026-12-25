assets/ for the Groove skin
===========================

buttons.png   24x24 sprite frames, one row per state:
              row 0 normal, row 1 hover, row 2 pressed, row 3 disabled.
              layout.json slices it with
              "frames": {"normal": [0,0,24,24], "hover": [0,24,24,24],
                         "pressed": [0,48,24,24], "disabled": [0,72,24,24]}

Add fonts / masks / cover placeholders here. layout.json may also point at any
image in this folder through "sprite": {"image": "name.png", ...}.
