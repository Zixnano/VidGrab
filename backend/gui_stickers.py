"""Stickers on the handheld shell: turn any picture into a die-cut sticker and
place it on the plastic. Drag to move, wheel to resize, Shift+wheel to rotate,
right-click for more. Nothing here may stop the app from running."""
import json, time
from pathlib import Path
from PySide6.QtCore import Qt, QEvent, QObject, QRect, QRectF
from PySide6.QtGui import QImage, QPainter, QRegion, QTransform, QIcon, QPixmap
from PySide6.QtWidgets import QWidget, QMenu, QFileDialog, QMessageBox
import settings
from logging_setup import log

def _dir():
    d = Path(settings.DB_PATH).parent / "stickers"
    d.mkdir(parents=True, exist_ok=True)
    return d

def make_sticker(src):
    """Picture -> transparent PNG with a white die-cut border. Returns file name."""
    from PIL import Image, ImageDraw, ImageFilter, ImageOps, ImageChops
    im = ImageOps.exif_transpose(Image.open(src)).convert("RGBA")
    im.thumbnail((360, 360), Image.LANCZOS)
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
        # Keep the whole picture if the cut would eat nearly all of it.
        if sum(cut.histogram()[255:]) > w * h * 0.05:
            alpha = cut
            im.putalpha(alpha)
    box = alpha.getbbox()
    if box:
        im = im.crop(box)
    im = ImageOps.expand(im, 14, (0, 0, 0, 0))
    edge = im.getchannel("A").filter(ImageFilter.MaxFilter(15)).filter(ImageFilter.GaussianBlur(0.8))
    out = Image.new("RGBA", im.size, (255, 255, 255, 0))
    out.putalpha(edge)
    out.alpha_composite(im)
    name = f"st_{int(time.time() * 1000)}.png"
    out.save(_dir() / name)
    return name

class StickerLayer(QWidget):
    def __init__(self, shell):
        super().__init__(shell)
        self.items, self.cache, self.drag = [], {}, None
        try:
            self.items = json.loads((_dir() / "layout.json").read_text("utf-8"))
        except (OSError, ValueError):
            pass
        self.items = [i for i in (self.items if isinstance(self.items, list) else []) if isinstance(i, dict)
                      and isinstance(i.get("file"), str) and all(isinstance(i.get(k), (int, float)) for k in ("x", "y", "size"))]
        shell.installEventFilter(self)
        self.sync()

    def save(self):
        try:
            (_dir() / "layout.json").write_text(json.dumps(self.items), "utf-8")
        except OSError as e:
            log(f"stickers: could not save layout ({e})")

    def _pix(self, name):
        if name not in self.cache:
            self.cache[name] = QImage(str(_dir() / name))
        return self.cache[name]

    def _geom(self, it):
        img = self._pix(it["file"])
        if img.isNull():
            return None
        s = it["size"] / max(img.width(), img.height())
        t = QTransform()
        t.translate(it["x"] * self.width(), it["y"] * self.height())
        t.rotate(it.get("rot", 0))
        t.scale(s, s)
        t.translate(-img.width() / 2, -img.height() / 2)
        return img, t

    def sync(self):
        """Cover the shell, but only take paint and clicks where a sticker is,
        never over the screen."""
        self.setGeometry(self.parentWidget().rect())
        region = QRegion()
        for it in self.items:
            g = self._geom(it)
            if g:
                region += QRegion(g[1].mapRect(QRectF(g[0].rect())).toAlignedRect())
        inner = self.parentWidget().inner
        region -= QRegion(QRect(inner.mapTo(self.parentWidget(), inner.rect().topLeft()), inner.size()))
        if region.isEmpty():
            self.hide()
        else:
            self.setMask(region)
            self.show()
            self.raise_()
        self.update()

    def eventFilter(self, obj, e):
        if e.type() in (QEvent.Resize, QEvent.Show, QEvent.LayoutRequest):
            self.sync()
        return False

    def paintEvent(self, _e):
        p = QPainter(self)
        p.setRenderHints(QPainter.Antialiasing | QPainter.SmoothPixmapTransform)
        for it in self.items:
            g = self._geom(it)
            if g:
                p.setTransform(g[1])
                p.drawImage(0, 0, g[0])

    def add(self, name):
        self.items.append({"file": name, "x": 0.89, "y": 0.81, "size": 60, "rot": 0})
        self.save(); self.sync()

    def _at(self, pos):
        for it in reversed(self.items):
            g = self._geom(it)
            if g and g[1].mapRect(QRectF(g[0].rect())).contains(pos):
                return it

    def mousePressEvent(self, e):
        it = self._at(e.position())
        if not it:
            return
        self.items.remove(it); self.items.append(it)
        if e.button() == Qt.RightButton:
            m = QMenu(self)
            acts = {m.addAction(t): k for k, t in
                    (("big", "Bigger"), ("small", "Smaller"), ("rot", "Rotate"), ("del", "Remove"))}
            k = acts.get(m.exec(e.globalPosition().toPoint()))
            if k == "del":
                self.items.remove(it)
            elif k == "rot":
                it["rot"] = (it.get("rot", 0) + 15) % 360
            elif k:
                it["size"] = max(30, min(300, it["size"] + (15 if k == "big" else -15)))
            self.save()
        else:
            self.drag = it
        self.sync()

    def mouseMoveEvent(self, e):
        if self.drag:
            self.drag["x"] = min(0.99, max(0.01, e.position().x() / self.width()))
            self.drag["y"] = min(0.99, max(0.01, e.position().y() / self.height()))
            self.sync()

    def mouseReleaseEvent(self, _e):
        if self.drag:
            self.drag = None
            self.save()

    def wheelEvent(self, e):
        it = self._at(e.position())
        step = 1 if (e.angleDelta().y() or e.angleDelta().x()) > 0 else -1
        if it:
            if e.modifiers() & Qt.ShiftModifier:
                it["rot"] = (it.get("rot", 0) + 5 * step) % 360
            else:
                it["size"] = max(30, min(300, it["size"] + 6 * step))
            self.save(); self.sync()

def attach(shell):
    if shell is not None and getattr(shell, "_stickers", None) is None:
        shell._stickers = StickerLayer(shell)

def sticker_menu(win, button):
    if win.shell is None:
        win.toggle_shell()
    if win.shell is None:
        return
    attach(win.shell)
    layer = win.shell._stickers
    m = QMenu(win)
    new = m.addAction("New sticker from picture…")
    lib = {}
    for f in sorted(_dir().glob("st_*.png"), reverse=True)[:12]:
        lib[m.addAction(QIcon(QPixmap(str(f))), "Place again")] = f.name
    picked = m.exec(button.mapToGlobal(button.rect().topLeft()))
    if picked is new:
        path, _ = QFileDialog.getOpenFileName(win, "Make a sticker", "", "Pictures (*.png *.jpg *.jpeg *.webp *.gif *.bmp)")
        if path:
            try:
                layer.add(make_sticker(path))
            except Exception as e:
                QMessageBox.warning(win, "Sticker", f"Could not use that picture:\n{e}")
    elif picked in lib:
        layer.add(lib[picked])
