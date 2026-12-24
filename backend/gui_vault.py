"""The Vault: provenance, hashes, tags, notes, missing files, duplicates, export."""
import hashlib, json, sqlite3, threading, time
from pathlib import Path
from PySide6.QtCore import QTimer
import settings
from gui_common import _path_for
from jobs import JOBS
from logging_setup import log

COLS = ("id", "path", "sha256", "url", "page", "title", "uploader", "added", "tags", "notes")

def db():
    c = sqlite3.connect(Path(settings.HOME) / "vault.db", timeout=10)
    c.execute("CREATE TABLE IF NOT EXISTS files (id TEXT PRIMARY KEY, %s)" % ", ".join(f"{k} TEXT DEFAULT ''" for k in COLS[1:]))
    return c

def sha(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        while chunk := f.read(1 << 20):
            h.update(chunk)
    return h.hexdigest()

def sidecar_on():
    return (Path(settings.HOME) / "vault_sidecar.on").exists()

def index_new():
    """Record finished downloads not yet in the vault (runs off the UI thread)."""
    c = db()
    try:
        known = {r[0] for r in c.execute("SELECT id FROM files")}
        c.execute("CREATE TABLE IF NOT EXISTS ignored (id TEXT PRIMARY KEY)")
        skip = {r[0] for r in c.execute("SELECT id FROM ignored")}
        for jid, j in list(JOBS.items()):
            path = Path(str(_path_for(j) or ""))
            if jid in skip or j.get("status") != "done" or not path.is_file():
                continue
            if jid in known:
                old = c.execute("SELECT path FROM files WHERE id=?", (jid,)).fetchone()
                if old and old[0] != str(path) and not Path(old[0]).exists():
                    c.execute("UPDATE files SET path=? WHERE id=?", (str(path), jid)); c.commit()
                continue
            try:
                row = (jid, str(path), sha(path), j.get("url", ""), j.get("page_url") or j.get("referer") or "",
                       j.get("title") or path.stem, j.get("uploader") or "", time.strftime("%Y-%m-%d"), "", "")
                c.execute("INSERT OR IGNORE INTO files VALUES (%s)" % ",".join("?" * len(COLS)), row)
                c.commit()
                from gui_v15 import _thumb
                _thumb(j)
                if sidecar_on():
                    Path(f"{path}.vgmeta.json").write_text(json.dumps(dict(zip(COLS, row)), indent=1), "utf-8")
            except OSError as e:
                log(f"vault: {path.name}: {e}")
    finally:
        c.close()

class Indexer:
    def __init__(self, win):
        self.thread = None
        self.timer = QTimer(win); self.timer.timeout.connect(self.run); self.timer.start(60000)

    def run(self):
        if not (self.thread and self.thread.is_alive()):
            self.thread = threading.Thread(target=index_new, daemon=True); self.thread.start()

def show_vault(win):
    from gui_vault_window import VaultWindow
    VaultWindow(win).exec()
