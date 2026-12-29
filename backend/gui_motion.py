"""Motion: dialogs and menus fade in, buttons press down, stickers peel and slap.
Everything here follows the View > Animations switch."""
from PySide6.QtCore import QEvent, QObject, QPoint, QPropertyAnimation, QVariantAnimation, Qt
from PySide6.QtWidgets import QAbstractButton, QApplication, QDialog, QMenu


class Motion(QObject):
    def __init__(self, win):
        super().__init__(win)
        self.win = win
        QApplication.instance().installEventFilter(self)

    def eventFilter(self, obj, event):
        kind = event.type()
        if kind not in (QEvent.Show, QEvent.MouseButtonPress, QEvent.MouseButtonRelease):
            return False
        if kind == QEvent.MouseButtonRelease:
            if isinstance(obj, QAbstractButton):
                home = obj.property("vg_home")
                if home is not None:
                    obj.move(home)
                    obj.setProperty("vg_home", None)
        elif not getattr(self.win, "animations_enabled", True):
            return False
        elif kind == QEvent.MouseButtonPress:
            if (isinstance(obj, QAbstractButton) and event.button() == Qt.LeftButton
                    and obj.isEnabled()):
                obj.setProperty("vg_home", obj.pos())
                obj.move(obj.pos() + QPoint(0, 2))
        elif isinstance(obj, (QDialog, QMenu)) and obj.isWindow():
            # Window opacity, not a graphics effect: effects can nest and misdraw.
            fade = QPropertyAnimation(obj, b"windowOpacity", obj)
            fade.setDuration(90 if isinstance(obj, QMenu) else 150)
            fade.setStartValue(0.0)
            fade.setEndValue(1.0)
            fade.start(QPropertyAnimation.DeleteWhenStopped)
        return False


def slap(layer, item):
    """The sticker drops from slightly lifted onto the shell, with a small squash."""
    win = layer.window()
    if not getattr(win, "animations_enabled", True):
        return
    anim = QVariantAnimation(layer)
    anim.setDuration(220)
    anim.setStartValue(1.14)
    anim.setKeyValueAt(0.6, 0.96)
    anim.setEndValue(1.0)

    def step(value):
        layer._lift = (item, float(value))
        layer.update()

    def done():
        layer._lift = None
        layer.update()

    anim.valueChanged.connect(step)
    anim.finished.connect(done)
    layer._slap = anim
    anim.start()
