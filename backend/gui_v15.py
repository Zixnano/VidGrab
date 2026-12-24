"""Off-peak holding, thumbnails for the grid, and startup of the background helpers."""
import json, subprocess, time
from pathlib import Path
from PySide6.QtCore import QTimer
from PySide6.QtGui import QCursor
from PySide6.QtWidgets import QMenu, QInputDialog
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

    def menu(self):
        m = QMenu(self.win)
        sel = [self.win.model.items[i.row()] for i in self.win.table.selectionModel().selectedRows()]
        a = m.addAction(f"Hold selected until {self.data['start']:02d}:00")
        b = m.addAction("Hold everything queued or downloading")
        c = m.addAction(f"Resume {len(self.data['held'])} held now")
        s = m.addAction("Set start hour…")
        e = m.addAction("Set end hour…")
        got = m.exec(QCursor.pos())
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

def install(win):
    """Background parts only; their menu entries live in gui_view."""
    if getattr(win, "_vg_v15", False):
        return
    try:
        win._vg_v15 = True
        win._offpeak = OffPeak(win)
        import gui_auto, gui_vault
        win._auto = gui_auto.Auto(win)
        win._indexer = gui_vault.Indexer(win)
        QTimer.singleShot(5000, win._indexer.run)
    except Exception as e:
        log(f"v15 extras: {e}")
