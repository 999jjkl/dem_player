# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 999jjkl
"""ClassicUI.py — the classic (DOS) layout for dem_player.

`build(app)` creates the widgets and binds them to the controller (MusicRoom).
The controller owns playback, data and key handling; this module only builds
the left file list, the right player panel and the hidden parts both layouts
share. See ui_api.py for the contract.
"""
from PySide6.QtCore import Qt
from PySide6.QtGui import QFont
from PySide6.QtWidgets import (
    QFrame, QHBoxLayout, QLabel, QLineEdit, QListWidget, QPushButton, QSizePolicy,
    QStackedWidget, QVBoxLayout, QWidget,
)


def build(app):
    from main import UI_FONT_PT, ScrollingLabel, TextBar, TextEQWidget

    central = QWidget()
    app.setCentralWidget(central)
    central.setObjectName("MainPlayerFrame")
    app.setAcceptDrops(True)

    main_layout = QHBoxLayout(central)
    main_layout.setContentsMargins(8, 8, 8, 8)
    main_layout.setSpacing(8)

    app.left_frame = QFrame()
    left_layout = QVBoxLayout(app.left_frame)
    left_layout.setContentsMargins(0, 0, 0, 0)
    left_layout.setSpacing(0)

    app.left_stack = QStackedWidget()
    app.left_stack.setFont(app.dos_font)
    app.left_stack.setStyleSheet("background: transparent;")

    app.file_page = QWidget()
    file_layout = QVBoxLayout(app.file_page)
    file_layout.setContentsMargins(2, 2, 2, 2)
    file_layout.setSpacing(2)
    app.browser_label = QLabel("FILE BROWSER")
    app.browser_label.setFont(app.dos_font)
    file_layout.addWidget(app.browser_label)
    app.file_list = QListWidget()
    app.file_list.setFont(app.dos_font)
    app.file_list.setSelectionMode(QListWidget.SelectionMode.SingleSelection)
    app.file_list.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
    file_layout.addWidget(app.file_list)
    app.path_label = QLabel("-")
    app.path_label.setFont(app.dos_font)
    app.path_label.setStyleSheet("border: none; padding: 2px;")
    file_layout.addWidget(app.path_label)
    app.file_page.setStyleSheet("background: transparent;")
    app.left_stack.addWidget(app.file_page)

    app.settings_page = QWidget()
    settings_layout = QVBoxLayout(app.settings_page)
    settings_layout.setContentsMargins(4, 8, 4, 8)
    settings_layout.setSpacing(6)
    title_label = QLabel("SETTING")
    title_label.setFont(app.dos_font)
    title_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
    settings_layout.addWidget(title_label)
    app.settings_list = QListWidget()
    app.settings_list.setFont(app.dos_font)
    app.settings_list.itemActivated.connect(app.on_setting_selected)
    settings_layout.addWidget(app.settings_list)
    app.settings_page.setStyleSheet("background: transparent;")
    app.left_stack.addWidget(app.settings_page)

    left_layout.addWidget(app.left_stack)
    main_layout.addWidget(app.left_frame, 2)

    right_outer_layout = QVBoxLayout()
    right_outer_layout.setContentsMargins(0, 0, 0, 0)
    right_outer_layout.setSpacing(0)

    btn_layout = QHBoxLayout()
    btn_layout.addStretch()
    app.min_btn = QPushButton("-")
    app.close_btn = QPushButton("X")
    for btn in (app.min_btn, app.close_btn):
        btn.setFixedSize(24, 24)
        btn.setFont(QFont("Courier New", UI_FONT_PT, QFont.Weight.Bold))
        btn.setStyleSheet(f"color: {app.accent_color}; background: transparent; border: 1px solid {app.accent_color};")
        btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
    app.min_btn.clicked.connect(app.minimize_to_tray)
    app.close_btn.clicked.connect(app.close)
    btn_layout.addWidget(app.min_btn)
    btn_layout.addWidget(app.close_btn)
    right_outer_layout.addLayout(btn_layout)

    app.right_frame = QFrame()
    app.right_frame.setObjectName("RightPanel")
    right_layout = QVBoxLayout(app.right_frame)
    right_layout.setContentsMargins(4, 4, 4, 4)
    right_layout.setSpacing(5)

    track_title_row = QHBoxLayout()
    track_label = QLabel("Track:")
    track_label.setFont(app.dos_font)
    track_title_row.addWidget(track_label)
    app.track_title = ScrollingLabel("------------------------")
    app.track_title.setFont(app.dos_font)
    app.track_title.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
    track_title_row.addWidget(app.track_title, 1)
    right_layout.addLayout(track_title_row)

    app.meta_label = QLabel("Artist: -   Album: -   Track#: -")
    app.meta_label.setFont(app.dos_font)
    right_layout.addWidget(app.meta_label)

    app.progress_text = TextBar(max_val=1000, bar_length=30, show_percent=False)
    app.progress_text.setFont(app.dos_font)
    right_layout.addWidget(app.progress_text)

    app.status_frame = QFrame()
    status_loop_layout = QHBoxLayout(app.status_frame)
    status_loop_layout.setContentsMargins(4, 2, 4, 2)
    app.track_status = QLabel("Stopped")
    app.track_status.setFont(app.dos_font)
    status_loop_layout.addWidget(app.track_status)
    status_loop_layout.addStretch()
    app.loop_label = QLabel("Loop: OFF")
    app.loop_label.setFont(app.dos_font)
    status_loop_layout.addWidget(app.loop_label)
    right_layout.addWidget(app.status_frame)

    app.volume_text = TextBar(max_val=100, bar_length=20, show_percent=True)
    app.volume_text.prefix = "Volume (F2/F3)"
    app.volume_text.setFont(app.dos_font)
    right_layout.addWidget(app.volume_text)

    app.audio_level_frame = QFrame()
    audio_level_layout = QVBoxLayout(app.audio_level_frame)
    audio_level_layout.setContentsMargins(0, 0, 0, 0)
    app.audio_level_title = QLabel("Audio Level:")
    app.audio_level_title.setFont(app.dos_font)
    audio_level_layout.addWidget(app.audio_level_title)
    app.text_eq = TextEQWidget(app, accent_color=app.accent_color)
    audio_level_layout.addWidget(app.text_eq)
    right_layout.addWidget(app.audio_level_frame)

    app.keys_label = QLabel(
        "Keys:\n"
        "[↑/↓] Nav  [ENTER] Open  [BS] Back\n"
        "[F1] Pause  [F2/F3] Vol  [F4] Hide\n"
        "[F5] Loop  [F6] Mode  [F7] Settings\n"
        "[F8] Search [F9] Favs  [F10] Dur  [F11] Skip  [Esc] Reset"
    )
    app.keys_label.setFont(app.dos_font)
    app.keys_label.setWordWrap(False)
    right_layout.addWidget(app.keys_label)

    app.search_frame = QFrame()
    search_layout = QHBoxLayout(app.search_frame)
    search_layout.setContentsMargins(4, 4, 4, 4)
    search_label = QLabel("search:")
    search_label.setFont(app.dos_font)
    app.search_input = QLineEdit()
    app.search_input.setFont(app.dos_font)
    app.search_input.setPlaceholderText("...")
    app.search_input.returnPressed.connect(app.do_search)
    search_layout.addWidget(search_label)
    search_layout.addWidget(app.search_input)
    right_layout.addWidget(app.search_frame)

    app.mini_keys_label = QLabel("[F6] Mode  [F7] Settings  [F8] Search  [F9] Favs  [Esc] Reset")
    app.mini_keys_label.setFont(app.dos_font)
    app.mini_keys_label.setVisible(False)
    right_layout.addWidget(app.mini_keys_label)

    app.cover_label = QLabel()
    app.cover_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
    app.cover_label.setMinimumHeight(120)
    app.cover_label.setMaximumHeight(180)
    app.cover_label.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
    app.cover_label.setStyleSheet("background-color: transparent; border: none;")
    app.cover_label.setScaledContents(True)
    right_layout.addWidget(app.cover_label)

    app.right_stretch_item = right_layout.addStretch()
    right_outer_layout.addWidget(app.right_frame)
    main_layout.addLayout(right_outer_layout, 1)

    app.left_stack.setCurrentIndex(0)

    app.left_stack.setCurrentIndex(0)
