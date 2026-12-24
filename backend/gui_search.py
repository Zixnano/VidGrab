"""Ctrl+K: search every menu and toolbar action."""
from PySide6.QtCore import Qt
from PySide6.QtGui import QKeySequence, QShortcut
from PySide6.QtWidgets import QDialog, QLineEdit, QListWidget, QVBoxLayout


def _actions(win):
    found = {}

    def walk(actions, path):
        for a in actions:
            text = a.text().split("\t")[0].replace("&", "").strip()
            if a.menu() is not None:
                walk(a.menu().actions(), path + text + " > ")
            elif text and a.isEnabled() and a.isVisible():
                found.setdefault(path + text, a.trigger)

    walk(win.menuBar().actions(), "")
    for button, _icon, label in getattr(win, "_tb", []):
        found.setdefault(label, button.click)
    for i, name in enumerate(("List view", "Grid view", "Card view")):
        if hasattr(win, "set_view"):
            found[name] = lambda i=i: win.set_view(i)
    return found


def show_search(win):
    found = _actions(win)
    box = QDialog(win)
    box.setWindowTitle("Search actions")
    box.resize(420, 360)
    layout = QVBoxLayout(box)
    edit, items = QLineEdit(), QListWidget()
    edit.setPlaceholderText("Type an action, then press Enter")
    layout.addWidget(edit)
    layout.addWidget(items)

    def fill(text):
        items.clear()
        words = text.lower().split()
        items.addItems([n for n in found if all(w in n.lower() for w in words)])
        items.setCurrentRow(0)

    def move(step):
        if items.count():
            items.setCurrentRow((items.currentRow() + step) % items.count())

    for key, step in ((Qt.Key_Down, 1), (Qt.Key_Up, -1)):
        QShortcut(QKeySequence(key), box).activated.connect(lambda s=step: move(s))
    edit.textChanged.connect(fill)
    edit.returnPressed.connect(box.accept)
    items.itemActivated.connect(lambda _: box.accept())
    fill("")
    if box.exec() == QDialog.Accepted and items.currentItem():
        found[items.currentItem().text()]()


def install_search(win):
    QShortcut(QKeySequence("Ctrl+K"), win).activated.connect(lambda: show_search(win))
