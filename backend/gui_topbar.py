"""One Filter button for site and date, draggable top menus, Customize shell."""
import json
import threading

from PySide6.QtCore import QEvent, QObject, Qt
from PySide6.QtGui import QCursor
from PySide6.QtWidgets import QApplication, QMenu, QToolButton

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
        for site in [""] + sorted(set(sites) | ({chosen} - {""})):
            a = m.addAction(site or "All sites")
            a.setCheckable(True)
            a.setChecked(site == chosen)
            a.triggered.connect(lambda _=False, s=site: self._pick_site(s))
        m.addSection("Date")
        for i in range(date.count()):
            a = m.addAction(date.itemText(i))
            a.setCheckable(True)
            a.setChecked(i == date.currentIndex())
            a.triggered.connect(lambda _=False, n=i: date.setCurrentIndex(n))


class MenuDrag(QObject):
    """Hold a top menu and drag it sideways to move it. The order is saved."""

    def __init__(self, bar):
        super().__init__(bar)
        self.bar, self.held, self.start = bar, None, None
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

    def move(self, held, target):
        acts = self.bar.actions()
        if held is target or held not in acts or target not in acts:
            return
        to = acts.index(target)
        self.bar.removeAction(held)
        rest = self.bar.actions()
        self.bar.insertAction(rest[to] if to < len(rest) else None, held)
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
            self.held = self._under(event)
            self.start = event.globalPosition().toPoint()
        elif kind == QEvent.MouseButtonRelease and self.held is not None:
            held, self.held = self.held, None
            if (event.globalPosition().toPoint() - self.start).manhattanLength() < 12:
                return False
            target = self._under(event)
            if target is not None and target is not held:
                popup = QApplication.activePopupWidget()
                if popup is not None:
                    popup.close()
                self.move(held, target)
                return True
        return False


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
