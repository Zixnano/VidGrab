"""Grid view (Ctrl+G) and off-peak holding, added as status bar buttons."""
import json, subprocess, threading, time
from pathlib import Path
from PySide6.QtCore import Qt, QSize, QTimer
from PySide6.QtGui import QIcon, QKeySequence, QShortcut
from PySide6.QtWidgets import (QDialog, QVBoxLayout, QListWidget, QListWidgetItem, QToolButton,
                               QMenu, QInputDialog, QStyle)
import settings
from gui_common import _path_for
from logging_setup import log

_VIDEO = {".mp4", ".mkv", ".webm", ".mov", ".avi", ".m4v", ".flv"}
_IMAGE = {".jpg", ".jpeg", ".png", ".webp", ".gif", ".bmp"}

def _thumb(job):
    src = Path(str(_path_for(job) or ""))
    if not src.is_file():
        return None
    if src.suffix.lower() in _IMAGE:
        return src
    if src.suffix.lower() not in _VIDEO:
        return None
    out = Path(settings.HOME) / "thumbs" / f"grid_{job['id']}.jpg"
    if not out.exists():
        from engines import find_ffmpeg_dir
        out.parent.mkdir(parents=True, exist_ok=True)
        folder = find_ffmpeg_dir()
        exe = str(Path(folder) / "ffmpeg") if folder else "ffmpeg"
        for seek in ("1", "0"):
            try:
                subprocess.run([exe, "-y", "-ss", seek, "-i", str(src), "-frames:v", "1", "-vf", "scale=240:-2",
                                str(out)], capture_output=True, timeout=8,
                               creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
            except (OSError, subprocess.TimeoutExpired):
                return None
            if out.exists():
                break
    return out if out.exists() else None

def show_grid(win):
    d = QDialog(win); d.setWindowTitle("Grid view"); d.resize(820, 560)
    lst = QListWidget(); lst.setViewMode(QListWidget.IconMode); lst.setResizeMode(QListWidget.Adjust)
    lst.setMovement(QListWidget.Static); lst.setIconSize(QSize(160, 100)); lst.setGridSize(QSize(180, 140))
    QVBoxLayout(d).addWidget(lst)
    todo = []
    for job in [j for j in win.model.items if j.get("status") == "done"]:
        it = QListWidgetItem(d.style().standardIcon(QStyle.SP_FileIcon), str(job.get("filename", "")))
        it.setData(Qt.UserRole, job["id"]); it.setToolTip(it.text()); lst.addItem(it)
        todo.append((it, job))
    if not todo:
        lst.addItem("No finished downloads in the current list yet.")
    lst.itemDoubleClicked.connect(lambda it: it.data(Qt.UserRole) and win._open_selected(folder=False, job_id=it.data(Qt.UserRole)))
    ready, stop = [], threading.Event()
    def make():     # ffmpeg can take seconds, so never on the UI thread
        for it, job in todo:
            if stop.is_set():
                return
            try:
                p = _thumb(job)
            except Exception as e:
                log(f"grid thumbnail: {e}")
                continue
            if p:
                ready.append((it, str(p)))
    worker = threading.Thread(target=make, daemon=True)
    worker.start()
    def show():
        while ready:
            it, p = ready.pop(0)
            it.setIcon(QIcon(p))
        if not worker.is_alive() and not ready:
            t.stop()
    t = QTimer(d); t.timeout.connect(show); t.start(100)
    d.exec()
    stop.set(); t.stop()

class OffPeak:
    """Pause chosen jobs now and resume them once the off-peak window opens."""
    def __init__(self, win):
        self.win, self.file = win, Path(settings.HOME) / "offpeak.json"
        self.data = {"start": 1, "end": 7, "held": []}
        try:
            self.data.update(json.loads(self.file.read_text("utf-8")))
        except (OSError, ValueError):
            pass
        self.timer = QTimer(win); self.timer.timeout.connect(self.tick); self.timer.start(30000)

    def save(self):
        if getattr(self, "button", None):
            n = len(self.data["held"])
            self.button.setText(f"☾ Off-peak ({n})" if n else "☾ Off-peak")
        try:
            self.file.write_text(json.dumps(self.data), "utf-8")
        except OSError as e:
            log(f"off-peak: {e}")

    def is_open(self):
        h, a, b = time.localtime().tm_hour, self.data["start"], self.data["end"]
        return a <= h < b if a < b else (h >= a or h < b)

    def hold(self, jobs):
        for j in jobs:
            if j.get("status") in ("queued", "downloading") and j["id"] not in self.data["held"]:
                try:
                    self.win.api.pause(j["id"]); self.data["held"].append(j["id"])
                except Exception as e:
                    log(f"off-peak: could not hold {j['id']}: {e}")
        self.save()

    def prune(self):
        """Forget held jobs that are gone or no longer paused."""
        from jobs import JOBS
        if not JOBS:
            return
        keep = [i for i in self.data["held"] if i in JOBS and JOBS[i].get("status") in ("paused", "queued", "downloading")]
        if keep != self.data["held"]:
            self.data["held"] = keep
            self.save()

    def release(self):
        self.prune()
        for jid in list(self.data["held"]):
            try:
                self.win.api.resume(jid); self.data["held"].remove(jid)
            except Exception as e:
                log(f"off-peak: could not resume {jid}: {e}")
        self.save()

    def tick(self):
        if self.data["held"] and self.is_open():
            self.release()

    def menu(self, button):
        m = QMenu(self.win)
        sel = [self.win.model.items[i.row()] for i in self.win.table.selectionModel().selectedRows()]
        a = m.addAction(f"Hold selected until {self.data['start']:02d}:00")
        b = m.addAction("Hold everything queued or downloading")
        c = m.addAction(f"Resume {len(self.data['held'])} held now")
        s = m.addAction("Set start hour…")
        e = m.addAction("Set end hour…")
        got = m.exec(button.mapToGlobal(button.rect().topLeft()))
        if got is a: self.hold(sel)
        elif got is b:
            from jobs import JOBS
            self.hold([dict(j, id=i) for i, j in list(JOBS.items())] or self.win.model.items)
        elif got is c: self.release()
        if got in (a, b) and self.is_open():
            self.win.statusBar().showMessage("Off-peak hours are on now, so held downloads resume shortly.", 8000)
        elif got in (s, e):
            key = "start" if got is s else "end"
            v, ok = QInputDialog.getInt(self.win, "Off-peak", f"{key.title()} hour (0-23)", self.data[key], 0, 23)
            if ok:
                self.data[key] = v; self.save()

TIPS = {"▦ Grid": "Finished downloads as thumbnails (Ctrl+G)", "☾ Off-peak": "Hold downloads until your quiet hours",
        "Rules": "Rename or move finished files by site", "Subs": "Auto-download new videos from a channel",
        "Vault": "Tags, notes, missing files and backups"}

def install(win):
    if getattr(win, "_vg_v15", False):
        return
    try:
        win._vg_v15 = True
        win._offpeak = OffPeak(win)
        for text, fn in (("▦ Grid", lambda b: show_grid(win)), ("☾ Off-peak", win._offpeak.menu)):
            b = QToolButton(); b.setText(text); b.setToolTip(TIPS[text])
            b.clicked.connect(lambda _=False, b=b, fn=fn: fn(b))
            win.statusBar().addPermanentWidget(b)
            if "Off-peak" in text:
                win._offpeak.button = b
                win._offpeak.save()
        QShortcut(QKeySequence("Ctrl+G"), win).activated.connect(lambda: show_grid(win))
        import gui_auto, gui_vault
        win._auto = gui_auto.Auto(win)
        win._indexer = gui_vault.Indexer(win)
        QTimer.singleShot(5000, win._indexer.run)
        for text, fn in (("Rules", win._auto.edit_rule), ("Subs", win._auto.edit_subs),
                         ("Vault", lambda: gui_vault.show_vault(win))):
            b = QToolButton(); b.setText(text); b.setToolTip(TIPS[text])
            b.clicked.connect(lambda _=False, fn=fn: fn())
            win.statusBar().addPermanentWidget(b)
    except Exception as e:
        log(f"v15 extras: {e}")
