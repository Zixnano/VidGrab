"""Responsive layout: columns always fit the table, the header right-click menu
toggles columns, and the detail pane is never squeezed below its buttons."""
from PySide6.QtCore import QEvent, QObject, QPoint, Qt, QTimer
from PySide6.QtWidgets import QApplication, QLabel, QMenu

# Logical columns: 0 Name, 1 Size, 2 Progress, 3 Speed, 4 Status,
# 5 Category, 6 Completed, 7 ETA, 8 Source.
FLOOR = {0: 160, 1: 70, 2: 90, 3: 65, 4: 65, 5: 80, 6: 90, 7: 50, 8: 70,
         9: 55, 10: 90, 11: 80, 12: 90, 13: 80, 14: 70}
WIDE = {0: 340, 1: 85, 2: 120, 3: 85, 4: 90, 5: 110, 6: 130, 7: 65, 8: 100,
        9: 70, 10: 130, 11: 120, 12: 130, 13: 100, 14: 80}
EXTRA = {9, 10, 11, 12, 13, 14}                 # off until toggled on
DROP_FIRST = (14, 13, 12, 11, 10, 9, 6, 7, 8, 5, 3, 4, 1, 2)   # narrow window: hidden in this order
SHORT_WINDOW = 780                      # below this the activity log hides


class ColumnFit(QObject):
    def __init__(self, table, read_state, write_state):
        super().__init__(table)
        self.table, self.write = table, write_state
        state = read_state()
        self.off = {int(c) for c in state.get("hidden_cols", []) if int(c) != 0}
        known = int(state.get("known_cols", 9))
        self.off |= {c for c in EXTRA if c >= known}
        write_state({"known_cols": 15, "hidden_cols": sorted(self.off)})
        self.want = dict(WIDE)
        self.want.update({int(k): int(v) for k, v in state.get("col_widths", {}).items()})
        self.forced = set()      # hidden by large text size
        self.busy = False
        hh = table.horizontalHeader()
        hh.setStretchLastSection(False)
        hh.setMinimumSectionSize(40)
        table.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        hh.setContextMenuPolicy(Qt.CustomContextMenu)
        hh.customContextMenuRequested.connect(self.menu)
        hh.sectionResized.connect(self.dragged)
        table.viewport().installEventFilter(self)
        QTimer.singleShot(0, self.fit)

    def eventFilter(self, obj, e):
        if e.type() in (QEvent.Resize, QEvent.Show):
            self.fit()
        return False

    def fit(self):
        width = self.table.viewport().width()
        if self.busy or width < 50:
            return
        self.busy = True
        try:
            hh = self.table.horizontalHeader()
            hh.setStretchLastSection(False)
            count = hh.count()
            show = [c for c in range(count) if c not in self.off and c not in self.forced]
            for c in DROP_FIRST:
                if sum(FLOOR[i] for i in show) <= width:
                    break
                if c in show:
                    show.remove(c)
            for c in range(count):
                self.table.setColumnHidden(c, c not in show)
            # Every column gets its floor, the spare is shared by preferred width.
            spare = max(0, width - sum(FLOOR[c] for c in show))
            extra = {c: max(1, self.want[c] - FLOOR[c]) for c in show}
            total = sum(extra.values())
            sizes = {c: FLOOR[c] + spare * extra[c] // total for c in show}
            sizes[0] += width - sum(sizes.values())     # rounding goes to Name
            for c, w in sizes.items():
                hh.resizeSection(c, w)
        finally:
            self.busy = False

    def dragged(self, col, _old, new):
        """Only a real mouse drag changes a preferred width."""
        if self.busy or new <= 0 or not QApplication.mouseButtons() & Qt.LeftButton:
            return
        self.want[col] = max(FLOOR[col], new)
        self.write({"col_widths": {str(k): v for k, v in self.want.items()}})
        QTimer.singleShot(150, self.settle)

    def settle(self):
        if QApplication.mouseButtons() & Qt.LeftButton:
            QTimer.singleShot(150, self.settle)
        else:
            self.fit()

    def dropdown(self, col, sort):
        """Left-click on a header other than Name: sort, hide, or pick columns."""
        hh = self.table.horizontalHeader()
        m = QMenu(hh)
        up = m.addAction("Sort ascending")
        down = m.addAction("Sort descending")
        hide = m.addAction("Hide this column")
        m.addSeparator()
        more = m.addAction("Choose columns\u2026")
        pos = hh.viewport().mapToGlobal(QPoint(hh.sectionViewportPosition(col), hh.height()))
        picked = m.exec(pos)
        if picked is up or picked is down:
            sort(col, picked is up)
        elif picked is hide:
            self.off.add(col)
            self.write({"hidden_cols": sorted(self.off)})
            self.fit()
        elif picked is more:
            self.menu(QPoint(hh.sectionViewportPosition(col), hh.height()))

    def menu(self, pos):
        hh = self.table.horizontalHeader()
        m = QMenu(hh)
        for c in range(1, hh.count()):
            name = self.table.model().headerData(c, Qt.Horizontal, Qt.DisplayRole)
            a = m.addAction(str(name).rstrip(" \u25b4\u25be\u25b2\u25bc"))
            a.setCheckable(True)
            a.setChecked(c not in self.off)
            a.setData(c)
        m.addSeparator()
        reset = m.addAction("Reset columns")
        picked = m.exec(hh.mapToGlobal(pos))
        if picked is None:
            return
        if picked is reset:
            self.off, self.want = set(EXTRA), dict(WIDE)
            self.write({"col_widths": {}})
        else:
            self.off ^= {picked.data()}
        self.write({"hidden_cols": sorted(self.off)})
        self.fit()


class PaneFit(QObject):
    """Give the detail pane the height it needs when the window allows it."""
    def __init__(self, win):
        super().__init__(win)
        self.win = win
        self.timer = QTimer(self)
        self.timer.setSingleShot(True)
        self.timer.timeout.connect(self.fit)
        for w in (win, win.detail_pane):
            w.installEventFilter(self)

    def eventFilter(self, obj, e):
        if e.type() in (QEvent.Resize, QEvent.Show, QEvent.LayoutRequest):
            self.timer.start(30)
        return False

    def fit(self):
        w = self.win
        title = w.findChild(QLabel, "ToolbarTitle")
        if title is not None:          # narrow window: the buttons need the room
            title.setVisible(w.width() >= 1300)
        search = getattr(w, "search", None)   # the theme gives it a 200 px minimum
        if search is not None:
            css = "#Search { min-width: 60px; }" if w.width() < 1300 else ""
            if search.styleSheet() != css:
                search.setStyleSheet(css)
        log_on = (w.height() >= SHORT_WINDOW and not getattr(w, "_scale_compact", False)
                  and not getattr(w, "_blanc", False))
        changed = False
        for part in (getattr(w, "_log_label", None), getattr(w, "log", None)):
            if part is not None and part.isHidden() == log_on:
                part.setVisible(log_on)
                changed = True
        if not w.detail_pane.isVisible():
            return
        sizes = w.split.sizes()
        total = sum(sizes)
        need = min(w.detail_pane.minimumSizeHint().height(), total - w.table.minimumHeight())
        # Height freed by hiding the log goes to the list, not the detail pane.
        if len(sizes) == 2 and (sizes[1] < need or (changed and not log_on and sizes[1] > need + 30)):
            w.split.setSizes([total - need, need])
