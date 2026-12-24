"""The Vault window: collections on the left, files in the middle, details on the right."""
import json
from collections import Counter
from pathlib import Path
from PySide6.QtCore import Qt, QSize, QTimer, QUrl, QItemSelectionModel
from PySide6.QtGui import QDesktopServices, QIcon, QPixmap, QImageReader, QKeySequence, QShortcut, QColor, QPainter
from PySide6.QtWidgets import (QDialog, QVBoxLayout, QHBoxLayout, QLineEdit, QListWidget, QListWidgetItem, QLabel,
                               QPushButton, QComboBox, QMenu, QToolButton, QPlainTextEdit, QSplitter, QWidget,
                               QMessageBox, QInputDialog, QFileDialog, QApplication)
import settings, gui_vault
from gui_auto import site_of
from gui_vault import COLS, sha, sidecar_on
from gui_vault_more import background, buttons, extra, record, restore
from logging_setup import log

IMAGES = {".jpg", ".jpeg", ".png", ".webp", ".gif", ".bmp"}
SORTS = (("Newest first", "added", True), ("Oldest first", "added", False), ("Name A-Z", "title", False),
         ("Largest first", "bytes", True))

def human(n):
    for unit in ("B", "KB", "MB", "GB"):
        if n < 1024 or unit == "GB":
            return f"{n:.0f} {unit}" if unit == "B" else f"{n:.1f} {unit}"
        n /= 1024

class VaultWindow(QDialog):
    def __init__(self, win):
        super().__init__(win)
        self.win, self.c = win, gui_vault.db()
        self.c.execute("CREATE TABLE IF NOT EXISTS ignored (id TEXT PRIMARY KEY)")
        self.shown, self.rows, self.icons = [], [], {}
        self.setWindowTitle("Vault")
        self.resize(1040, 640)
        self.setStyleSheet(
            "QListWidget { border: none; border-radius: 10px; padding: 4px; outline: 0; }"
            "QListWidget::item { border-radius: 8px; padding: 5px; }"
            "QListWidget::item:selected { background: palette(highlight); color: palette(highlighted-text); }"
            "QLineEdit, QPlainTextEdit, QComboBox { border: 1px solid palette(mid); border-radius: 8px; padding: 5px; }"
            "QPushButton, QToolButton { border: 1px solid palette(mid); border-radius: 8px; padding: 6px 12px; }"
            "QPushButton:hover, QToolButton:hover { border-color: palette(highlight); }")
        box = QVBoxLayout(self)
        top = QHBoxLayout(); box.addLayout(top)
        self.search = QLineEdit(placeholderText="Search name, tags, notes, transcript, source…  (Ctrl+F)")
        self.search.setClearButtonEnabled(True)
        self.sort = QComboBox(); self.sort.addItems([s[0] for s in SORTS])
        self.layout_btn = QPushButton("☰ List")
        self.more = QToolButton(); self.more.setText("More ▾"); self.more.setPopupMode(QToolButton.InstantPopup)
        for w in (self.search, self.sort, self.layout_btn, self.more):
            top.addWidget(w)
        split = QSplitter(); box.addWidget(split, 1)
        self.side = QListWidget(); self.side.setMaximumWidth(230)
        self.files = QListWidget()
        self.files.setSelectionMode(QListWidget.ExtendedSelection)
        self.files.setContextMenuPolicy(Qt.CustomContextMenu)
        panel = QWidget(); p = QVBoxLayout(panel); p.setContentsMargins(8, 0, 0, 0)
        self.art = QLabel(alignment=Qt.AlignCenter); self.art.setFixedHeight(170)
        self.name = QLabel(); self.name.setWordWrap(True); self.name.setStyleSheet("font-size: 14px; font-weight: 600;")
        self.info = QLabel(); self.info.setWordWrap(True); self.info.setTextInteractionFlags(Qt.TextSelectableByMouse)
        self.tags = QLineEdit(placeholderText="Tags, separated by commas")
        self.notes = QPlainTextEdit(placeholderText="Notes"); self.notes.setMaximumHeight(110)
        for w in (self.art, self.name, self.info, self.tags, self.notes):
            p.addWidget(w)
        row = QHBoxLayout(); p.addLayout(row)
        for text, fn in (("Open", self.open_item), ("Folder", lambda: self.open_item(True)), ("Copy link", self.copy_link)):
            b = QPushButton(text); b.setAutoDefault(False); b.clicked.connect(lambda _=False, fn=fn: fn())
            row.addWidget(b)
        p.addStretch(1)
        for w in (self.side, self.files, panel):
            split.addWidget(w)
        split.setSizes([170, 580, 290])
        self.hint = QLabel(); box.addWidget(self.hint)

        self.grid = True
        self.editing = None
        self.later = QTimer(self); self.later.setSingleShot(True); self.later.timeout.connect(self.commit)
        self.tags.textEdited.connect(lambda _: self.later.start(600))
        self.notes.textChanged.connect(lambda: self.later.start(600))
        self.search.textChanged.connect(lambda _: self.refresh())
        self.sort.currentIndexChanged.connect(lambda _: self.refresh())
        self.side.currentItemChanged.connect(lambda *_: self.refresh())
        self.files.itemSelectionChanged.connect(self.details)
        self.files.itemDoubleClicked.connect(lambda _: self.open_item())
        self.files.customContextMenuRequested.connect(self.context)
        self.layout_btn.clicked.connect(lambda _=False: self.set_grid(not self.grid))
        QShortcut(QKeySequence("Ctrl+F"), self).activated.connect(self.search.setFocus)
        delete = QShortcut(QKeySequence(Qt.Key_Delete), self.files)
        delete.setContext(Qt.WidgetShortcut)
        delete.activated.connect(self.forget)
        self.actions_ = [("Re-download", self.refetch), ("Add tag to selected…", self.bulk_tag),
                         ("Remove from vault (keeps the file)", self.forget), ("Relink moved files…", self.relink)]
        self.actions_ += list(buttons(win, self, self.c, self.current, self.shown, self.refresh))
        self.actions_ += [("Export records (JSON)…", self.export), ("Import records (JSON)…", self.load)]
        menu = QMenu(self)
        for text, fn in self.actions_:
            menu.addAction(text).triggered.connect(lambda _=False, fn=fn: fn())
        menu.addSeparator()
        side = menu.addAction("Write .vgmeta.json sidecars"); side.setCheckable(True); side.setChecked(sidecar_on())
        flag = Path(settings.HOME) / "vault_sidecar.on"
        side.toggled.connect(lambda on: flag.touch() if on else flag.unlink(missing_ok=True))
        self.more.setMenu(menu)
        self.finished.connect(lambda _: self.commit())
        self.set_grid(True)
        self.refresh()

    # ----------------------------------------------------------- data
    def set_grid(self, grid):
        self.grid = grid
        f = self.files
        f.setViewMode(QListWidget.IconMode if grid else QListWidget.ListMode)
        f.setIconSize(QSize(150, 94) if grid else QSize(56, 36))
        f.setGridSize(QSize(170, 138) if grid else QSize())
        f.setResizeMode(QListWidget.Adjust); f.setMovement(QListWidget.Static)
        f.setWordWrap(False); f.setTextElideMode(Qt.ElideMiddle)
        self.layout_btn.setText("☰ List" if grid else "▦ Grid")
        self.refresh()

    def picture(self, r, size):
        path = Path(r["path"])
        thumb = Path(settings.HOME) / "thumbs" / f"grid_{r['id']}.jpg"
        source = thumb if thumb.exists() else path if path.suffix.lower() in IMAGES and path.exists() else None
        if source:
            reader = QImageReader(str(source))
            reader.setAutoTransform(True)
            if reader.size().isValid():
                reader.setScaledSize(reader.size().scaled(size, Qt.KeepAspectRatio))
            img = reader.read()
            if not img.isNull():
                return QPixmap.fromImage(img)
        pix = QPixmap(size); pix.fill(Qt.transparent)
        p = QPainter(pix); p.setRenderHint(QPainter.Antialiasing)
        p.setPen(Qt.NoPen); p.setBrush(QColor(128, 128, 140, 45)); p.drawRoundedRect(pix.rect(), 8, 8)
        font = p.font(); font.setBold(True); font.setPointSize(max(8, size.height() // 6)); p.setFont(font)
        p.setPen(QColor("#22c4d8"))
        p.drawText(pix.rect(), Qt.AlignCenter, path.suffix.lstrip(".").upper()[:5] or "FILE")
        p.end()
        return pix

    def load_rows(self):
        rows = [dict(zip(COLS, r)) for r in self.c.execute("SELECT %s FROM files" % ",".join(COLS))]
        for r in rows:
            try:
                r["bytes"] = Path(r["path"]).stat().st_size
                r["missing"] = False
            except OSError:
                r["bytes"], r["missing"] = 0, True
            r["site"] = site_of({"url": r["url"], "page_url": r["page"]})
            r["tag_list"] = [t.strip() for t in r["tags"].split(",") if t.strip()]
        return rows

    def fill_side(self):
        dupes = Counter(r["sha256"] for r in self.rows)
        entries = [("All files", "all", len(self.rows)), ("Missing", "missing", sum(r["missing"] for r in self.rows)),
                   ("Duplicates", "dupes", sum(n for n in dupes.values() if n > 1))]
        entries += [(f"◍ {k}", "site:" + k, n) for k, n in sorted(Counter(r["site"] for r in self.rows if r["site"]).items())]
        entries += [(f"# {k}", "tag:" + k, n) for k, n in sorted(Counter(t for r in self.rows for t in r["tag_list"]).items())]
        current = self.side.currentItem().data(Qt.UserRole) if self.side.currentItem() else "all"
        self.side.blockSignals(True)
        self.side.clear()
        for label, key, n in entries:
            item = QListWidgetItem(f"{label}   {n}"); item.setData(Qt.UserRole, key); self.side.addItem(item)
            if key == current:
                self.side.setCurrentItem(item)
        if self.side.currentItem() is None:
            self.side.setCurrentRow(0)
        self.side.blockSignals(False)
        return self.side.currentItem().data(Qt.UserRole)

    def refresh(self):
        if not hasattr(self, "actions_"):
            return
        self.commit()
        keep = {r["id"] for r in self.selected()}
        self.rows = self.load_rows()
        kind, _, value = self.fill_side().partition(":")
        dupes = Counter(r["sha256"] for r in self.rows)
        rows = [r for r in self.rows if kind == "all" or (kind == "missing" and r["missing"])
                or (kind == "dupes" and dupes[r["sha256"]] > 1) or (kind == "site" and r["site"] == value)
                or (kind == "tag" and value in r["tag_list"])]
        q = self.search.text().strip().lower()
        if q:
            texts = dict(extra(self.c).execute("SELECT id, transcript FROM extra"))
            rows = [r for r in rows if q in " ".join((r["title"], r["tags"], r["notes"], r["url"], r["path"],
                                                      texts.get(r["id"], ""))).lower()]
        _, key, reverse = SORTS[self.sort.currentIndex()]
        rows.sort(key=lambda r: r[key].lower() if key == "title" else r[key], reverse=reverse)
        if kind == "dupes":
            rows.sort(key=lambda r: r["sha256"])
        self.shown[:] = rows
        self.files.blockSignals(True)
        self.files.clear()
        for r in rows:
            cache = (r["id"], self.grid, r["missing"])
            if cache not in self.icons:
                self.icons[cache] = QIcon(self.picture(r, self.files.iconSize()))
            text = ("⚠ " if r["missing"] else "") + (r["title"] or Path(r["path"]).name)
            if not self.grid:
                text += f"    {human(r['bytes'])} · {r['added']}" + (f" · {r['tags']}" if r["tags"] else "")
            item = QListWidgetItem(self.icons[cache], text)
            item.setData(Qt.UserRole, r["id"]); item.setToolTip(r["title"])
            self.files.addItem(item)
            item.setSelected(r["id"] in keep)
        self.files.blockSignals(False)
        # Keep a current item, or the side panel would be empty after a refresh.
        chosen = self.files.selectedItems()
        if chosen:
            self.files.setCurrentItem(chosen[0], QItemSelectionModel.NoUpdate)
        elif rows:
            self.files.setCurrentRow(0)
        total = human(sum(r["bytes"] for r in rows))
        self.hint.setText(f"{len(rows)} file(s) · {total}" if rows else
                          "Nothing here yet. Finished downloads appear within a minute." if not self.rows
                          else "Nothing matches this view.")
        self.details()

    def selected(self):
        ids = {i.data(Qt.UserRole) for i in self.files.selectedItems()}
        return [r for r in self.shown if r["id"] in ids]

    def current(self):
        item = self.files.currentItem()
        if item is None:
            return None
        return next((r for r in self.shown if r["id"] == item.data(Qt.UserRole)), None)

    def details(self):
        self.commit()
        r, many = self.current(), len(self.selected())
        self.editing = None
        for w in (self.tags, self.notes):
            w.blockSignals(True)
        self.tags.setText(r["tags"] if r else ""); self.notes.setPlainText(r["notes"] if r else "")
        for w in (self.tags, self.notes):
            w.blockSignals(False); w.setEnabled(bool(r))
        if not r:
            self.art.clear(); self.name.setText(""); self.info.setText("")
            return
        self.editing = r["id"]
        self.art.setPixmap(self.picture(r, QSize(270, 165)))
        self.name.setText(r["title"])
        lines = [f"{human(r['bytes'])} · added {r['added']}" if not r["missing"] else "⚠ File is missing"]
        lines += [x for x in (r["uploader"], r["site"], r["path"]) if x]
        lines.append(f"SHA-256 {r['sha256'][:16]}…")
        if many > 1:
            lines.insert(0, f"{many} selected (showing one)")
        self.info.setText("\n".join(lines))

    def commit(self):
        """Save tags and notes typed in the side panel."""
        self.later.stop() if hasattr(self, "later") else None
        if not getattr(self, "editing", None):
            return
        r = next((x for x in self.shown if x["id"] == self.editing), None)
        tags, notes = self.tags.text().strip(), self.notes.toPlainText()
        if r and (tags, notes) != (r["tags"], r["notes"]):
            self.c.execute("UPDATE files SET tags=?, notes=? WHERE id=?", (tags, notes, r["id"])); self.c.commit()
            r["tags"], r["notes"] = tags, notes

    # ----------------------------------------------------------- actions
    def open_item(self, folder=False):
        r = self.current()
        path = r and Path(r["path"])
        if path and path.exists():
            QDesktopServices.openUrl(QUrl.fromLocalFile(str(path.parent if folder else path)))
        elif r:
            self.hint.setText("That file is missing. Try More > Relink moved files.")

    def copy_link(self):
        links = [r["page"] or r["url"] for r in self.selected()]
        if links:
            QApplication.clipboard().setText("\n".join(links)); self.hint.setText(f"Copied {len(links)} link(s).")

    def context(self, pos):
        if self.files.itemAt(pos) is None:
            return
        m = QMenu(self)
        for text, fn in [("Open", self.open_item), ("Open folder", lambda: self.open_item(True)),
                         ("Copy link", self.copy_link)] + self.actions_[:3]:
            m.addAction(text).triggered.connect(lambda _=False, fn=fn: fn())
        m.exec(self.files.viewport().mapToGlobal(pos))

    def bulk_tag(self):
        rows = self.selected()
        if not rows:
            return
        tag, ok = QInputDialog.getText(self, "Add tag", f"Tag for {len(rows)} file(s):")
        tag = tag.strip().strip(",")
        if ok and tag:
            self.commit()
            for r in rows:
                if tag not in r["tag_list"]:
                    self.c.execute("UPDATE files SET tags=? WHERE id=?", (", ".join(r["tag_list"] + [tag]), r["id"]))
            self.c.commit(); self.editing = None; self.refresh()

    def forget(self):
        rows = self.selected()
        if rows and QMessageBox.question(self, "Remove from vault",
                                         f"Forget {len(rows)} record(s)? The files stay on disk.") == QMessageBox.Yes:
            self.editing = None
            for r in rows:
                self.c.execute("DELETE FROM files WHERE id=?", (r["id"],))
                self.c.execute("INSERT OR IGNORE INTO ignored VALUES (?)", (r["id"],))
            self.c.commit(); self.refresh()

    def refetch(self):
        for r in self.selected():
            if r["url"]:
                self.win.api.add(r["url"], page_url=r["page"] or None)

    def relink(self):
        folder = QFileDialog.getExistingDirectory(self, "Folder to search for moved files")
        if not folder:
            return
        lost = {r["sha256"]: r["id"] for r in self.rows if r["missing"]}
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
                self.c.execute("UPDATE files SET path=? WHERE id=?", (path, jid))
            self.c.commit(); self.refresh()
            self.hint.setText(str(error) if error else f"Relinked {len(found)} of {len(lost)} missing file(s).")
        background(self, work, done)

    def export(self):
        path, _ = QFileDialog.getSaveFileName(self, "Export vault", "vault.json", "JSON (*.json)")
        if path:
            self.commit()
            rows = self.c.execute("SELECT %s FROM files" % ",".join(COLS)).fetchall()
            Path(path).write_text(json.dumps([record(self.c, dict(zip(COLS, r))) for r in rows], indent=1), "utf-8")

    def load(self):
        path, _ = QFileDialog.getOpenFileName(self, "Import vault", "", "JSON (*.json)")
        if path:
            try:
                restore(self.c, json.loads(Path(path).read_text("utf-8")), COLS)
                self.refresh()
            except (OSError, ValueError, AttributeError, KeyError) as e:
                log(f"vault import: {e}")
                self.hint.setText(f"Could not import: {e}")
