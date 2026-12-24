"""Welcome screen: your art plus where things are. Shown once, and from the menu."""
import base64
import os
from pathlib import Path

from PySide6.QtCore import Qt, QTimer
from PySide6.QtGui import QPixmap
from PySide6.QtWidgets import QDialog, QHBoxLayout, QLabel, QPushButton, QVBoxLayout

import settings
import welcome_art
from logging_setup import log

TIPS = ("List, Grid and Cards: above the downloads (Ctrl+G switches)\n"
        "Columns: right-click the table header\n"
        "Stickers and shell: the Shell menu at the top")


def show_welcome(win):
    box = QDialog(win)
    box.setWindowTitle("Welcome to Video Grabber")
    layout = QVBoxLayout(box)
    art = QLabel()
    pix = QPixmap()
    pix.loadFromData(base64.b64decode(welcome_art.DATA))
    art.setPixmap(pix.scaledToWidth(760, Qt.SmoothTransformation))
    layout.addWidget(art)
    row = QHBoxLayout()
    row.addWidget(QLabel(TIPS), 1)
    add, close = QPushButton("Paste a link"), QPushButton("Close")
    add.clicked.connect(box.accept)
    close.clicked.connect(box.reject)
    row.addWidget(add)
    row.addWidget(close)
    layout.addLayout(row)
    if box.exec() == QDialog.Accepted:
        win.add_download()


def install_welcome(win):
    win.menuBar().addAction("Welcome").triggered.connect(lambda _=False: show_welcome(win))
    seen = Path(settings.HOME) / "welcome.seen"
    if not seen.exists() and not os.environ.get("VG_SELFTEST"):
        try:
            seen.write_text("1", "utf-8")
        except OSError as e:
            log(f"welcome: {e}")
        QTimer.singleShot(800, lambda: show_welcome(win))
