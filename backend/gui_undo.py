"""Undo for Remove and Delete: rows hide at once, the real call waits 10 seconds.
Closing the app inside that window cancels it, so nothing is lost by accident."""
from PySide6.QtCore import QObject, QTimer
from PySide6.QtGui import QKeySequence, QShortcut
from PySide6.QtWidgets import QHBoxLayout, QLabel, QMessageBox, QPushButton, QWidget
from logging_setup import log

WAIT_MS = 10000


class Undo(QObject):
    def __init__(self, win):
        super().__init__(win)
        self.win, self.stack, self.bar = win, [], None
        QShortcut(QKeySequence("Ctrl+Z"), win).activated.connect(self.undo)

    def hidden(self):
        return {jid for ids, _, _ in self.stack for jid in ids}

    def defer(self, ids, call):
        ids = [i for i in ids if i not in self.hidden()]
        if not ids:
            return
        timer = QTimer(self)
        timer.setSingleShot(True)
        entry = (ids, call, timer)
        timer.timeout.connect(lambda: self.commit(entry))
        self.stack.append(entry)
        timer.start(WAIT_MS)
        self.update()

    def commit(self, entry):
        ids, call, _ = entry
        errors = []
        for jid in ids:
            try:
                call(jid)
            except Exception as e:
                log(f"undo: remove {jid} failed: {e}")
                errors.append(str(e))
        self.stack.remove(entry)
        self.win.refresh()
        self.update()
        if errors:
            QMessageBox.warning(self.win, "Remove failed", "\n".join(errors[:5]))

    def undo(self):
        if self.stack:
            _, _, timer = self.stack.pop()
            timer.stop()
            self.update()

    def update(self):
        if self.bar is None:
            self.bar = QWidget()
            row = QHBoxLayout(self.bar)
            row.setContentsMargins(8, 0, 8, 0)
            self.label = QLabel()
            button = QPushButton("Undo (Ctrl+Z)")
            button.clicked.connect(self.undo)
            row.addWidget(self.label)
            row.addWidget(button)
            self.win.statusBar().addWidget(self.bar)
        self.label.setText(f"Removed {len(self.hidden())} item(s)")
        self.bar.setVisible(bool(self.stack))
        self.win.apply_filter(self.win.search.text())
