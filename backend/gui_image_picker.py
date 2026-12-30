"""Our own image browser, used instead of the Windows file dialog.

The Windows dialog loads Explorer's thumbnail handlers and shell extensions
INSIDE this process, so one bad handler (or one odd file in a big picture
folder) takes the whole app down with it. This dialog never touches the shell.
It also never decodes your pictures inside the app: the bundled ffmpeg does it
in its own process, so a broken image can only fail that one ffmpeg run.
Thumbnails are made one at a time, only for what is on screen. (Without ffmpeg
it falls back to Qt, with size limits.)
"""
import json
import os
import shutil
import string
import subprocess
import sys
import tempfile
from pathlib import Path

from PySide6.QtCore import QProcess, QSize, Qt, QTimer
from PySide6.QtGui import QIcon, QImageReader, QPixmap
from PySide6.QtWidgets import (QComboBox, QDialog, QHBoxLayout, QLabel, QLineEdit, QListView,
                               QListWidget, QListWidgetItem, QPushButton, QStyle, QVBoxLayout)

import gui_common
from gui_fit import install_fit

EXTS = (".png", ".jpg", ".jpeg", ".jfif", ".webp", ".bmp", ".gif", ".tif", ".tiff", ".ico")
THUMB = 96
MAX_THUMB_BYTES = 30 * 1024 * 1024
MAX_THUMB_PIXELS = 40_000_000
PATH_ROLE = Qt.UserRole
DIR_ROLE = Qt.UserRole + 1
DONE_ROLE = Qt.UserRole + 2


def _memory_file():
    return Path(gui_common.HOME) / "picker.json"


def _last_folder():
    try:
        p = Path(json.loads(_memory_file().read_text("utf-8"))["folder"])
        if p.is_dir():
            return p
    except (OSError, ValueError, KeyError, TypeError):
        pass
    p = Path.home() / "Pictures"
    return p if p.is_dir() else Path.home()


_tmp_dir = None
_copies = 0


def _ffmpeg():
    """Full path to ffmpeg, or None."""
    try:
        from engines import find_ffmpeg_dir
        d = find_ffmpeg_dir()
    except Exception:
        d = None
    if d:
        for name in ("ffmpeg.exe", "ffmpeg"):
            if (Path(d) / name).is_file():
                return str(Path(d) / name)
    return shutil.which("ffmpeg")


def _temp(name):
    global _tmp_dir
    if _tmp_dir is None:
        _tmp_dir = tempfile.TemporaryDirectory(prefix="vg_pick_", ignore_cleanup_errors=True)
    return str(Path(_tmp_dir.name) / name)


def _args(src, out, size):
    scale = f"scale='min({size},iw)':'min({size},ih)':force_original_aspect_ratio=decrease"
    return ["-v", "error", "-nostdin", "-y", "-threads", "1", "-i", str(src),
            "-frames:v", "1", "-vf", scale, out]


def safe_copy(path, size=1024):
    """A small, clean PNG of `path`, made outside this process. Everything that
    reads a picture afterwards reads this copy. Raises OSError when ffmpeg
    cannot read the picture; returns `path` itself when there is no ffmpeg."""
    global _copies
    ff = _ffmpeg()
    if not ff:
        return str(path)
    _copies += 1
    out = _temp(f"copy{_copies}.png")
    try:
        run = subprocess.run([ff, *_args(path, out, size)], capture_output=True, timeout=30,
                             creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except subprocess.TimeoutExpired:
        raise OSError("that picture took too long to read")
    if run.returncode != 0 or not os.path.isfile(out):
        raise OSError("that file is damaged or not a supported picture")
    return out


def thumbnail(path):
    """A small QPixmap for `path`, or None when it is too big or unreadable."""
    try:
        if os.path.getsize(path) > MAX_THUMB_BYTES:
            return None
        reader = QImageReader(path)
        reader.setAutoTransform(True)
        size = reader.size()
        if not size.isValid() or size.width() * size.height() > MAX_THUMB_PIXELS:
            return None
        size.scale(THUMB, THUMB, Qt.KeepAspectRatio)
        reader.setScaledSize(size)
        img = reader.read()
    except (OSError, MemoryError):
        return None
    return None if img.isNull() else QPixmap.fromImage(img)


class ImagePicker(QDialog):
    def __init__(self, parent=None, title="Pick an image", folder=None):
        super().__init__(parent)
        self.setWindowTitle(title)
        install_fit(self, 720, 560, 420, 340)
        self.path = ""
        self.folder = Path(folder) if folder else _last_folder()
        self._ff = _ffmpeg()
        self._job = None            # (QProcess, item, output file) while ffmpeg runs
        self._jobs_made = 0

        root = QVBoxLayout(self)
        top = QHBoxLayout()
        up = QPushButton("Up")
        up.clicked.connect(lambda: self.open_folder(self.folder.parent))
        self.places = QComboBox()
        self.places.addItem("Go to\u2026", "")
        for name in ("Pictures", "Downloads", "Desktop", "Documents"):
            if (Path.home() / name).is_dir():
                self.places.addItem(name, str(Path.home() / name))
        if sys.platform == "win32":
            for letter in string.ascii_uppercase:
                if os.path.exists(letter + ":\\"):
                    self.places.addItem(letter + ":", letter + ":\\")
        self.places.activated.connect(self._go_place)
        self.where = QLineEdit()
        self.where.returnPressed.connect(lambda: self.open_folder(Path(self.where.text())))
        top.addWidget(up)
        top.addWidget(self.places)
        top.addWidget(self.where, 1)
        root.addLayout(top)

        self.search = QLineEdit()
        self.search.setPlaceholderText("Filter by name")
        self.search.setClearButtonEnabled(True)
        self.search.textChanged.connect(self._filter)
        root.addWidget(self.search)

        self.list = QListWidget()
        self.list.setViewMode(QListView.IconMode)
        self.list.setResizeMode(QListView.Adjust)
        self.list.setMovement(QListView.Static)
        self.list.setUniformItemSizes(True)
        self.list.setIconSize(QSize(THUMB, THUMB))
        self.list.setGridSize(QSize(THUMB + 28, THUMB + 40))
        self.list.setTextElideMode(Qt.ElideMiddle)
        self.list.itemActivated.connect(self._activate)
        self.list.itemDoubleClicked.connect(self._activate)
        self.list.verticalScrollBar().valueChanged.connect(lambda _: self._timer.start())
        root.addWidget(self.list, 1)

        bottom = QHBoxLayout()
        self.note = QLabel("")
        self.note.setObjectName("CardHint")
        ok = QPushButton("Open")
        ok.clicked.connect(lambda: self._activate(self.list.currentItem()))
        cancel = QPushButton("Cancel")
        cancel.clicked.connect(self.reject)
        bottom.addWidget(self.note, 1)
        bottom.addWidget(ok)
        bottom.addWidget(cancel)
        root.addLayout(bottom)
        for b in (up, ok, cancel):
            b.setAutoDefault(False)

        style = self.style()
        self._dir_icon = style.standardIcon(QStyle.SP_DirIcon)
        self._file_icon = style.standardIcon(QStyle.SP_FileIcon)
        self._timer = QTimer(self)
        self._timer.setInterval(10)
        self._timer.timeout.connect(self._load_some)
        self.open_folder(self.folder)

    def _go_place(self, i):
        target = self.places.itemData(i)
        self.places.setCurrentIndex(0)
        if target:
            self.open_folder(Path(target))

    def open_folder(self, folder):
        dirs, files = [], []
        try:
            with os.scandir(folder) as it:
                for e in it:
                    try:
                        if e.name.startswith((".", "$")):
                            continue
                        if e.is_dir():
                            dirs.append((e.name.lower(), e.name, e.path))
                        elif e.name.lower().endswith(EXTS):
                            files.append((e.stat().st_mtime, e.name, e.path))
                    except OSError:
                        continue
        except OSError as err:
            self.note.setText(f"Can't open that folder: {err.strerror or err}")
            self.where.setText(str(self.folder))
            return
        self.folder = Path(folder)
        self.where.setText(str(self.folder))
        self.search.blockSignals(True)
        self.search.clear()
        self.search.blockSignals(False)
        self._drop_job()            # it points at an item about to be deleted
        self.list.clear()
        for _key, name, path in sorted(dirs):
            self._add(name, path, self._dir_icon, True)
        for _mtime, name, path in sorted(files, reverse=True):     # newest first
            self._add(name, path, self._file_icon, False)
        self.list.scrollToTop()
        self.note.setText(f"{len(files)} images, newest first")
        self._timer.start()

    def _add(self, name, path, icon, is_dir):
        item = QListWidgetItem(icon, name)
        item.setData(PATH_ROLE, path)
        item.setData(DIR_ROLE, is_dir)
        item.setData(DONE_ROLE, is_dir)
        item.setToolTip(name)
        self.list.addItem(item)

    def _filter(self, text):
        text = text.lower()
        for i in range(self.list.count()):
            item = self.list.item(i)
            item.setHidden(text not in item.text().lower())
        self._timer.start()

    def _load_some(self, batch=3):
        """Make on-screen thumbnails, one ffmpeg run at a time; stop when none are left."""
        if self._job is not None:
            return
        view = self.list.viewport().rect()
        done = 0
        for i in range(self.list.count()):
            item = self.list.item(i)
            if item.isHidden() or item.data(DONE_ROLE):
                continue
            box = self.list.visualItemRect(item)
            if box.bottom() < view.top():
                continue
            if box.top() > view.bottom():
                break
            item.setData(DONE_ROLE, True)
            if self._ff:
                self._start_job(item)
                return
            pm = thumbnail(item.data(PATH_ROLE))
            if pm is not None:
                item.setIcon(QIcon(pm))
            done += 1
            if done >= batch:
                return
        if not done:
            self._timer.stop()

    def _start_job(self, item):
        self._jobs_made += 1
        out = _temp(f"thumb{id(self)}_{self._jobs_made}.png")
        proc = QProcess(self)
        self._job = (proc, item, out)
        proc.finished.connect(lambda code, _status, p=proc: self._job_done(p, code))
        proc.errorOccurred.connect(lambda err, p=proc: self._job_failed(p, err))
        QTimer.singleShot(8000, proc, proc.kill)          # a stuck decode is dropped
        proc.start(self._ff, _args(item.data(PATH_ROLE), out, THUMB))

    def _job_done(self, proc, code):
        if self._job is None or self._job[0] is not proc:
            return
        _proc, item, out = self._job
        self._job = None
        if code == 0:
            pm = QPixmap(out)
            if not pm.isNull():
                item.setIcon(QIcon(pm))
        try:
            os.remove(out)
        except OSError:
            pass
        proc.deleteLater()

    def _job_failed(self, proc, err):
        if err == QProcess.FailedToStart and self._job and self._job[0] is proc:
            self._job[1].setData(DONE_ROLE, False)
            self._job, self._ff = None, None             # use the Qt fallback instead

    def _drop_job(self):
        if self._job is not None:
            proc = self._job[0]
            self._job = None
            proc.kill()
            proc.waitForFinished(1000)
            proc.deleteLater()

    def resizeEvent(self, e):
        super().resizeEvent(e)
        if hasattr(self, "_timer"):
            self._timer.start()

    def _activate(self, item):
        if item is None:
            return
        path = item.data(PATH_ROLE)
        if item.data(DIR_ROLE):
            self.open_folder(Path(path))
            return
        self.path = path
        try:
            _memory_file().write_text(json.dumps({"folder": str(self.folder)}), encoding="utf-8")
        except OSError:
            pass
        self.accept()

    def done(self, r):
        self._timer.stop()
        self._drop_job()
        super().done(r)


def pick_image(parent=None, title="Pick an image"):
    """The chosen image path, or "" when cancelled."""
    dlg = ImagePicker(parent, title)
    try:
        return dlg.path if dlg.exec() == QDialog.Accepted else ""
    finally:
        dlg.deleteLater()
