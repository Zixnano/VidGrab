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

from PySide6.QtCore import QProcess, QRect, QSize, Qt, QTimer
from PySide6.QtGui import QIcon, QImageReader, QKeySequence, QPalette, QPixmap, QShortcut
from PySide6.QtWidgets import (QComboBox, QDialog, QHBoxLayout, QLabel, QLineEdit, QListView,
                               QListWidget, QListWidgetItem, QPushButton, QStackedWidget, QStyle,
                               QStyledItemDelegate, QStyleOptionViewItem, QToolButton, QVBoxLayout,
                               QWidget)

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


VIEWS = (("Large icons", 128), ("Medium icons", THUMB), ("Small icons", 64))
THIS_PC = None                  # the folder value for the drive list


def _drives():
    if sys.platform != "win32":
        return ["/"]
    return [c + ":\\" for c in string.ascii_uppercase if os.path.exists(c + ":\\")]


class TileDelegate(QStyledItemDelegate):
    """Picture on top, the whole file name under it, wrapped like Explorer."""

    def paint(self, painter, option, index):
        opt = QStyleOptionViewItem(option)
        self.initStyleOption(opt, index)
        icon, text = QIcon(opt.icon), str(opt.text)     # copies: cleared just below
        opt.text, opt.icon = "", QIcon()
        opt.widget.style().drawControl(QStyle.CE_ItemViewItem, opt, painter, opt.widget)  # hover, selection
        size = opt.decorationSize.width()
        box = QRect(opt.rect.x() + (opt.rect.width() - size) // 2, opt.rect.y() + 4, size, size)
        icon.paint(painter, box)
        painter.save()
        painter.setPen(opt.palette.color(QPalette.Text))
        lines = painter.fontMetrics().lineSpacing() * 3
        area = QRect(opt.rect.x() + 4, box.bottom() + 5, opt.rect.width() - 8, lines)
        painter.setClipRect(area)
        painter.drawText(area, Qt.AlignHCenter | Qt.AlignTop | Qt.TextWrapAnywhere, text)
        painter.restore()

    def sizeHint(self, option, index):
        return option.widget.gridSize() if option.widget else super().sizeHint(option, index)


class ImagePicker(QDialog):
    """Laid out like Windows Explorer's Open window."""

    def __init__(self, parent=None, title="Pick an image", folder=None):
        super().__init__(parent)
        self.setWindowTitle(title)
        install_fit(self, 960, 640, 560, 380)
        self.path = ""
        self.folder = Path(folder) if folder else _last_folder()
        self._back, self._forward = [], []
        self._ff = _ffmpeg()
        self._job = None            # (QProcess, item, output file) while ffmpeg runs
        self._jobs_made = 0
        style = self.style()
        self._dir_icon = style.standardIcon(QStyle.SP_DirIcon)
        self._file_icon = style.standardIcon(QStyle.SP_FileIcon)
        self._drive_icon = style.standardIcon(QStyle.SP_DriveHDIcon)

        root = QVBoxLayout(self)

        # ---- back, forward, up, address bar, search ----
        top = QHBoxLayout()
        top.setSpacing(4)
        self.back_btn = self._nav("\u2190", "Back (Alt+Left)", self.go_back)
        self.fwd_btn = self._nav("\u2192", "Forward (Alt+Right)", self.go_forward)
        self.up_btn = self._nav("\u2191", "Up (Backspace)", self.go_up)
        for w in (self.back_btn, self.fwd_btn, self.up_btn):
            top.addWidget(w)
        self.address = QStackedWidget()
        crumbs = QWidget()
        self._crumbs = QHBoxLayout(crumbs)
        self._crumbs.setContentsMargins(4, 0, 4, 0)
        self._crumbs.setSpacing(0)
        self.where = QLineEdit()
        self.where.returnPressed.connect(self._typed)
        self.address.addWidget(crumbs)
        self.address.addWidget(self.where)
        self.address.setFixedHeight(self.where.sizeHint().height())
        top.addWidget(self.address, 1)
        self.search = QLineEdit()
        self.search.setClearButtonEnabled(True)
        self.search.setFixedWidth(220)
        self.search.textChanged.connect(self._filter)
        top.addWidget(self.search)
        root.addLayout(top)

        bar = QHBoxLayout()
        bar.addStretch(1)
        self.sort_box = QComboBox()
        self.sort_box.addItems(["Name", "Newest first"])
        self.sort_box.activated.connect(lambda _: self._show(self.folder))
        self.view_box = QComboBox()
        for label, px in VIEWS:
            self.view_box.addItem(label, px)
        self.view_box.setCurrentIndex(1)
        self.view_box.activated.connect(lambda _: self._set_view())
        bar.addWidget(QLabel("Sort by"))
        bar.addWidget(self.sort_box)
        bar.addWidget(self.view_box)
        root.addLayout(bar)

        # ---- places on the left, files on the right ----
        middle = QHBoxLayout()
        self.places = QListWidget()
        self.places.setFixedWidth(170)
        self.places.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self._fill_places()
        self.places.itemClicked.connect(lambda i: self.open_folder(
            Path(i.data(PATH_ROLE)) if i.data(PATH_ROLE) else THIS_PC))
        middle.addWidget(self.places)
        self.list = QListWidget()
        self.list.setViewMode(QListView.IconMode)
        self.list.setResizeMode(QListView.Adjust)
        self.list.setMovement(QListView.Static)
        self.list.setUniformItemSizes(True)
        self.list.setVerticalScrollMode(QListView.ScrollPerPixel)
        self.list.setItemDelegate(TileDelegate(self.list))
        self.list.itemDoubleClicked.connect(self._activate)
        self.list.currentItemChanged.connect(self._picked)
        self.list.verticalScrollBar().valueChanged.connect(lambda _: self._timer.start())
        middle.addWidget(self.list, 1)
        root.addLayout(middle, 1)

        # ---- file name, type, Open / Cancel ----
        name_row = QHBoxLayout()
        name_row.addWidget(QLabel("File name:"))
        self.name_edit = QLineEdit()
        self.name_edit.returnPressed.connect(self._open_typed)
        name_row.addWidget(self.name_edit, 1)
        self.type_box = QComboBox()
        self.type_box.addItem("All pictures", EXTS)
        for label, exts in (("JPEG", (".jpg", ".jpeg", ".jfif")), ("PNG", (".png",)),
                            ("WebP", (".webp",)), ("GIF", (".gif",))):
            self.type_box.addItem(label, exts)
        self.type_box.activated.connect(lambda _: self._show(self.folder))
        name_row.addWidget(self.type_box)
        root.addLayout(name_row)

        bottom = QHBoxLayout()
        self.note = QLabel("")
        self.note.setObjectName("CardHint")
        ok = QPushButton("Open")
        ok.setMinimumWidth(100)
        ok.clicked.connect(self._open_typed)
        cancel = QPushButton("Cancel")
        cancel.setMinimumWidth(100)
        cancel.clicked.connect(self.reject)
        bottom.addWidget(self.note, 1)
        bottom.addWidget(ok)
        bottom.addWidget(cancel)
        root.addLayout(bottom)
        for b in (ok, cancel):
            b.setAutoDefault(False)

        for keys, slot in (("Alt+Left", self.go_back), ("Alt+Right", self.go_forward),
                           ("Alt+Up", self.go_up), ("Ctrl+L", self._edit_address)):
            QShortcut(QKeySequence(keys), self, activated=slot)
        QShortcut(QKeySequence("Backspace"), self.list, self.go_up).setContext(Qt.WidgetShortcut)
        for key in ("Return", "Enter"):
            QShortcut(QKeySequence(key), self.list,
                      lambda: self._activate(self.list.currentItem())).setContext(Qt.WidgetShortcut)

        self._timer = QTimer(self)
        self._timer.setInterval(10)
        self._timer.timeout.connect(self._load_some)
        self._set_view()
        self._show(self.folder)

    def _nav(self, text, tip, slot):
        b = QToolButton()
        b.setText(text)
        b.setToolTip(tip)
        b.clicked.connect(slot)
        return b

    def _fill_places(self):
        entries = []
        one = os.environ.get("OneDrive")
        if one and os.path.isdir(one):
            entries.append(("OneDrive", one, self._dir_icon))
        entries.append(("This PC", "", self.style().standardIcon(QStyle.SP_ComputerIcon)))
        for name in ("Desktop", "Documents", "Downloads", "Music", "Pictures", "Videos"):
            if (Path.home() / name).is_dir():
                entries.append((name, str(Path.home() / name), self._dir_icon))
        for d in _drives():
            label = f"Local Disk ({d[0]}:)" if d[0] != "/" else d
            entries.append((label, d, self._drive_icon))
        for name, path, icon in entries:
            item = QListWidgetItem(icon, name)
            item.setData(PATH_ROLE, path)
            self.places.addItem(item)

    # ---- moving around ----
    def open_folder(self, folder):
        old = self.folder
        if folder == old:
            return self._show(folder)
        if self._show(folder):
            self._back.append(old)
            self._forward.clear()
            self._buttons()

    def go_back(self):
        self._step(self._back, self._forward)

    def go_forward(self):
        self._step(self._forward, self._back)

    def _step(self, take, give):
        if not take:
            return
        here, target = self.folder, take.pop()
        if self._show(target):
            give.append(here)
        self._buttons()

    def go_up(self):
        if self.folder is not THIS_PC:
            parent = self.folder.parent
            self.open_folder(THIS_PC if parent == self.folder else parent)

    def _buttons(self):
        self.back_btn.setEnabled(bool(self._back))
        self.fwd_btn.setEnabled(bool(self._forward))
        self.up_btn.setEnabled(self.folder is not THIS_PC)

    def _edit_address(self):
        self.where.setText("" if self.folder is THIS_PC else str(self.folder))
        self.address.setCurrentIndex(1)
        self.where.setFocus()
        self.where.selectAll()

    def _typed(self):
        text = self.where.text().strip().strip('"')
        if os.path.isfile(text):
            self._choose(text)
        elif text:
            self.open_folder(Path(text))

    def _build_crumbs(self):
        while self._crumbs.count():
            w = self._crumbs.takeAt(0).widget()
            if w is not None:
                w.hide()
                w.deleteLater()
        chain = []
        if self.folder is not THIS_PC:
            chain = [*reversed(self.folder.parents), self.folder]
        steps = [("This PC", THIS_PC)] + [(p.name or str(p).rstrip("\\") or "/", p) for p in chain]
        if len(steps) > 5:
            steps = [steps[0], ("\u2026", steps[-4][1])] + steps[-3:]
        for i, (label, target) in enumerate(steps):
            if i:
                self._crumbs.addWidget(QLabel("\u203a"))
            b = QToolButton()
            b.setText(label.replace("&", "&&"))
            b.setStyleSheet("QToolButton { border: none; padding: 2px 6px; }")
            b.clicked.connect(lambda _=False, t=target: self.open_folder(t))
            self._crumbs.addWidget(b)
        blank = QPushButton()                   # click the empty space to type a path
        blank.setAutoDefault(False)
        blank.setStyleSheet("QPushButton { border: none; background: transparent; }")
        blank.setMinimumWidth(20)
        blank.clicked.connect(self._edit_address)
        self._crumbs.addWidget(blank, 1)
        self.address.setCurrentIndex(0)

    def _set_view(self):
        px = self.view_box.currentData()
        self.list.setIconSize(QSize(px, px))
        line = self.list.fontMetrics().lineSpacing()
        self.list.setGridSize(QSize(max(px + 16, 104), px + 3 * line + 14))
        self._timer.start()

    def _show(self, folder):
        """List `folder`. False (and nothing changes) when it cannot be opened."""
        exts = self.type_box.currentData()
        dirs, files = [], []
        if folder is not THIS_PC:
            try:
                with os.scandir(folder) as it:
                    for e in it:
                        try:
                            if e.name.startswith((".", "$")):
                                continue
                            if e.is_dir():
                                dirs.append((e.name.lower(), e.name, e.path))
                            elif e.name.lower().endswith(exts):
                                files.append((e.stat().st_mtime, e.name, e.path))
                        except OSError:
                            continue
            except OSError as err:
                self.note.setText(f"Can't open that folder: {err.strerror or err}")
                self.address.setCurrentIndex(0)
                return False
        self.folder = folder if folder is THIS_PC else Path(folder)
        self._build_crumbs()
        self._buttons()
        self.search.blockSignals(True)
        self.search.clear()
        self.search.blockSignals(False)
        name = "This PC" if self.folder is THIS_PC else (self.folder.name or str(self.folder))
        self.search.setPlaceholderText(f"Search {name}")
        self.name_edit.clear()
        self._drop_job()            # it points at an item about to be deleted
        self.list.clear()
        if self.folder is THIS_PC:
            for d in _drives():
                self._add(d, d, self._drive_icon, True)
        for _key, fname, path in sorted(dirs):
            self._add(fname, path, self._dir_icon, True)
        if self.sort_box.currentIndex() == 1:
            files.sort(reverse=True)
        else:
            files.sort(key=lambda f: f[1].lower())
        for _mtime, fname, path in files:
            self._add(fname, path, self._file_icon, False)
        self.list.scrollToTop()
        self.note.setText(f"Folders: {len(dirs)}, pictures: {len(files)}" if dirs else f"{len(files)} pictures")
        here = "" if self.folder is THIS_PC else str(self.folder)
        self.places.clearSelection()
        for i in range(self.places.count()):
            if self.places.item(i).data(PATH_ROLE) == here:
                self.places.setCurrentRow(i)
        self._timer.start()
        return True

    def _add(self, name, path, icon, is_dir):
        item = QListWidgetItem(icon, name)
        item.setData(PATH_ROLE, path)
        item.setData(DIR_ROLE, is_dir)
        item.setData(DONE_ROLE, is_dir)
        item.setToolTip(name)
        self.list.addItem(item)

    def _picked(self, item, _old=None):
        if item is not None and not item.data(DIR_ROLE):
            self.name_edit.setText(item.text())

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
        else:
            self._choose(path)

    def _open_typed(self):
        """Open button: the typed file name, or else the selected item."""
        text = self.name_edit.text().strip().strip('"')
        item = self.list.currentItem()
        if text and self.folder is not THIS_PC and not (item and item.text() == text):
            target = self.folder / text          # an absolute path replaces the folder
            if target.is_file():
                return self._choose(str(target))
            if target.is_dir():
                return self.open_folder(target)
            self.note.setText("There is no file with that name here.")
            return
        if text and os.path.isfile(text):
            return self._choose(text)
        self._activate(item)

    def _choose(self, path):
        self.path = path
        try:
            _memory_file().write_text(json.dumps({"folder": str(Path(path).parent)}), encoding="utf-8")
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
