# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 999jjkl
"""ui_api.py — the contract between the player controller and a UI module.

There are two layouts:

    UI/ClassicUI.py   the DOS layout (plain Python)
    UI/GrooveUI.py    the Groove layout, built from a declarative skin
    UI/skin.py        manifest.json / layout.json / assets engine (reads UI/*_UI.zip)

The skin layer has three runtime pieces:

    action dispatcher   layout "action" -> controller function (player.togglePlay, ...)
    data binder         {title} {meta} {time} {status} ... refreshed every 40 ms
    visualizer          type "visualizer" pulls audio_engine.get_spectrum(bars)

`main.MusicRoom` is the controller: it owns playback, data, key handling and
the settings overlay. A UI module only builds widgets and calls back into the
controller. Neither UI module imports `audio` (the engine) directly; the engine
is reached through `app.audio_engine` (an audio.AudioEngine instance).

A UI module must expose:

    build(app) -> None
        Create the central widget and the attributes below.

    apply_theme(app) -> None        (optional)
        Re-apply colours after a theme change.

The controller's `_after_build()` and the rest of main.py expect these
attributes to exist after build():

    file_list            QListWidget   the browsable list / tile grid
    settings_list        QListWidget   reparented into the BIOS overlay
    left_frame           QWidget       the nav pane / left column (F4)
    right_frame          QWidget       the main content
    left_stack           QStackedWidget (classic only; may be hidden)
    browser_label        QLabel
    path_label           QLabel
    track_title          ScrollingLabel
    meta_label           QLabel
    cover_label          QLabel
    progress_text        TextBar-like (setValue/value/text/setText)
    volume_text          TextBar-like
    track_status         QLabel
    loop_label           QLabel
    status_frame         QFrame
    keys_label           QLabel
    mini_keys_label      QLabel
    audio_level_frame    QFrame containing text_eq
    text_eq              TextEQWidget
    search_input         QLineEdit
    search_frame         QFrame
    min_btn, close_btn   QPushButton

The UI may call these controller methods (and nothing private to the engine):

    file browsing : show_source_list, show_directory, show_favorites_list,
                    show_history_list, show_most_played_list, show_all_songs_list,
                    show_cue_list, show_m3u_list, go_back, refresh_current_directory
    playing       : play_file(track), toggle_pause, play_next_in_list, _tray_prev,
                    handle_selection(item), seek_relative(ms), adjust_volume(n),
                    set_position_ratio(r)
    state         : current_dir, current_track_info, current_file_path,
                    source_paths, favorites, loop_mode, loop_mode_names,
                    window_mode, show_cover_art, show_track_meta, ui_style
    settings      : toggle_settings_page, toggle_ui_style, cycle_theme,
                    toggle_left_visibility, update_settings_list
    window        : minimize_to_tray, close, set_normal_mode

The engine (audio.AudioEngine) stays behind the controller: `is_playing()`,
`is_paused()`, `get_time()`, `get_level()`, `get_spectrum_bands()`,
`set_volume()`, `set_position()`. A UI reads those; it must not create
backends, threads or decoders of its own.
"""
from __future__ import annotations

from typing import Protocol


class UIModule(Protocol):
    """What main.py expects from ClassicUI / GrooveUI."""

    def build(self, app) -> None: ...

    def apply_theme(self, app) -> None: ...


class PlayerAPI(Protocol):
    """The controller surface a UI module may use (see the module docstring)."""

    ui_style: str

    def play_file(self, track) -> None: ...
    def toggle_pause(self) -> None: ...
    def play_next_in_list(self) -> None: ...
    def handle_selection(self, item) -> None: ...
    def go_back(self) -> None: ...
    def show_source_list(self) -> None: ...
    def show_directory(self, path: str) -> None: ...
    def show_history_list(self) -> None: ...
    def show_most_played_list(self) -> None: ...
    def show_all_songs_list(self) -> None: ...
    def do_search(self) -> None: ...
    def toggle_settings_page(self) -> None: ...
    def minimize_to_tray(self) -> None: ...
