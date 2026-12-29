"""Attaches stickers to the shell, plus the UI snapshot shortcut."""
import time
from pathlib import Path
from PySide6.QtCore import Qt
from PySide6.QtGui import QShortcut, QKeySequence
from PySide6.QtWidgets import QApplication
import settings, gui_stickers
from logging_setup import log

def snapshot(win):
    """Ctrl+Shift+P: save every open window (shell included) as PNGs."""
    out = Path(settings.HOME) / "snapshots"
    out.mkdir(parents=True, exist_ok=True)
    stamp = time.strftime("%H%M%S")
    n = 0
    for w in QApplication.topLevelWidgets():
        if w.isVisible() and w.width() > 200:
            n += 1
            w.grab().save(str(out / f"app_{stamp}_{n}_{type(w).__name__}.png"))
    log(f"snapshot: {n} window(s) saved to {out}")
    win.statusBar().showMessage(f"Saved {n} snapshot(s) to {out}", 5000)

def install(win):
    try:
        gui_stickers.attach(win.shell)
        if getattr(win, "_vg_extras", False):
            return
        win._vg_extras = True
        # Application-wide so it also works while a dialog is open.
        s = QShortcut(QKeySequence("Ctrl+Shift+P"), win)
        s.setContext(Qt.ApplicationShortcut)
        s.activated.connect(lambda: snapshot(win))
    except Exception as e:
        log(f"extras: {e}")
