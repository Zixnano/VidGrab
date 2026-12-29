"""Makes a sticker follow the shell under it: it shades over ridges and dents
and bends a little at their edges. A 2D effect, worked out per sticker."""
import numpy as np
from PIL import Image, ImageFilter
from PySide6.QtCore import QPoint, QPointF, QRect
from PySide6.QtGui import QImage, QPainter, QRegion, QTransform
from PySide6.QtWidgets import QWidget

from logging_setup import log


def surface_of(layer):
    """Gray picture of the shell without the stickers."""
    shell = layer.parentWidget()
    img = QImage(shell.size(), QImage.Format_ARGB32_Premultiplied)
    img.fill(0)
    p = QPainter(img)
    shell.render(p, QPoint(), QRegion(), QWidget.RenderFlags(QWidget.DrawWindowBackground))
    for child in shell.children():
        if isinstance(child, QWidget) and child is not layer and child.isVisible():
            child.render(p, child.pos())
    p.end()
    img = img.convertToFormat(QImage.Format_RGBA8888)
    return Image.frombuffer("RGBA", (img.width(), img.height()), bytes(img.constBits()),
                            "raw", "RGBA", 0, 1).convert("L")


def bend(sticker, under):
    """sticker: HxWx4 array. under: the shell's gray values behind it, HxW."""
    gray = Image.fromarray(under.astype(np.uint8))
    near = np.asarray(gray.filter(ImageFilter.GaussianBlur(1.5)), np.float32)
    far = np.asarray(gray.filter(ImageFilter.GaussianBlur(6)), np.float32)
    h, w = under.shape
    gy, gx = np.gradient(near)
    ys, xs = np.mgrid[0:h, 0:w]
    xs = np.clip(np.rint(xs + np.clip(gx / 5.0, -3, 3)), 0, w - 1).astype(int)
    ys = np.clip(np.rint(ys + np.clip(gy / 5.0, -3, 3)), 0, h - 1).astype(int)
    out = sticker[ys, xs].astype(np.float32)
    # Raised parts of the shell catch light, grooves fall into shadow.
    shade = np.clip(1.0 + (near - far) / 150.0, 0.8, 1.12)
    light = np.clip((-gx - gy) * 1.2, -32, 38)
    out[..., :3] = np.clip(out[..., :3] * shade[..., None] + light[..., None], 0, 255)
    return out.astype(np.uint8)


def draw(layer, painter, it, img, transform):
    """Draw one sticker bent over the shell. Falls back to a flat one."""
    try:
        if getattr(layer, "_surface", None) is None:
            layer._surface, layer._bent = surface_of(layer), {}
        box = transform.mapRect(QRect(0, 0, img.width(), img.height())).adjusted(-2, -2, 2, 2)
        key = (img.cacheKey(), box.x(), box.y(), box.width(), box.height(), it.get("rot", 0))
        done = layer._bent.get(key)
        if done is None:
            flat = QImage(box.size(), QImage.Format_ARGB32_Premultiplied)
            flat.fill(0)
            p = QPainter(flat)
            p.setRenderHints(QPainter.Antialiasing | QPainter.SmoothPixmapTransform)
            p.setTransform(transform * QTransform.fromTranslate(-box.x(), -box.y()))
            p.drawImage(0, 0, img)
            p.end()
            flat = flat.convertToFormat(QImage.Format_RGBA8888)
            arr = np.frombuffer(bytes(flat.constBits()), np.uint8).reshape(box.height(), box.width(), 4)
            under = np.asarray(layer._surface.crop((box.x(), box.y(), box.x() + box.width(),
                                                    box.y() + box.height())), np.float32)
            out = bend(arr, under)
            done = QImage(out.tobytes(), box.width(), box.height(), box.width() * 4,
                          QImage.Format_RGBA8888).copy()
            if len(layer._bent) > 40:
                layer._bent.clear()
            layer._bent[key] = done
        painter.resetTransform()
        painter.drawImage(QPointF(box.x(), box.y()), done)
    except Exception as e:
        log(f"sticker bend: {e}")
        painter.setTransform(transform)
        painter.drawImage(0, 0, img)
