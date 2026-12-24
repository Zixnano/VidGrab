"""The Vault: provenance, hashes, tags, notes, missing files, duplicates, export."""
import hashlib, json, sqlite3, threading, time
from collections import Counter
from pathlib import Path
from PySide6.QtCore import QTimer, QSize, QUrl
from PySide6.QtGui import QDesktopServices
from PySide6.QtGui import QIcon
from PySide6.QtWidgets import (QMessageBox, QLabel, QDialog, QVBoxLayout, QHBoxLayout, QLineEdit, QTableWidget, QTableWidgetItem,
                               QPushButton, QComboBox, QCheckBox, QInputDialog, QFileDialog, QHeaderView)
import settings
from gui_common import _path_for
from jobs import JOBS
from gui_auto import site_of
from gui_vault_more import background, buttons, check_sources, extra, get, record, restore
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
        for jid, j in list(JOBS.items()):
            path = Path(str(_path_for(j) or ""))
            if j.get("status") != "done" or not path.is_file():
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
    d = QDialog(win); d.setWindowTitle("Vault"); d.resize(900, 560); c = db()
    search = QLineEdit(placeholderText="Search name, tags, notes, source…")
    view = QComboBox(); view.addItems(["All", "Missing files", "Duplicates"])
    # Smart collections: one view per source site and per tag.
    sites, tags = set(), set()
    for url, page, tg in c.execute("SELECT url, page, tags FROM files"):
        sites.add(site_of({"url": url, "page_url": page}))
        tags.update(t.strip() for t in tg.split(",") if t.strip())
    view.addItems([f"Site: {x}" for x in sorted(sites - {""})] + [f"Tag: {x}" for x in sorted(tags)])
    table = QTableWidget(0, 4); table.setHorizontalHeaderLabels(["Title", "Tags", "Notes", "Added"])
    table.horizontalHeader().setSectionResizeMode(0, QHeaderView.Stretch)
    table.setIconSize(QSize(64, 40))
    table.setSelectionBehavior(QTableWidget.SelectRows); table.setEditTriggers(QTableWidget.NoEditTriggers)
    box = QVBoxLayout(d); top = QHBoxLayout(); bar = QHBoxLayout()
    top.addWidget(search); top.addWidget(view); box.addLayout(top); box.addWidget(table); box.addLayout(bar)
    hint = QLabel(); box.insertWidget(1, hint)
    shown = []

    def open_item(folder=False):
        r = current()
        path = r and Path(r["path"])
        if path and path.exists():
            QDesktopServices.openUrl(QUrl.fromLocalFile(str(path.parent if folder else path)))
        elif r:
            hint.setText("That file is missing. Try Relink moved.")

    def refresh():
        rows = [dict(zip(COLS, r)) for r in c.execute("SELECT %s FROM files ORDER BY added DESC" % ",".join(COLS))]
        if view.currentIndex() == 1:
            rows = [r for r in rows if not Path(r["path"]).exists()]
        elif view.currentIndex() == 2:
            seen = Counter(r["sha256"] for r in rows)
            rows = sorted((r for r in rows if seen[r["sha256"]] > 1), key=lambda r: r["sha256"])
        kind, _, value = view.currentText().partition(": ")
        if kind == "Site":
            rows = [r for r in rows if site_of({"url": r["url"], "page_url": r["page"]}) == value]
        elif kind == "Tag":
            rows = [r for r in rows if value in [t.strip() for t in r["tags"].split(",")]]
        q = search.text().lower()
        texts = dict(extra(c).execute("SELECT id, transcript FROM extra")) if q else {}
        shown[:] = [r for r in rows if q in " ".join((r["title"], r["tags"], r["notes"], r["url"], r["path"], texts.get(r["id"], ""))).lower()]
        table.setRowCount(len(shown))
        hint.setText(f"{len(shown)} file(s)" if shown else
                     "Nothing here yet. Finished downloads appear within a minute." if view.currentIndex() == 0 and not q
                     else "Nothing matches this view.")
        for i, r in enumerate(shown):
            for k, key in enumerate(("title", "tags", "notes", "added")):
                item = QTableWidgetItem(r[key]); item.setToolTip(f"{r['path']}\n{r['url']}")
                if k == 0:
                    thumb = Path(settings.HOME) / "thumbs" / f"grid_{r['id']}.jpg"
                    if thumb.exists():
                        item.setIcon(QIcon(str(thumb)))
                table.setItem(i, k, item)

    def current():
        i = table.currentRow()
        return shown[i] if 0 <= i < len(shown) else None

    def edit(key):
        r = current()
        if r:
            v, ok = QInputDialog.getText(d, key.title(), key.title(), text=r[key])
            if ok:
                c.execute(f"UPDATE files SET {key}=? WHERE id=?", (v, r["id"])); c.commit(); refresh()

    def refetch():
        r = current()
        if r and r["url"]:
            win.api.add(r["url"], page_url=r["page"] or None)

    def relink():
        folder = QFileDialog.getExistingDirectory(d, "Folder to search for moved files")
        if not folder:
            return
        lost = {h: i for i, p, h in c.execute("SELECT id, path, sha256 FROM files") if not Path(p).exists()}
        def work():
            found, wanted = [], dict(lost)
            for f in Path(folder).rglob("*"):
                if not wanted:
                    break
                try:
                    if f.is_file() and (h := sha(f)) in wanted:
                        found.append((str(f), wanted.pop(h)))
                except OSError:
                    pass
            return found
        def done(found, error):
            for path, jid in found or []:
                c.execute("UPDATE files SET path=? WHERE id=?", (path, jid))
            c.commit(); refresh()
            hint.setText(str(error) if error else f"Relinked {len(found)} of {len(lost)} missing file(s).")
        background(d, work, done)

    def export():
        path, _ = QFileDialog.getSaveFileName(d, "Export vault", "vault.json", "JSON (*.json)")
        if path:
            rows = c.execute("SELECT %s FROM files" % ",".join(COLS)).fetchall()
            data = [record(c, dict(zip(COLS, r))) for r in rows]
            Path(path).write_text(json.dumps(data, indent=1), "utf-8")

    def load():
        path, _ = QFileDialog.getOpenFileName(d, "Import vault", "", "JSON (*.json)")
        if path:
            try:
                restore(c, json.loads(Path(path).read_text("utf-8")), COLS)
                refresh()
            except (OSError, ValueError, AttributeError) as e:
                log(f"vault import: {e}")

    table.itemDoubleClicked.connect(lambda _: open_item())
    for text, fn in (("Open folder", lambda: open_item(True)), ("Tags", lambda: edit("tags")), ("Notes", lambda: edit("notes")), ("Re-download", refetch), ("Check source", lambda: current() and background(d, lambda r=current(): check_sources([r]), lambda text, e: QMessageBox.information(d, "Source check", str(e) if e else text))),
                     ("Relink moved…", relink), ("Export…", export), ("Import…", load), ("Refresh", refresh)):
        b = QPushButton(text); b.clicked.connect(lambda _=False, fn=fn: fn()); bar.addWidget(b)
    more = QHBoxLayout(); box.addLayout(more)
    for text, fn in buttons(win, d, c, current, shown, refresh):
        b = QPushButton(text); b.clicked.connect(lambda _=False, fn=fn: fn()); more.addWidget(b)
    side = QCheckBox(".vgmeta.json sidecars"); side.setChecked(sidecar_on()); bar.addWidget(side)
    flag = Path(settings.HOME) / "vault_sidecar.on"
    side.toggled.connect(lambda on: flag.touch() if on else flag.unlink(missing_ok=True))
    search.textChanged.connect(refresh); view.currentIndexChanged.connect(refresh)
    refresh(); d.exec()     # the connection stays open for tasks still running
