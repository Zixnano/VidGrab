"""Stickers on the handheld shell. Click one to get its handles: drag to move,
corner to resize, top knob to rotate. Double-click opens the editor (border,
ripped edge, crinkle). Nothing here may stop the app from running."""
import json, math, random, time
from pathlib import Path
from PySide6.QtCore import Qt, QEvent, QRect, QRectF, QPointF, QTimer
from PySide6.QtGui import QCursor, QImage, QPainter, QRegion, QTransform, QIcon, QPixmap, QColor, QPen
from PySide6.QtWidgets import (QApplication, QWidget, QMenu, QFileDialog, QMessageBox, QDialog, QVBoxLayout, QHBoxLayout,
                               QFormLayout, QSlider, QLabel, QPushButton, QColorDialog)
import settings
from logging_setup import log

LOOK = ("outline", "tear", "crinkle", "color", "seed", "style")
MIN_SIZE, MAX_SIZE = 30, 600

def _dir():
    d = Path(settings.DB_PATH).parent / "stickers"
    d.mkdir(parents=True, exist_ok=True)
    return d

def make_sticker(src):
    """Picture -> transparent cut-out PNG (the effects are added when drawn). Returns file name."""
    from PIL import Image, ImageDraw, ImageOps, ImageChops
    im = ImageOps.exif_transpose(Image.open(src)).convert("RGBA")
    im.thumbnail((420, 420), Image.LANCZOS)
    alpha = im.getchannel("A")
    if alpha.getextrema()[0] > 250:
        # No transparency: cut away the plain background that touches the edges.
        w, h = im.size
        rgb = im.convert("RGB")
        pad = Image.new("RGB", (w + 2, h + 2), rgb.getpixel((0, 0)))
        pad.paste(rgb, (1, 1))
        key = (255, 0, 254)
        ImageDraw.floodfill(pad, (0, 0), key, thresh=40)
        diff = ImageChops.difference(pad.crop((1, 1, w + 1, h + 1)), Image.new("RGB", (w, h), key))
        r, g, b = diff.split()
        cut = ImageChops.lighter(ImageChops.lighter(r, g), b).point(lambda v: 255 if v else 0)
        if sum(cut.histogram()[255:]) > w * h * 0.05:    # else keep the whole picture
            alpha = cut
            im.putalpha(alpha)
    box = alpha.getbbox()
    if box:
        im = im.crop(box)
    name = f"cut_{int(time.time() * 1000)}.png"
    im.save(_dir() / name)
    return name

def defaults_for(name):
    # Stickers from the first version already have their border baked in.
    return {"outline": 0 if name.startswith("st_") else 10, "tear": 0, "crinkle": 0,
            "color": "#ffffff", "seed": random.randrange(1, 10 ** 6)}

_cache = {}

def picture(it):
    """The finished sticker as a QImage, cached by file and look."""
    key = (it["file"],) + tuple(it.get(k) for k in LOOK)
    if key not in _cache:
        path = _dir() / it["file"]
        img = QImage()
        try:
            from PIL import Image
            from sticker_styles import styled
            look = {k: it[k] for k in LOOK if k in it}
            look.setdefault("outline", 0 if it["file"].startswith("st_") else 10)
            out = styled(Image.open(path), look)
            img = QImage(out.tobytes("raw", "RGBA"), out.width, out.height, out.width * 4,
                         QImage.Format_RGBA8888).copy()
        except Exception as e:
            log(f"sticker {it['file']}: {e}")
            img = QImage(str(path))
        if len(_cache) > 80:
            _cache.clear()
        _cache[key] = img
    return _cache[key]

class Editor(QDialog):
    """Live preview with sliders. `item` is only changed when you press Save."""
    SLIDERS = (("size", "Size", MIN_SIZE, MAX_SIZE, 90), ("rot", "Rotate", -180, 180, 0),
               ("outline", "White border", 0, 30, 10), ("tear", "Ripped edge", 0, 24, 0),
               ("crinkle", "Crinkle", 0, 100, 0))

    def __init__(self, parent, item, new=False):
        super().__init__(parent)
        self.setWindowTitle("Sticker editor")
        self.item, self.work, self.deleted = item, dict(item), False
        box = QHBoxLayout(self)
        self.view = QLabel()
        self.view.setFixedSize(360, 360)
        self.view.setAlignment(Qt.AlignCenter)
        self.view.setStyleSheet("background:#777a80; border-radius:10px;")
        box.addWidget(self.view)
        side = QVBoxLayout(); box.addLayout(side)
        form = QFormLayout(); side.addLayout(form)
        self.sliders = {}
        self.redraw = QTimer(self); self.redraw.setSingleShot(True); self.redraw.timeout.connect(self.preview)
        for key, label, lo, hi, fallback in self.SLIDERS:
            s = QSlider(Qt.Horizontal)
            s.setRange(lo, hi); s.setMinimumWidth(220)
            value = self.work.get(key, fallback)
            if key == "rot" and value > 180:
                value -= 360
            s.setValue(int(value))
            s.valueChanged.connect(lambda v, k=key: (self.work.__setitem__(k, v), self.redraw.start(40)))
            form.addRow(label, s)
            self.sliders[key] = s
        for text, fn in (("Border color…", self.color), ("Shuffle rips and creases", self.shuffle)):
            b = QPushButton(text); b.setAutoDefault(False); b.clicked.connect(lambda _=False, fn=fn: fn())
            side.addWidget(b)
        side.addStretch(1)
        row = QHBoxLayout(); side.addLayout(row)
        if not new:
            b = QPushButton("Remove"); b.setAutoDefault(False); b.clicked.connect(lambda: self.remove())
            row.addWidget(b)
        row.addStretch(1)
        cancel = QPushButton("Cancel"); cancel.clicked.connect(self.reject); row.addWidget(cancel)
        save = QPushButton("Stick it on" if new else "Save"); save.setDefault(True)
        save.clicked.connect(self.accept); row.addWidget(save)
        self.preview()

    def color(self):
        c = QColorDialog.getColor(QColor(self.work.get("color", "#ffffff")), self, "Border color")
        if c.isValid():
            self.work["color"] = c.name(); self.preview()

    def shuffle(self):
        self.work["seed"] = random.randrange(1, 10 ** 6); self.preview()

    def remove(self):
        self.deleted = True
        self.accept()

    def preview(self):
        img = picture(self.work)
        if img.isNull():
            return
        # Grows with the size slider, but always fits the box.
        side = int(120 + 220 * (self.work.get("size", 90) - MIN_SIZE) / (MAX_SIZE - MIN_SIZE))
        pix = QPixmap.fromImage(img).scaled(side, side, Qt.KeepAspectRatio, Qt.SmoothTransformation)
        pix = pix.transformed(QTransform().rotate(self.work.get("rot", 0)), Qt.SmoothTransformation)
        if pix.width() > 356 or pix.height() > 356:
            pix = pix.scaled(356, 356, Qt.KeepAspectRatio, Qt.SmoothTransformation)
        self.view.setPixmap(pix)

    def accept(self):
        self.item.update(self.work)
        super().accept()

class StickerLayer(QWidget):
    def __init__(self, shell):
        super().__init__(shell)
        self.items, self.drag, self.selected = [], None, None
        try:
            self.items = json.loads((_dir() / "layout.json").read_text("utf-8"))
        except (OSError, ValueError):
            pass
        self.items = [i for i in (self.items if isinstance(self.items, list) else []) if isinstance(i, dict)
                      and isinstance(i.get("file"), str) and all(isinstance(i.get(k), (int, float)) for k in ("x", "y", "size"))]
        self.setMouseTracking(True)
        self.idle = QTimer(self); self.idle.setSingleShot(True); self.idle.timeout.connect(lambda: self.select(None))
        shell.installEventFilter(self)
        QApplication.instance().installEventFilter(self)   # click elsewhere deselects
        self.sync()

    def save(self):
        try:
            (_dir() / "layout.json").write_text(json.dumps(self.items), "utf-8")
        except OSError as e:
            log(f"stickers: could not save layout ({e})")

    def _geom(self, it):
        img = picture(it)
        if img.isNull():
            return None
        s = it["size"] / max(img.width(), img.height())
        t = QTransform()
        t.translate(it["x"] * self.width(), it["y"] * self.height())
        t.rotate(it.get("rot", 0))
        t.scale(s, s)
        t.translate(-img.width() / 2, -img.height() / 2)
        return img, t

    def handles(self, it):
        """(resize point, rotate point) of a sticker, in layer coordinates."""
        img, t = self._geom(it)
        clamp = lambda p: QPointF(min(self.width() - 9, max(9, p.x())), min(self.height() - 9, max(9, p.y())))
        top = t.map(QPointF(img.width() / 2, 0))
        centre = QPointF(it["x"] * self.width(), it["y"] * self.height())
        v = top - centre
        length = math.hypot(v.x(), v.y()) or 1
        return clamp(t.map(QPointF(img.width(), img.height()))), clamp(top + v * (18 / length))

    def sync(self):
        """Cover the shell, but only take paint and clicks where a sticker is,
        never over the screen (handles of the selected sticker excepted)."""
        self.setGeometry(self.parentWidget().rect())
        region = QRegion()
        for it in self.items:
            g = self._geom(it)
            if g:
                region += QRegion(g[1].mapRect(QRectF(g[0].rect())).toAlignedRect())
        inner = self.parentWidget().inner
        region -= QRegion(QRect(inner.mapTo(self.parentWidget(), inner.rect().topLeft()), inner.size()))
        if self.selected is not None and self._geom(self.selected):
            for p in self.handles(self.selected):
                region += QRegion(QRect(int(p.x()) - 10, int(p.y()) - 10, 20, 20))
        if region.isEmpty():
            self.hide()
        else:
            self.setMask(region)
            self.show()
            self.raise_()
        self.update()

    def select(self, it):
        self.selected = it
        if it is not None:
            self.idle.start(6000)
        self.sync()

    def eventFilter(self, obj, e):
        if (e.type() == QEvent.MouseButtonPress and self.selected is not None and obj is not self
                and isinstance(obj, QWidget) and obj.window() is self.window()):
            self.select(None)
        if obj is self.parentWidget() and e.type() in (QEvent.Resize, QEvent.StyleChange,
                                                      QEvent.PaletteChange):
            self._surface = None          # the shell changed shape or color
        if obj is self.parentWidget() and e.type() in (QEvent.Resize, QEvent.Show, QEvent.LayoutRequest):
            self.sync()
        return False

    def paintEvent(self, _e):
        import gui_relief
        p = QPainter(self)
        p.setRenderHints(QPainter.Antialiasing | QPainter.SmoothPixmapTransform)
        for it in self.items:
            g = self._geom(it)
            if g:
                lift = getattr(self, "_lift", None)
                if self.drag and it is self.selected:
                    lift = (it, 1.08)            # peeled up while it is carried
                if lift and lift[0] is it:
                    c = g[1].map(QPointF(g[0].width() / 2, g[0].height() / 2))
                    k = lift[1]
                    p.setTransform(g[1] * QTransform(k, 0, 0, k, c.x() * (1 - k), c.y() * (1 - k)))
                    p.drawImage(0, 0, g[0])
                else:
                    gui_relief.draw(self, p, it, g[0], g[1])
        it = self.selected
        if it is None or not self._geom(it):
            return
        img, t = self._geom(it)
        p.resetTransform()
        p.setPen(QPen(QColor("#22c4d8"), 1.5, Qt.DashLine))
        p.drawPolygon(t.mapToPolygon(img.rect()))
        p.setPen(QPen(QColor("white"), 2)); p.setBrush(QColor("#22c4d8"))
        resize, rotate = self.handles(it)
        p.drawRect(QRectF(resize.x() - 6, resize.y() - 6, 12, 12))
        p.drawEllipse(rotate, 7, 7)

    def add(self, name, look=None):
        it = {"file": name, "x": 0.89, "y": 0.81, "size": 80, "rot": 0}
        it.update(look or defaults_for(name))
        self.items.append(it)
        self.save(); self.select(it)
        return it

    def edit(self, it, new=False):
        dlg = Editor(self.window(), it, new)
        ok = dlg.exec()
        if (not ok and new) or dlg.deleted:
            if it in self.items:
                self.items.remove(it)
            self.selected = None
        self.save(); self.sync()

    def _at(self, pos):
        for it in reversed(self.items):
            g = self._geom(it)
            if g and g[1].inverted()[0].map(pos).x() >= 0 and QRectF(g[0].rect()).contains(g[1].inverted()[0].map(pos)):
                return it

    def _centre(self, it):
        return QPointF(it["x"] * self.width(), it["y"] * self.height())

    def mousePressEvent(self, e):
        pos = e.position()
        sel = self.selected
        if sel is not None and e.button() == Qt.LeftButton and self._geom(sel):
            for mode, point in zip(("size", "rot"), self.handles(sel)):
                if math.hypot(pos.x() - point.x(), pos.y() - point.y()) <= 11:
                    d = pos - self._centre(sel)
                    self.drag = (mode, math.hypot(d.x(), d.y()) or 1, math.degrees(math.atan2(d.y(), d.x())),
                                 sel["size"], sel.get("rot", 0))
                    self.idle.stop()
                    return
        it = self._at(pos)
        if it is None:
            return self.select(None)
        self.items.remove(it); self.items.append(it)
        self.select(it)
        if e.button() == Qt.RightButton:
            self.menu(it, e.globalPosition().toPoint())
        else:
            self.drag = ("move", pos - self._centre(it))
            self.idle.stop()

    def menu(self, it, at):
        m = QMenu(self)
        acts = {m.addAction(t): k for k, t in
                (("edit", "Edit…"), ("big", "Bigger"), ("small", "Smaller"), ("left", "Rotate left"),
                 ("right", "Rotate right"), ("copy", "Duplicate"), ("back", "Send to back"), ("del", "Remove"))}
        from sticker_styles import STYLES
        borders = QMenu("Border style", m)
        m.insertMenu(list(acts)[1], borders)
        styles = {}
        for name in STYLES:
            a = borders.addAction(name.capitalize())
            a.setCheckable(True)
            a.setChecked(it.get("style", "classic") == name)
            styles[a] = name
        picked = m.exec(at)
        if picked in styles:
            it["style"] = styles[picked]      # this sticker only
            self.save(); self.sync()
            return
        k = acts.get(picked)
        if k == "edit":
            return self.edit(it)
        if k == "del":
            self.items.remove(it); self.selected = None
        elif k == "copy":
            self.items.append(dict(it, x=max(0.02, it["x"] - 0.05), y=max(0.02, it["y"] - 0.05)))
        elif k == "back":
            self.items.remove(it); self.items.insert(0, it)
        elif k in ("left", "right"):
            it["rot"] = (it.get("rot", 0) + (15 if k == "right" else -15)) % 360
        elif k:
            it["size"] = max(MIN_SIZE, min(MAX_SIZE, it["size"] * (1.25 if k == "big" else 0.8)))
        self.save(); self.sync()

    def mouseMoveEvent(self, e):
        if not self.drag or self.selected is None:
            return
        it, pos = self.selected, e.position()
        if self.drag[0] == "move":
            c = pos - self.drag[1]
            it["x"] = min(0.99, max(0.01, c.x() / self.width()))
            it["y"] = min(0.99, max(0.01, c.y() / self.height()))
        else:
            mode, dist, angle, size, rot = self.drag
            d = pos - self._centre(it)
            if mode == "size":
                it["size"] = max(MIN_SIZE, min(MAX_SIZE, size * math.hypot(d.x(), d.y()) / dist))
            else:
                new = rot + math.degrees(math.atan2(d.y(), d.x())) - angle
                if e.modifiers() & Qt.ShiftModifier:
                    new = round(new / 15) * 15
                it["rot"] = new % 360
        self.sync()

    def mouseReleaseEvent(self, _e):
        if self.drag:
            self.drag = None
            if self.selected is not None:
                import gui_motion
                gui_motion.slap(self, self.selected)
            self.save()
            self.idle.start(6000)

    def mouseDoubleClickEvent(self, e):
        it = self._at(e.position())
        if it is not None:
            self.drag = None
            self.edit(it)

    def wheelEvent(self, e):
        it = self._at(e.position())
        step = 1 if (e.angleDelta().y() or e.angleDelta().x()) > 0 else -1
        if it:
            if e.modifiers() & Qt.ShiftModifier:
                it["rot"] = (it.get("rot", 0) + 5 * step) % 360
            else:
                it["size"] = max(MIN_SIZE, min(MAX_SIZE, it["size"] * (1.08 if step > 0 else 0.93)))
            self.save(); self.select(it)

def attach(shell):
    if shell is not None and getattr(shell, "_stickers", None) is None:
        shell._stickers = StickerLayer(shell)

def sticker_menu(win, button=None):
    if win.shell is None:
        win.toggle_shell()
    if win.shell is None:
        return
    attach(win.shell)
    layer = win.shell._stickers
    m = QMenu(win)
    new = m.addAction("New sticker from picture…")
    lib, edits = {}, {}
    saved = sorted(list(_dir().glob("cut_*.png")) + list(_dir().glob("st_*.png")),
                   key=lambda f: f.stat().st_mtime, reverse=True)[:12]
    if saved:
        m.addSeparator()
        for f in saved:
            lib[m.addAction(QIcon(QPixmap(str(f))), "Stick on again")] = f.name
    if layer.items:
        sub = m.addMenu("Edit a sticker on the shell")
        for it in layer.items:
            edits[sub.addAction(QIcon(QPixmap.fromImage(picture(it))), "Edit…")] = it
    loads = {}
    layouts_file = _dir() / "layouts.json"
    try:
        layouts = json.loads(layouts_file.read_text("utf-8"))
    except (OSError, ValueError):
        layouts = {}
    keep = m.addAction("Save this layout") if layer.items else None
    if layouts:
        sub = m.addMenu("Load a layout")
        for name in layouts:
            loads[sub.addAction(name)] = name
    renames, drops = {}, {}
    if layouts:
        for title, store in (("Rename a layout", renames), ("Delete a layout", drops)):
            sub = m.addMenu(title)
            for name in layouts:
                store[sub.addAction(name)] = name
    # The status bar button passes itself; the Shell menu passes nothing.
    picked = m.exec(QCursor.pos() if button is None else button.mapToGlobal(button.rect().topLeft()))
    if picked in renames or picked in drops:
        old = renames.get(picked) or drops.get(picked)
        if picked in drops:
            layouts.pop(old, None)
        else:
            from PySide6.QtWidgets import QInputDialog
            new_name, ok = QInputDialog.getText(win, "Rename layout", "Name:", text=old)
            new_name = new_name.strip()
            if not ok or not new_name or new_name in layouts:
                return
            layouts[new_name] = layouts.pop(old)
        try:
            layouts_file.write_text(json.dumps(layouts), "utf-8")
        except OSError as e:
            log(f"sticker layout: {e}")
    elif picked is not None and picked is keep:
        n = 1
        while f"Layout {n}" in layouts:
            n += 1
        layouts[f"Layout {n}"] = layer.items
        try:
            layouts_file.write_text(json.dumps(layouts), "utf-8")
        except OSError as e:
            log(f"sticker layout: {e}")
    elif picked in loads:
        layer.selected = None
        layer.items = [dict(i) for i in layouts[loads[picked]]]
        layer.save()
        layer.sync()
        layer.update()
    elif picked is new:
        from gui_image_picker import pick_image, safe_copy    # not the Windows dialog: it could crash the app
        path = pick_image(win, "Make a sticker")
        if path:
            try:
                layer.edit(layer.add(make_sticker(safe_copy(path))), new=True)
            except Exception as e:
                QMessageBox.warning(win, "Sticker", f"Could not use that picture:\n{e}")
    elif picked in lib:
        layer.add(lib[picked])
    elif picked in edits:
        layer.edit(edits[picked])
