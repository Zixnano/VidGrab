"""One Filter button for site and date, draggable top menus, Customize shell."""
import json
import threading

from PySide6.QtCore import QEvent, QObject, QPoint, QRect, Qt, QTimer
from PySide6.QtGui import QColor, QCursor, QPainter, QPalette
from PySide6.QtWidgets import (QApplication, QLineEdit, QListWidget, QListWidgetItem, QMenu, QToolButton,
                               QVBoxLayout, QWidget, QWidgetAction)

import settings
from logging_setup import log


class FilterButton(QToolButton):
    """Stands in for the two filter boxes, which stay hidden and hold the state."""

    def __init__(self, win):
        super().__init__()
        self.win = win
        self.setPopupMode(QToolButton.InstantPopup)
        self.setCursor(Qt.PointingHandCursor)
        self.menu_ = QMenu(self)
        self.menu_.aboutToShow.connect(self._fill)
        self.setMenu(self.menu_)
        self.sites = []
        self._load_sites()
        win.site_box.currentIndexChanged.connect(lambda _i: self._label())
        win.date_box.currentIndexChanged.connect(lambda _i: self._label())
        self._label()

    def _load_sites(self):
        def work():
            try:
                self.sites = self.win.api.sites() or []
            except Exception as e:
                log(f"site list: {e}")
        threading.Thread(target=work, daemon=True).start()

    def _label(self):
        site, date = self.win.site_box, self.win.date_box
        on = [b.currentText() for b in (site, date) if b.currentIndex() > 0]
        self.setText((", ".join(on) if on else "Filter") + "  \u25be")

    def _pick_site(self, site):
        box = self.win.site_box
        if box.findData(site) < 0:
            box.addItem(site, site)
        box.setCurrentIndex(box.findData(site))

    def _fill(self):
        m, box, date = self.menu_, self.win.site_box, self.win.date_box
        m.clear()
        m.addSection("Website")
        sites = list(self.sites)
        self._load_sites()      # ready for the next time it opens
        chosen = box.currentData() or ""
        self._add_site_list(sorted(set(sites) | ({chosen} - {""})), chosen)
        m.addSection("Date")
        for i in range(date.count()):
            a = m.addAction(date.itemText(i))
            a.setCheckable(True)
            a.setChecked(i == date.currentIndex())
            a.triggered.connect(lambda _=False, n=i: date.setCurrentIndex(n))

    def _add_site_list(self, sites, chosen):
        """A search box over a short scrolling list. One menu row per site made
        the menu spread into columns across the whole screen."""
        m = self.menu_
        panel = QWidget(m)
        column = QVBoxLayout(panel)
        column.setContentsMargins(8, 4, 8, 4)
        search = QLineEdit(panel)
        search.setPlaceholderText("Find a site\u2026")
        search.setClearButtonEnabled(True)
        rows = QListWidget(panel)
        rows.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        rows.setTextElideMode(Qt.ElideMiddle)
        rows.setUniformItemSizes(True)
        for site in [""] + sites:
            item = QListWidgetItem(("\u2713  " if site == chosen else "     ") + (site or "All sites"))
            item.setData(Qt.UserRole, site)
            item.setToolTip(site)
            rows.addItem(item)
            if site == chosen:
                rows.setCurrentItem(item)
        row = max(rows.sizeHintForRow(0), 20)
        rows.setFixedSize(280, row * min(rows.count(), 10) + 2 * rows.frameWidth() + 4)
        column.addWidget(search)
        column.addWidget(rows)

        def pick(item):
            m.close()
            self._pick_site(item.data(Qt.UserRole))

        def narrow(text):
            text = text.strip().lower()
            for i in range(rows.count()):
                item = rows.item(i)
                item.setHidden(bool(text) and text not in item.data(Qt.UserRole).lower())

        def first_match():
            for i in range(rows.count()):
                if not rows.item(i).isHidden():
                    return pick(rows.item(i))

        search.textChanged.connect(narrow)
        search.returnPressed.connect(first_match)
        rows.itemClicked.connect(pick)
        action = QWidgetAction(m)
        action.setDefaultWidget(panel)
        m.addAction(action)

        def ready():
            search.setFocus()
            if rows.currentItem():
                rows.scrollToItem(rows.currentItem())
        QTimer.singleShot(0, search, ready)


class MenuDrag(QObject):
    """Hold a top menu and drag it sideways to move it. The order is saved."""

    def __init__(self, bar):
        super().__init__(bar)
        self.bar, self.held, self.start = bar, None, None
        self.strip = None
        self.path = settings.HOME / "menu_order.json"
        self.restore()
        QApplication.instance().installEventFilter(self)

    def order(self):
        return [a.text() for a in self.bar.actions()]

    def restore(self):
        try:
            names = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return
        found = {a.text(): a for a in self.bar.actions()}
        for name in names:
            if name in found:          # menus added later keep their place at the end
                a = found.pop(name)
                self.bar.removeAction(a)
                self.bar.addAction(a)
        for a in found.values():
            self.bar.removeAction(a)
            self.bar.addAction(a)

    def apply(self, acts):
        """Put the menus in this order and remember it."""
        for a in acts:
            self.bar.removeAction(a)
            self.bar.addAction(a)
        try:
            self.path.write_text(json.dumps(self.order()), encoding="utf-8")
        except OSError as e:
            log(f"menu order not saved: {e}")

    def _under(self, event):
        return self.bar.actionAt(self.bar.mapFromGlobal(event.globalPosition().toPoint()))

    def eventFilter(self, obj, event):
        # Watched app-wide: an open menu takes the mouse away from the bar.
        kind = event.type()
        if kind == QEvent.MouseButtonPress and event.button() == Qt.LeftButton:
            if self.strip is None:
                self.held = self._under(event)
                self.start = event.globalPosition().toPoint()
        elif kind == QEvent.MouseMove and self.held is not None:
            if not event.buttons() & Qt.LeftButton:
                if self.strip is None:
                    self.held = None
                    return False
            at = event.globalPosition().toPoint()
            if self.strip is None:
                if abs(at.x() - self.start.x()) < 12:
                    return False
                popup = QApplication.activePopupWidget()
                if popup is not None:
                    popup.close()
                self.bar.setActiveAction(None)
                self.strip = DragStrip(self, self.held, self.start)
            self.strip.drag_to(at)
            return True
        elif kind == QEvent.MouseButtonRelease and self.held is not None:
            self.held = None
            if self.strip is not None:
                self.strip.drop()
                return True
        return False


class DragStrip(QWidget):
    """Lies over the menu bar during a drag: the held menu follows the mouse and
    the others slide out of its way."""

    def __init__(self, owner, held, start):
        bar = owner.bar
        super().__init__(bar)
        self.owner, self.held, self.dropping = owner, held, False
        self.acts = [a for a in bar.actions() if a.isVisible()]
        rects = [bar.actionGeometry(a) for a in self.acts]
        whole = bar.grab()
        ratio = whole.devicePixelRatio()
        self.pix = {a: whole.copy(int(r.x() * ratio), int(r.y() * ratio),
                                  int(r.width() * ratio), int(r.height() * ratio))
                    for a, r in zip(self.acts, rects)}
        for p in self.pix.values():
            p.setDevicePixelRatio(ratio)
        self.back = whole.toImage().pixelColor(whole.width() - 3, whole.height() // 2)
        self.widths = {a: r.width() for a, r in zip(self.acts, rects)}
        self.left, self.top, self.high = rects[0].x(), rects[0].y(), rects[0].height()
        self.gap = rects[1].x() - rects[0].x() - rects[0].width() if len(rects) > 1 else 0
        self.x = {a: float(r.x()) for a, r in zip(self.acts, rects)}
        self.grip = bar.mapFromGlobal(start).x() - self.x[held]
        self.smooth = getattr(bar.window(), "animations_enabled", True)
        self.setAttribute(Qt.WA_TransparentForMouseEvents)
        self.setGeometry(bar.rect())
        self.tick = QTimer(self)
        self.tick.timeout.connect(self._step)
        self.tick.start(15)
        self.show()
        self.raise_()

    def _slots(self):
        at, out = self.left, {}
        for a in self.acts:
            out[a] = at
            at += self.widths[a] + self.gap
        return out

    def drag_to(self, global_pos):
        x = self.owner.bar.mapFromGlobal(global_pos).x() - self.grip
        x = max(0, min(x, self.width() - self.widths[self.held]))
        self.x[self.held] = float(x)
        middle = x + self.widths[self.held] / 2
        others = [a for a in self.acts if a is not self.held]
        slots = self._slots()
        index = self.acts.index(self.held)
        while index < len(others) and middle > slots[others[index]] + self.widths[others[index]] / 2:
            index += 1
            self.acts = others[:index] + [self.held] + others[index:]
            slots = self._slots()
        while index > 0 and middle < slots[others[index - 1]] + self.widths[others[index - 1]] / 2:
            index -= 1
            self.acts = others[:index] + [self.held] + others[index:]
            slots = self._slots()
        self.update()

    def drop(self):
        self.dropping = True

    def _step(self):
        moving = False
        for a, target in self._slots().items():
            if a is self.held and not self.dropping:
                continue
            gap = target - self.x[a]
            if self.smooth and abs(gap) > 0.6:
                self.x[a] += gap * 0.25
                moving = True
            else:
                self.x[a] = float(target)
        self.update()
        if self.dropping and not moving:
            self.tick.stop()
            self.owner.apply(self.acts)
            self.owner.strip = None
            self.hide()
            self.deleteLater()

    def paintEvent(self, _event):
        p = QPainter(self)
        p.fillRect(self.rect(), self.back)
        for a in self.acts:
            if a is not self.held:
                p.drawPixmap(QPoint(round(self.x[a]), self.top), self.pix[a])
        lifted = QRect(round(self.x[self.held]), self.top, self.widths[self.held], self.high)
        accent = self.palette().color(QPalette.Highlight)
        fill = QColor(accent)
        fill.setAlpha(60)
        p.drawPixmap(lifted.topLeft(), self.pix[self.held])
        p.setPen(accent)
        p.setBrush(fill)
        p.drawRoundedRect(lifted.adjusted(0, 0, -1, -1), 5, 5)


def customize_shell(win):
    """Open Settings on the Theme page, where the shell colors are."""
    from gui_main import SettingsDialog
    dlg = SettingsDialog(win, win.api)
    for i in range(dlg.nav.list.count()):
        if dlg.nav.list.item(i).text() == "Theme":
            dlg.nav.list.setCurrentRow(i)
    dlg.exec()


def install_topbar(win):
    box = win.site_box
    layout = box.parentWidget().layout()
    win._filter_button = FilterButton(win)
    layout.insertWidget(layout.indexOf(box), win._filter_button)
    box.hide()
    win.date_box.hide()
    for action in win.menuBar().actions():
        if action.text() == "Shell" and action.menu():
            action.menu().addAction("Customize shell\u2026").triggered.connect(
                lambda _=False: customize_shell(win))
    win._menu_drag = MenuDrag(win.menuBar())
    import gui_motion
    win._motion = gui_motion.Motion(win)
    import gui_more
    gui_more.start_minimized(win)
