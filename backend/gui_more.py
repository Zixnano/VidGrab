"""Settings additions: startup options, backup and restore, help and shortcuts."""
import datetime
import json
import os
import sys
import zipfile
from pathlib import Path

from PySide6.QtCore import QUrl
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (QApplication, QCheckBox, QFileDialog, QLabel, QMessageBox,
                               QPushButton, QVBoxLayout, QWidget)

import settings
from logging_setup import log

RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"
PRIVATE = ("token", "pass", "cookie", "secret", "auth", "key", "proxy")
SHORTCUTS = (("Ctrl+K", "Search"), ("Ctrl+G", "Switch List, Grid, Cards"),
             ("Ctrl+Z", "Undo a remove or delete"), ("Ctrl+Shift+S", "Shell on or off"),
             ("Ctrl+Shift+P", "UI snapshot"), ("Alt+Up / Alt+Down", "Move in the queue"))


def _command():
    if getattr(sys, "frozen", False):
        return f'"{sys.executable}"'
    pyw = Path(sys.executable).with_name("pythonw.exe")
    return f'"{pyw}" "{Path(__file__).with_name("launcher.py")}"'


def starts_with_windows():
    try:
        import winreg
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY) as k:
            winreg.QueryValueEx(k, "VideoGrabber")
        return True
    except (ImportError, OSError):
        return False


def set_start_with_windows(on):
    try:
        import winreg
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY, 0, winreg.KEY_SET_VALUE) as k:
            if on:
                winreg.SetValueEx(k, "VideoGrabber", 0, winreg.REG_SZ, _command())
            else:
                winreg.DeleteValue(k, "VideoGrabber")
    except (ImportError, OSError) as e:
        log(f"start with Windows: {e}")


def _flag(name, on):
    path = Path(settings.HOME) / name
    try:
        if on:
            path.write_text("1", "utf-8")
        else:
            path.unlink(missing_ok=True)
    except OSError as e:
        log(f"{name}: {e}")


def _stickers():
    return Path(settings.DB_PATH).parent / "stickers"


def backup(path):
    """Settings, stickers, layouts and menu order. Nothing private goes in."""
    try:
        data = json.loads(Path(settings.CONFIG_PATH).read_text("utf-8"))
    except (OSError, ValueError):
        data = {}
    data = {k: v for k, v in data.items() if not any(p in k.lower() for p in PRIVATE)}
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("settings.json", json.dumps(data, indent=2))
        order = Path(settings.HOME) / "menu_order.json"
        if order.exists():
            z.write(order, "menu_order.json")
        for f in _stickers().glob("*"):
            if f.is_file():
                z.write(f, "stickers/" + f.name)


def restore(path, api):
    with zipfile.ZipFile(path) as z:
        names = z.namelist()
        for key, value in json.loads(z.read("settings.json")).items():
            if not any(p in key.lower() for p in PRIVATE):
                api.save_setting(key, value)
        _stickers().mkdir(parents=True, exist_ok=True)
        for name in names:
            # Only the base name is used, so a crafted zip cannot write elsewhere.
            if name.startswith("stickers/") and Path(name).name:
                (_stickers() / Path(name).name).write_bytes(z.read(name))
        if "menu_order.json" in names:
            (Path(settings.HOME) / "menu_order.json").write_bytes(z.read("menu_order.json"))


def add_pages(dialog, nav, general):
    home = Path(settings.HOME)
    for text, on, change in (
            ("Start with Windows", starts_with_windows(), set_start_with_windows),
            ("Start minimized", (home / "start.minimized").exists(),
             lambda v: _flag("start.minimized", v)),
            ("Show the welcome screen on startup", (home / "welcome.always").exists(),
             lambda v: _flag("welcome.always", v))):
        box = QCheckBox(text)
        box.setChecked(on)
        box.toggled.connect(change)             # applies at once, not on Save
        general.addRow(box)

    def page(title, *widgets):
        w = QWidget()
        lay = QVBoxLayout(w)
        for item in widgets:
            lay.addWidget(item)
        lay.addStretch(1)
        nav.addTab(w, title)

    def button(text, fn):
        b = QPushButton(text)
        b.setAutoDefault(False)
        b.clicked.connect(lambda _=False: fn())
        return b

    def do_backup():
        name = f"VideoGrabber-backup-{datetime.date.today()}.zip"
        path, _ = QFileDialog.getSaveFileName(dialog, "Back up", str(Path.home() / name), "Zip (*.zip)")
        if not path:
            return
        try:
            backup(path)
            QMessageBox.information(dialog, "Backup", "Saved:\n" + path)
        except OSError as e:
            QMessageBox.warning(dialog, "Backup", str(e))

    def do_restore():
        path, _ = QFileDialog.getOpenFileName(dialog, "Restore", str(Path.home()), "Zip (*.zip)")
        if not path:
            return
        try:
            restore(path, dialog.parent().api)
            QMessageBox.information(dialog, "Restore", "Restored. Restart the app to see everything.")
            dialog.reject()         # so Save cannot write the old values back
        except Exception as e:
            QMessageBox.warning(dialog, "Restore", f"Could not restore:\n{e}")

    note = QLabel("Saves settings, stickers, layouts and menu order.\n"
                  "Passwords, tokens and cookies are left out.")
    page("Backup", note, button("Back up to a file\u2026", do_backup),
         button("Restore from a file\u2026", do_restore))

    keys = QLabel("\n".join(f"{k}:  {what}" for k, what in SHORTCUTS))
    logs = home / "logs"

    def copy_info():
        QApplication.clipboard().setText(
            f"Video Grabber {settings.DISPLAY_VERSION}\n{sys.platform}\nData: {home}")

    page("Help", keys, button("Copy diagnostics", copy_info),
         button("Open log folder",
                lambda: QDesktopServices.openUrl(QUrl.fromLocalFile(str(logs)))))


def start_minimized(win):
    if (Path(settings.HOME) / "start.minimized").exists() and not os.environ.get("VG_SELFTEST"):
        from PySide6.QtCore import QTimer
        QTimer.singleShot(0, win.showMinimized)
