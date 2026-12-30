"""The Customize shell screen: shell on/off, style, part colors and stickers.

Changes are saved and shown on the real shell as you make them. It is not
modal, so stickers can be dragged while it is open. "Undo changes" puts back
what was there when the screen opened.
"""
from PySide6.QtCore import Qt
from PySide6.QtGui import QColor
from PySide6.QtWidgets import (QCheckBox, QColorDialog, QComboBox, QDialog, QGridLayout, QHBoxLayout, QLabel,
                               QMessageBox, QPushButton, QScrollArea, QToolButton, QVBoxLayout,
                               QWidget)

import gui_common
from gui_common import load_settings
from gui_fit import install_fit
from gui_shell import SHELL_NAMES, SHELLS
from gui_theme_page import SHELL_PART_GROUPS, SHELL_PART_KEYS
from palette import luminance

KEYS = ("shell_enabled", "shell_color", "shell_backlight", "shell_colors", "shell_buttons")
LAYOUTS = (("Diagonal", "diagonal"), ("Side by side", "level"), ("Stacked", "stacked"))


class ShellDialog(QDialog):
    def __init__(self, win):
        super().__init__(win)
        self.win = win
        self.setWindowTitle("Customize shell")
        install_fit(self, 460, 640, 360, 320)
        self._start = self._read()
        self.state = self._read()

        outer = QVBoxLayout(self)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        body = QWidget()
        body.setObjectName("Plain")
        root = QVBoxLayout(body)
        scroll.setWidget(body)
        outer.addWidget(scroll, 1)

        self.on_box = QCheckBox("Show the handheld shell")
        self.on_box.clicked.connect(lambda on: self._change(shell_enabled=on))
        root.addWidget(self.on_box)
        self.light_box = QCheckBox("Backlight on")
        self.light_box.clicked.connect(lambda on: self._change(shell_backlight=on))
        root.addWidget(self.light_box)

        row = QHBoxLayout()
        row.addWidget(QLabel("A and B buttons"))
        self.layout_box = QComboBox()
        for label, value in LAYOUTS:
            self.layout_box.addItem(label, value)
        self.layout_box.activated.connect(
            lambda i: self._change(shell_buttons=self.layout_box.itemData(i)))
        row.addWidget(self.layout_box)
        row.addStretch(1)
        root.addLayout(row)

        root.addWidget(self._heading("Style"))
        grid = QGridLayout()
        self.styles = {}
        for i, (key, name) in enumerate(SHELL_NAMES.items()):
            b = QPushButton(name)
            b.clicked.connect(lambda _=False, k=key: self._change(shell_color=k, shell_enabled=True))
            grid.addWidget(b, i // 3, i % 3)
            self.styles[key] = b
        root.addLayout(grid)

        self.parts = {}
        for group, items in SHELL_PART_GROUPS:
            root.addWidget(self._heading(group))
            for key, label in items:
                row = QHBoxLayout()
                name = QLabel(label)
                name.setMinimumWidth(130)
                chip = QPushButton()
                chip.setMinimumWidth(110)
                chip.clicked.connect(lambda _=False, k=key: self._pick(k))
                reset = QToolButton()
                reset.setText("Reset")
                reset.clicked.connect(lambda _=False, k=key: self._set_part(k, ""))
                row.addWidget(name)
                row.addWidget(chip)
                row.addWidget(reset)
                row.addStretch(1)
                root.addLayout(row)
                self.parts[key] = (chip, reset)
        root.addStretch(1)

        bottom = QHBoxLayout()
        self.sticker_btn = QPushButton("Stickers\u2026")
        self.sticker_btn.clicked.connect(self._stickers)
        undo = QPushButton("Undo changes")
        undo.clicked.connect(self._revert)
        done = QPushButton("Done")
        done.clicked.connect(self.accept)
        bottom.addWidget(self.sticker_btn)
        bottom.addStretch(1)
        bottom.addWidget(undo)
        bottom.addWidget(done)
        outer.addLayout(bottom)
        for b in self.findChildren(QPushButton):
            b.setAutoDefault(False)
        self._refresh()

    @staticmethod
    def _heading(text):
        label = QLabel(text.upper())
        label.setObjectName("SectionLabel")
        return label

    @staticmethod
    def _read():
        st = load_settings()
        color = st.get("shell_color")
        parts = st.get("shell_colors") or {}
        layout = st.get("shell_buttons")
        return {"shell_enabled": bool(st.get("shell_enabled")),
                "shell_color": color if color in SHELLS else "cream",
                "shell_backlight": bool(st.get("shell_backlight", True)),
                "shell_buttons": layout if layout in ("level", "stacked") else "diagonal",
                # every key, "" meaning none: the server merges dicts key by key
                "shell_colors": {k: parts.get(k, "") for k in SHELL_PART_KEYS}}

    def _change(self, **values):
        new = dict(self.state, **values)
        try:
            self.win.api.save_settings({k: new[k] for k in KEYS})
        except Exception as e:
            QMessageBox.warning(self, "Shell", f"Couldn't save that:\n{e}")
        else:
            self.state = new
            gui_common._settings_cache["mtime"] = 0      # force a re-read
            self.win.apply_shell()
        self._refresh()

    def _set_part(self, key, value):
        self._change(shell_colors=dict(self.state["shell_colors"], **{key: value}))

    def _color(self, key):
        return (self.state["shell_colors"].get(key)
                or SHELLS[self.state["shell_color"]].get(key, "#000000"))

    def _pick(self, key):
        c = QColorDialog.getColor(QColor(self._color(key)), self, "Choose color",
                                  QColorDialog.DontUseNativeDialog)
        if c.isValid():
            self._set_part(key, c.name())

    def _stickers(self):
        import gui_stickers
        if not self.state["shell_enabled"]:
            self._change(shell_enabled=True)
        if self.win.shell is not None:
            gui_stickers.sticker_menu(self.win, self.sticker_btn)

    def _revert(self):
        self._change(**self._start)

    def _refresh(self):
        st = self.state
        self.on_box.setChecked(st["shell_enabled"])
        self.light_box.setChecked(st["shell_backlight"])
        self.layout_box.setCurrentIndex(max(0, self.layout_box.findData(st["shell_buttons"])))
        for key, button in self.styles.items():
            body = SHELLS[key]["body"]
            fg = "#000000" if luminance(body) > 0.4 else "#ffffff"
            width = 3 if key == st["shell_color"] else 1
            edge = fg if key == st["shell_color"] else SHELLS[key]["edge"]
            button.setStyleSheet(f"QPushButton {{ background: {body}; color: {fg}; "
                                 f"border: {width}px solid {edge}; padding: 8px; }}")
        for key, (chip, reset) in self.parts.items():
            col = self._color(key)
            fg = "#000000" if luminance(col) > 0.4 else "#ffffff"
            chip.setText(col.upper())
            chip.setStyleSheet(f"QPushButton {{ background: {col}; color: {fg}; padding: 5px 10px; }}")
            reset.setVisible(bool(st["shell_colors"].get(key)))


def open_shell_dialog(win):
    """One Customize shell screen at a time; a second click brings it forward."""
    old = getattr(win, "_shell_dialog", None)
    if old is not None:
        try:
            if old.isVisible():
                old.raise_()
                old.activateWindow()
                return old
            old.deleteLater()
        except RuntimeError:
            pass
    win._shell_dialog = dlg = ShellDialog(win)
    dlg.setWindowModality(Qt.NonModal)
    dlg.show()
    return dlg
