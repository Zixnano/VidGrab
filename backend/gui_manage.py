"""List-based windows for site rules and subscriptions."""
import time
from PySide6.QtWidgets import (QDialog, QVBoxLayout, QHBoxLayout, QFormLayout, QListWidget, QLineEdit,
                               QLabel, QPushButton, QFileDialog, QMessageBox)

def _window(win, title, hint):
    d = QDialog(win); d.setWindowTitle(title); d.resize(560, 420)
    box = QVBoxLayout(d)
    label = QLabel(hint); label.setWordWrap(True); box.addWidget(label)
    items = QListWidget(); box.addWidget(items)
    return d, box, items

def _buttons(box, *pairs):
    row = QHBoxLayout(); box.addLayout(row)
    for text, fn in pairs:
        b = QPushButton(text); b.setAutoDefault(False)
        b.clicked.connect(lambda _=False, fn=fn: fn()); row.addWidget(b)

def show_rules(win, auto, save):
    d, box, items = _window(win, "Site rules", "Applied to downloads that finish from now on. Pick a rule to edit it.")
    form = QFormLayout(); box.addLayout(form)
    site, name, move = QLineEdit(), QLineEdit(), QLineEdit()
    site.setPlaceholderText("youtube.com"); name.setPlaceholderText("{site} {date} {name}   (blank keeps the name)")
    move.setPlaceholderText("Folder (blank leaves the file where it is)")
    form.addRow("Site", site); form.addRow("File name", name); form.addRow("Move to", move)

    def refresh():
        items.clear()
        items.addItems(sorted(auto.rules))

    def pick(text):
        rule = auto.rules.get(text)
        if rule:
            site.setText(text); name.setText(rule.get("name", "")); move.setText(rule.get("move", ""))

    def browse():
        folder = QFileDialog.getExistingDirectory(d, "Move finished files to")
        if folder:
            move.setText(folder)

    def add():
        key = site.text().strip().lower().replace("https://", "").replace("http://", "").split("/")[0].removeprefix("www.")
        if not key or not (name.text().strip() or move.text().strip()):
            return QMessageBox.information(d, "Site rules", "Enter a site, plus a file name or a folder.")
        auto.rules[key] = {"name": name.text().strip(), "move": move.text().strip()}
        save("rules_extra.json", auto.rules); refresh()

    def remove():
        item = items.currentItem()
        if item:
            auto.rules.pop(item.text(), None); save("rules_extra.json", auto.rules); refresh()

    items.currentTextChanged.connect(pick)
    _buttons(box, ("Choose folder…", browse), ("Save rule", add), ("Remove", remove), ("Close", d.accept))
    refresh(); d.exec()

def show_subs(win, auto, save):
    d, box, items = _window(win, "Subscriptions", "New videos download while the app is open. Checked every 6 hours. "
                            "Videos already on the channel when you add it are not downloaded.")
    url = QLineEdit(); url.setPlaceholderText("Channel or playlist URL"); box.addWidget(url)

    def refresh():
        items.clear()
        for link, sub in sorted(auto.subs.items()):
            when = time.strftime("%b %d %H:%M", time.localtime(sub["last"])) if sub.get("seen") else "not checked yet"
            items.addItem(f"{link}\n    last checked: {when}")

    def add():
        link = url.text().strip()
        if not link.lower().startswith(("http://", "https://")):
            return QMessageBox.information(d, "Subscriptions", "Enter a full link starting with https://")
        auto.subs.setdefault(link, {"seen": [], "last": 0})
        save("subscriptions.json", auto.subs); url.clear(); refresh(); auto.tick()

    def remove():
        item = items.currentItem()
        if item:
            auto.subs.pop(item.text().split("\n")[0], None); save("subscriptions.json", auto.subs); refresh()

    def now():
        for sub in auto.subs.values():
            if sub.get("seen"):
                sub["last"] = 1          # due, but not a first check
            else:
                sub["last"] = 0
        auto.tick()

    url.returnPressed.connect(add)
    _buttons(box, ("Add", add), ("Remove", remove), ("Check now", now), ("Refresh", refresh), ("Close", d.accept))
    refresh(); d.exec()
