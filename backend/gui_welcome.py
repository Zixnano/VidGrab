"""Welcome screen: art on the left, changelog on the right. The art also heads What's New."""
import base64
import os
from pathlib import Path

from PySide6.QtCore import Qt, QTimer
from PySide6.QtGui import QPixmap
from PySide6.QtWidgets import (QCheckBox, QDialog, QHBoxLayout, QLabel, QPushButton,
                               QTextBrowser, QVBoxLayout)

import changelog_data
import settings
import welcome_bear
from logging_setup import log

TIPS = (("List, Grid and Cards: above the downloads (Ctrl+G switches)\n"
         "Columns: click a column header\n"
         "Stickers and shell: the Shell menu at the top"))

STYLE = """
QDialog { background:#1d1c27; }
QLabel, QCheckBox { color:#f3d9c4; }
QTextBrowser { background:#232230; color:#f3d9c4; border:2px solid #f3d9c4;
               border-radius:14px; padding:8px; }
QPushButton { background:#f3d9c4; color:#1d1c27; border:none; border-radius:10px;
              padding:10px 26px; font-weight:bold; }
QPushButton:pressed { padding-top:12px; padding-bottom:8px; }
"""


class WelcomeDialog(QDialog):
    def __init__(self, win):
        super().__init__(win)
        self.win = win
        self.setWindowTitle("Welcome to Video Grabber")
        self.setStyleSheet(STYLE)
        self.setAcceptDrops(True)
        self.resize(940, 500)
        row = QHBoxLayout(self)
        left = QVBoxLayout()
        row.addLayout(left)
        art = QLabel()
        pix = QPixmap()
        pix.loadFromData(base64.b64decode(welcome_bear.DATA))
        art.setPixmap(pix)
        art.setToolTip("Drop a video or link here")
        left.addWidget(art, 1, Qt.AlignCenter)
        marker = Path(settings.HOME) / "welcome.always"
        self.marker = marker
        self.always = QCheckBox("Show this screen on startup")
        self.always.setChecked(marker.exists())
        self.always.toggled.connect(self._remember)
        left.addWidget(self.always)
        right = QVBoxLayout()
        row.addLayout(right, 1)
        title = QLabel("Welcome to\nVideo Grabber!")
        title.setAlignment(Qt.AlignCenter)
        title.setStyleSheet("font-size:30px; font-weight:bold;")
        right.addWidget(title)
        log_view = QTextBrowser()
        log_view.setMarkdown(changelog_data.markdown())
        right.addWidget(log_view, 1)
        tips = QLabel(TIPS)
        tips.setStyleSheet("font-size:11px;")
        right.addWidget(tips)
        go = QPushButton("Let's Go!  \u25b6")
        go.setDefault(True)
        go.clicked.connect(self.accept)
        right.addWidget(go, 0, Qt.AlignRight)

    def _remember(self, on):
        try:
            if on:
                self.marker.write_text("1", "utf-8")
            else:
                self.marker.unlink(missing_ok=True)
        except OSError as e:
            log(f"welcome: {e}")

    def dragEnterEvent(self, event):
        if event.mimeData().hasUrls() or event.mimeData().hasText():
            event.acceptProposedAction()

    def dropEvent(self, event):
        self.hide()                       # so any dialog the drop opens is on top
        self.win.dropEvent(event)         # same handling as the main window
        self.accept()


def show_welcome(win):
    WelcomeDialog(win).exec()


def install_welcome(win):
    seen = Path(settings.HOME) / "welcome.seen"
    always = Path(settings.HOME) / "welcome.always"
    if (always.exists() or not seen.exists()) and not os.environ.get("VG_SELFTEST"):
        try:
            seen.write_text("1", "utf-8")
        except OSError as e:
            log(f"welcome: {e}")
        QTimer.singleShot(800, lambda: show_welcome(win))
