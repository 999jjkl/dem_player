# dem_player skin template

A skin is a folder (or a zip) that tells the player where to draw the Groove
layout. No code is involved: buttons, labels, the player bar and the tile grid
come from `manifest.json` + `layout.json` + images in `assets/`.

```
manifest.json   name, window size, cursor policy, theme colours
layout.json     every widget: rect, z-index, sprite, action
assets/         sprite sheets (buttons.png: normal / hover / pressed / disabled)
```

The player scans **`UI\`** for every **`*_UI.zip`** next to `dem_player.exe`
(and `UI/skins/<name>/` when running from source). Name your package
`MySkin_UI.zip` and it shows up as **MySkin** in Settings → General → UI Style
(the row cycles Classic → every skin). If the saved skin is missing, the player
falls back to Classic.

The zip keeps `manifest.json` / `layout.json` / `assets/` at its root.

## 1. Make your own

```powershell
Copy-Item UI\skins\template UI\skins\my_skin -Recurse
# edit UI\skins\my_skin\manifest.json   (name, size, hide_mouse, colours)
# edit UI\skins\my_skin\layout.json     (widgets and positions)
python tools\make_skin_zip.py UI\skins\my_skin UI\my_skin.zip
```

Test it without touching the real skin:

```powershell
python tools\check_skin.py UI\my_skin.zip
# -> prints a summary and writes UI\my_skin.zip.preview.png
```

To install it, back up the original and copy yours over it:

```powershell
Copy-Item UI\GrooveUI.zip UI\GrooveUI.original.zip
Copy-Item UI\my_skin.zip UI\GrooveUI.zip
```

## 2. manifest.json

| Key | Type | Meaning |
|---|---|---|
| `name` | string | shown in the log |
| `window.width` / `height` | int | canvas size in pixels (initial window size) |
| `window.resizable` | bool | `true` lets the user resize the window; widget rects scale proportionally |
| `window.min_size` | `[w, h]` | smallest size when `resizable` is true |
| `window.custom_border` | bool | `true` = frameless with the skin's own border; `false` = the native Windows frame |
| `window.controls` | object | `{"minimize": true, "maximize": true, "close": true}` — hide a button by setting it to `false` (uses the `min` / `max` / `close` widgets) |
| `window.always_on_top` | bool | keep the window above others |
| `window.opacity` | number | `0.2` – `1.0`; window opacity |
| `window.irregular` | bool | `true` = frameless / transparent window, `false` = solid rectangle |
| `window.count` | int | reserved for skins that want extra windows; the player currently opens one main window |
| `window.drag` | where the window can be dragged: `"always"` (any empty area, default), `"top"` (top 40 px), `"settings"` (only while the settings page is open), `"never"` |
| `background` | colour | window fill; use `rgba(0,0,0,0)` for a see-through (aero) window |
| `theme.font` | string | preferred font family |
| `theme.text` | colour | primary text |
| `theme.sub` | colour | secondary text |
| `theme.line` | colour | separators |
| `theme.accent` | string | `app.accent_color` = follow the player theme |
| `hide_mouse` | bool | `true` hides the pointer (like Classic), `false` keeps it visible |

Colours accept `#rgb`, `#rrggbb`, `rgba(r,g,b,a)` and colour names.

Keys starting with `_` (for example `_readme`) are ignored by the engine, so
you can leave notes in the JSON.

## 3. layout.json

```json
{
  "canvas": {"width": 900, "height": 600},
  "widgets": [
    {"id": "nav", "type": "panel", "rect": [0, 0, 232, 512], "z": 0,
     "style": {"fill": "rgba(8,8,11,0.66)", "border_right": "rgba(255,255,255,0.08)"}},

    {"id": "nav_library", "type": "button", "rect": [8, 52, 216, 36], "z": 2,
     "glyph": "home", "text": "Library", "action": "library",
     "collapsed_rect": [0, 52, 56, 36],
     "sprite": {"image": "buttons.png", "frames": {
        "normal": [0, 0, 24, 24], "hover": [0, 24, 24, 24],
        "pressed": [0, 48, 24, 24], "disabled": [0, 72, 24, 24]}}},

    {"id": "tiles", "type": "slot", "rect": [250, 122, 632, 384], "z": 1}
  ]
}
```

### Widget fields

| Field | Meaning |
|---|---|
| `id` | unique name; the player looks some of them up (`nav`, `title`, `sub`, `track`, `meta`, `cover`, `progress`, `volume`, `min`, `close`) |
| `type` | `panel` `label` `button` `image` `progress` `volume` `slot` |
| `rect` | `[x, y, w, h]` on the canvas |
| `z` | stacking order, higher is on top |
| `text` / `font.size` / `font.weight` / `color` | label text and style (`color`: `text` `sub` `accent` `line`) |
| `glyph` | button icon drawn by the engine: `home` `clock` `bars` `disc` `gear` `back` `min` `close` `more` `play` `prev` `next` `shuffle` `repeat` |
| `action` | what the button does (see below) |
| `style` | `fill`, `fill_hover`, `fill_pressed`, `border`, `border_width`, `circle`, `active_bar` |
| `sprite` | `image` in `assets/` + `frames` per state; the frame is stretched to `rect` |
| `collapsed_rect` | geometry used when the nav is collapsed (F4) |
| `hide_when_collapsed` | hide this widget when the nav is collapsed |
| `hide_text_when_collapsed` | buttons show only their glyph when collapsed |
| `dynamic` | `"playpause"` on a `glyph: play` button — it draws pause bars while music plays |

### Types

| Type | What it draws |
|---|---|
| `panel` | flat fill / border |
| `label` | text (`text`, `font`, `color`, `align`: `left` `center` `right`) |
| `button` | sprite or fill + glyph + text; hover / pressed / disabled states |
| `image` | sprite, or a picture supplied by the player (the cover) |
| `progress` | the scrubber; the player feeds it position and time labels |
| `volume` | the volume bar; the player feeds it 0-100 |
| `visualizer` | live spectrum: `style.mode` = `bars` or `wave`, `bars`, `gap`, `line_width` |
| `slot` | a hole the player fills with a real widget (tile list, search, tabs, folders) |

### Slots the player fills

| `id` | Content |
|---|---|
| `tiles` | the tile list (album covers) |
| `search` | the search box |
| `tabs` | Songs / Albums buttons |
| `folders` | the music folder list |

Any other slot stays empty; you can use it to reserve space.

### Actions

| Action | Result |
|---|---|
| `library` `history` `most` `all` | switch the list |
| `settings` | open the Groove settings page |
| `back` | go up one level |
| `play` `prev` `next` | transport |
| `shuffle` `repeat` | toggle random / cycle off-list-single |
| `minimize` `maximize` `close` | window buttons |

## 4. Live text (data binder)

Label text is a template. Once every frame (40 ms) the player replaces:

| Variable | Value |
|---|---|
| `{title}` | current track title |
| `{meta}` | artist / album / track number line |
| `{status}` | `Playing` / `Paused` / `Stopped` |
| `{time}` `{currentTime}` | position, `mm:ss` |
| `{total}` `{totalTime}` | length, `mm:ss` |
| `{index}` `{count}` | row in the list / number of rows |
| `{volume}` | 0-100 |
| `{loop}` | `OFF` / `LIST` / `SINGLE` / `RANDOM` |

```json
{"id": "track", "type": "label", "rect": [88, 532, 250, 22], "text": "{title}"},
{"id": "clock", "type": "label", "rect": [700, 10, 60, 16], "text": "{time}"}
```

The visualizer pulls one FFT frame per tick from `audio_engine.get_spectrum(bars)`.

## 5. Actions

`action` is dispatched through a registry; namespaced names are the public API
(short legacy names such as `play` still work).

| Action | Result |
|---|---|
| `player.togglePlay` `player.next` `player.prev` | transport |
| `player.shuffle` `player.repeat` | random / repeat |
| `player.volumeUp` `player.volumeDown` | volume ±1 |
| `nav.library` `nav.history` `nav.most` `nav.all` | switch list |
| `ui.toggleSettings` `ui.back` `ui.toggleNav` `ui.search` | UI |
| `app.minimize` `app.maximize` `app.close` | window |

## 6. Settings page style

`manifest.json` may style the settings page the skin opens:

```json
"settings": {
  "background": "rgba(10, 10, 14, 0.985)",
  "row_height": 40,
  "row_font": 9.5,
  "value_font": 9.0,
  "title_size": 21,
  "hint_size": 7.5
}
```

## 7. Strings (optional)

Localise the tab labels, the count line and the settings title:

```json
"strings": {
  "songs": "歌曲", "albums": "專輯",
  "items": "{count} 首", "sort": "排序：名稱",
  "settings": "設定"
}
```

Defaults are `Songs` / `Albums` / `{count} items` / `Sort: name` / `Settings`.

## 8. assets

`buttons.png` is 24 x 24 frames, one row per state:

| Row | State |
|---|---|
| 0 | normal |
| 1 | hover |
| 2 | pressed |
| 3 | disabled |

Because the frame is stretched to the button rect, a flat translucent fill is
enough. Add your own images here and reference them from `sprite.image`.

## 9. Notes

- The canvas is 900 x 600 by default; if you change `window.width/height`, move
  the widgets and the slots with it.
- The accent colour comes from the player theme (`theme.accent:
  "app.accent_color"`), so every built-in theme works with your skin.
- There is no scripting layer. Anything dynamic (now playing, progress, volume,
  cover, list contents) is fed through the slots and the bound widget ids.
- If the saved skin is missing or unreadable, the player starts in Classic and logs it.
- `resizable: true` scales every widget rect with the window; slots (tiles,
  search, tabs) grow with it. It is a proportional stretch, not a reflow.
- `custom_border: false` hands the title bar back to Windows; the skin's
  `min` / `max` / `close` buttons can be hidden with `controls`.

---

## 中文摘要

- 命名用 `XXX_UI.zip`（例如 `MySkin_UI.zip`）放進 `UI\`；播放器會自動找到，Settings → General → UI Style 會在 Classic 與所有 skin 之間循環
- 複製 `UI\skins\template` → 改 `manifest.json` / `layout.json` → `python tools\make_skin_zip.py UI\skins\my_skin UI\MySkin_UI.zip`
- 用 `python tools\check_skin.py UI\my_skin.zip` 檢查並產生預覽圖
- 安裝：把 `MySkin_UI.zip` 放進 `UI\` 即可，不用覆蓋其他 skin
- 視窗選項：`resizable`、`min_size`、`custom_border`、`controls`（min/max/close）、`always_on_top`、`opacity`、`hide_mouse`
- 找不到存檔的 skin 時會退回 Classic
- 畫布預設 900×600；`slot` 是播放器放磚清單／搜尋框／分頁／資料夾的位置
- 沒有 Lua／腳本；按鈕行為由 `action` 決定，游標由 `hide_mouse` 決定
- 找不到 zip 時播放器會退回 Classic
