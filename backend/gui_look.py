"""Look menu (card size, toolbar buttons, animations), boot fade and view fade."""
import json
from pathlib import Path

from PySide6.QtCore import QPropertyAnimation, QSize, Qt, QTimer
from PySide6.QtWidgets import QGraphicsOpacityEffect, QLabel

import gui_view
import settings
from logging_setup import log

SIZES = {"Small cards": QSize(150, 130), "Medium cards": QSize(184, 156), "Large cards": QSize(250, 210)}


def _file():
    return Path(settings.HOME) / "look.json"


def _fade(widget, start, end, ms, done=None):
    effect = QGraphicsOpacityEffect(widget)
    widget.setGraphicsEffect(effect)
    anim = QPropertyAnimation(effect, b"opacity", widget)
    anim.setDuration(ms)
    anim.setStartValue(start)
    anim.setEndValue(end)
    anim.finished.connect(done or (lambda: widget.setGraphicsEffect(None)))
    anim.start()


def install_extras(win):
    try:
        state = json.loads(_file().read_text("utf-8"))
    except (OSError, ValueError):
        state = {}

    def save(key, value):
        state[key] = value
        try:
            _file().write_text(json.dumps(state), "utf-8")
        except OSError as e:
            log(f"look: {e}")

    def card_size(name):
        gui_view.CARD = SIZES.get(name, SIZES["Medium cards"])
        win.grid_view.cell = None
        win.grid_view.fit_cards()
        save("cards", name)

    def button(label, b, on):
        b.setVisible(on)
        off = set(state.get("off", [])) - {label}
        save("off", sorted(off | (set() if on else {label})))

    def animations(on):
        win.animations_enabled = on
        try:
            win.api.save_setting("animations_enabled", on)
        except Exception as e:
            log(f"look: {e}")

    menu = win.menuBar().addMenu("Look")
    for name in SIZES:
        menu.addAction(name).triggered.connect(lambda _=False, n=name: card_size(n))
    tools = menu.addMenu("Toolbar buttons")
    for b, _icon, label in getattr(win, "_tb", []):
        a = tools.addAction(label)
        a.setCheckable(True)
        a.setChecked(label not in state.get("off", []))
        b.setVisible(a.isChecked())
        a.toggled.connect(lambda on, label=label, b=b: button(label, b, on))
    anim = menu.addAction("Animations")
    anim.setCheckable(True)
    anim.setChecked(getattr(win, "animations_enabled", True))
    anim.toggled.connect(animations)
    if "cards" in state:
        card_size(state["cards"])

    # Resolution and Duration arrive from a background thread: repaint to show them.
    repaint = QTimer(win)
    repaint.timeout.connect(lambda: hasattr(win, "table") and win.table.viewport().update())
    repaint.start(1500)

    win.view_stack.currentChanged.connect(
        lambda _: win.animations_enabled and _fade(win.view_stack.currentWidget(), 0.2, 1.0, 180))
    if getattr(win, "animations_enabled", True):
        boot = QLabel("VIDEO GRABBER", win)
        boot.setAlignment(Qt.AlignCenter)
        boot.setStyleSheet("background:#1f1e26; color:#f5d3b0; font-size:30px; font-weight:bold;")
        boot.setAttribute(Qt.WA_TransparentForMouseEvents)
        boot.resize(4000, 3000)
        boot.show()
        boot.raise_()
        _fade(boot, 1.0, 0.0, 900, boot.deleteLater)
