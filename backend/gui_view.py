"""Top-bar menus for the newer features, and the List / Grid view of the downloads."""
import json, queue, threading
from pathlib import Path
from PySide6.QtCore import Qt, QSize, QRect, QTimer
from PySide6.QtGui import QPainter, QPixmap, QColor, QPalette, QShortcut, QKeySequence
from PySide6.QtWidgets import (QListView, QStackedWidget, QStyledItemDelegate, QStyle, QToolButton,
                               QAbstractItemView, QButtonGroup, QWidget, QHBoxLayout)
import settings, gui_stickers, gui_v15, gui_vault
from logging_setup import log

CARD = QSize(184, 156)

class Thumbs:
    """Makes thumbnails one at a time off the UI thread and remembers them."""
    def __init__(self):
        self.ready, self.pix, self.asked = queue.Queue(), {}, set()
        self.todo = queue.Queue()
        threading.Thread(target=self._work, daemon=True).start()

    def get(self, job):
        jid = job.get("id")
        if jid not in self.asked and job.get("status") == "done":
            self.asked.add(jid)
            self.todo.put(dict(job))
        return self.pix.get(jid)

    def _work(self):
        while True:
            job = self.todo.get()
            try:
                path = gui_v15._thumb(job)
            except Exception as e:
                log(f"grid thumbnail: {e}")
                continue
            if path:
                self.ready.put((job["id"], str(path)))

    def collect(self):
        got = False
        while not self.ready.empty():
            jid, path = self.ready.get()
            pix = QPixmap(path)
            if not pix.isNull():
                self.pix[jid] = pix.scaled(336, 184, Qt.KeepAspectRatio, Qt.SmoothTransformation)
                got = True
        return got

class CardDelegate(QStyledItemDelegate):
    def __init__(self, view, model, thumbs):
        super().__init__(view)
        self.model, self.thumbs = model, thumbs

    def sizeHint(self, *_):
        return CARD

    def paint(self, p, option, index):
        if not 0 <= index.row() < len(self.model.items):
            return
        job, pal = self.model.items[index.row()], option.palette
        p.save()
        p.setRenderHints(QPainter.Antialiasing | QPainter.SmoothPixmapTransform)
        card = option.rect.adjusted(5, 5, -5, -5)
        selected = bool(option.state & QStyle.State_Selected)
        accent, text = pal.color(QPalette.Highlight), pal.color(QPalette.Text)
        fill = QColor(accent if selected else text)
        fill.setAlpha(70 if selected else 28 if option.state & QStyle.State_MouseOver else 12)
        p.setPen(accent if selected else Qt.NoPen)
        p.setBrush(fill)
        p.drawRoundedRect(card, 10, 10)
        art = QRect(card.x() + 6, card.y() + 6, card.width() - 12, 92)
        name = str(job.get("filename") or job.get("url") or "")
        pix = self.thumbs.get(job)
        if pix:
            fit = pix.size().scaled(art.size(), Qt.KeepAspectRatio)
            p.drawPixmap(QRect(art.center().x() - fit.width() // 2, art.center().y() - fit.height() // 2,
                               fit.width(), fit.height()), pix)
        else:       # no picture: show the file type, big
            ext = Path(name).suffix.lstrip(".").upper()[:5] or "FILE"
            font = p.font(); font.setPointSize(16); font.setBold(True)
            p.setFont(font); p.setPen(accent); p.drawText(art, Qt.AlignCenter, ext)
            p.setFont(option.font)
        line = QRect(card.x() + 8, art.bottom() + 6, card.width() - 16, 18)
        p.setPen(text)
        p.drawText(line, Qt.AlignLeft | Qt.AlignVCenter,
                   option.fontMetrics.elidedText(name, Qt.ElideMiddle, line.width()))
        status = str(job.get("status") or "")
        total, done = job.get("size_total") or 0, job.get("size_done") or 0
        if status == "downloading" and total:
            status = f"downloading {min(100, int(100 * done / total))}%"
        muted = QColor(text); muted.setAlpha(150)
        p.setPen(QColor("#ff6b6b") if job.get("status") == "error" else muted)
        p.drawText(line.translated(0, 19), Qt.AlignLeft | Qt.AlignVCenter, status)
        p.restore()

class GridView(QListView):
    """Cards over the same model and selection as the table, so the toolbar,
    details panel and right-click menu work the same in both views."""
    def __init__(self, win):
        super().__init__()
        self.win, self.thumbs = win, Thumbs()
        self.setModel(win.model)
        self.setSelectionModel(win.table.selectionModel())
        self.setSelectionMode(QAbstractItemView.ExtendedSelection)
        self.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.setViewMode(QListView.IconMode)
        self.setResizeMode(QListView.Adjust)
        self.setMovement(QListView.Static)
        self.setUniformItemSizes(True)
        self.setVerticalScrollMode(QAbstractItemView.ScrollPerPixel)
        self.setMouseTracking(True)
        self.setMinimumHeight(120)
        self.setItemDelegate(CardDelegate(self, win.model, self.thumbs))
        self.setContextMenuPolicy(Qt.CustomContextMenu)
        self.customContextMenuRequested.connect(lambda pos: win.context_menu(pos, self))
        self.doubleClicked.connect(win._on_double_click)
        for seq, act in (("Alt+Up", "up"), ("Alt+Down", "down")):
            sc = QShortcut(QKeySequence(seq), self)
            sc.setContext(Qt.WidgetWithChildrenShortcut)
            sc.activated.connect(lambda a=act: win._reorder_selected(a))
        self.timer = QTimer(self)
        self.timer.timeout.connect(lambda: self.thumbs.collect() and self.viewport().update())
        self.timer.start(250)

    def paintEvent(self, event):
        super().paintEvent(event)
        if not self.win.model.items:
            p = QPainter(self.viewport())
            p.setPen(self.palette().color(QPalette.Text))
            p.drawText(self.viewport().rect(), Qt.AlignCenter, "Nothing to show here.")

def _view_file():
    return Path(settings.HOME) / "view.json"

def _add_views(win):
    at = win.split.indexOf(win.table)
    stack, grid = QStackedWidget(), GridView(win)
    win.split.insertWidget(at, stack)
    stack.addWidget(win.table)
    stack.addWidget(grid)
    win.view_stack, win.grid_view = stack, grid
    # The top-right corner of the menu bar: always visible, never squeezes the toolbar.
    corner = QWidget(win.menuBar())     # parented, or PySide deletes it on return
    win.view_corner = corner
    bar = QHBoxLayout(corner)
    bar.setContentsMargins(0, 1, 8, 1)
    bar.setSpacing(2)
    corner.setStyleSheet("QToolButton { padding: 1px 8px; border: 1px solid transparent; border-radius: 6px; }"
                         "QToolButton:checked { border-color: palette(highlight); }")
    group, buttons = QButtonGroup(win), []

    def show(mode):
        stack.setCurrentIndex(mode)
        buttons[mode].setChecked(True)
        try:
            _view_file().write_text(json.dumps({"grid": bool(mode)}), "utf-8")
        except OSError as e:
            log(f"view: {e}")

    for i, (text, tip) in enumerate((("☰ List", "List view (Ctrl+G switches)"), ("▦ Grid", "Grid view (Ctrl+G switches)"))):
        b = QToolButton()
        b.setText(text); b.setToolTip(tip); b.setCheckable(True)
        b.clicked.connect(lambda _=False, i=i: show(i))
        group.addButton(b); buttons.append(b); bar.addWidget(b)
    win.menuBar().setCornerWidget(corner, Qt.TopRightCorner)
    corner.show()
    try:
        saved = bool(json.loads(_view_file().read_text("utf-8")).get("grid"))
    except (OSError, ValueError, AttributeError):
        saved = False
    show(int(saved))
    win.set_view = show
    QShortcut(QKeySequence("Ctrl+G"), win).activated.connect(lambda: show(1 - stack.currentIndex()))

def _add_menus(win):
    bar = win.menuBar()
    bar.addAction("Vault").triggered.connect(lambda _=False: gui_vault.show_vault(win))
    auto = bar.addMenu("Automate")
    auto.addAction("Site rules…").triggered.connect(lambda _=False: win._auto.edit_rule())
    auto.addAction("Subscriptions…").triggered.connect(lambda _=False: win._auto.edit_subs())
    off = auto.addAction("Off-peak…")
    off.triggered.connect(lambda _=False: win._offpeak.menu())
    def held():
        n = len(win._offpeak.data["held"])
        off.setText(f"Off-peak ({n} held)…" if n else "Off-peak…")
    auto.aboutToShow.connect(held)
    shell = bar.addMenu("Shell")
    shell.addAction("Shell on / off\tCtrl+Shift+S").triggered.connect(lambda _=False: win.toggle_shell())
    shell.addAction("Stickers…").triggered.connect(lambda _=False: gui_stickers.sticker_menu(win))

def install(win):
    for part in (_add_views, _add_menus):     # one failing must not hide the other
        try:
            part(win)
        except Exception as e:
            log(f"view: {part.__name__} failed: {e}")
