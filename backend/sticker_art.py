"""Turns a cut-out picture into a sticker: white border, ripped edge, creases, shadow."""
import random
import numpy as np
from PIL import Image, ImageChops, ImageFilter

DEFAULTS = {"outline": 10, "tear": 0, "crinkle": 0, "color": "#ffffff", "seed": 1}

def _noise(rng, h, w, cell, amp):
    """Smooth random field in [-amp, amp] with features about `cell` pixels wide."""
    small = rng.uniform(-1, 1, (h // cell + 2, w // cell + 2)).astype(np.float32)
    big = Image.fromarray(small).resize((w, h), Image.BICUBIC)
    return np.asarray(big, np.float32) * amp

def _grow(mask, px):
    if px <= 0:
        return mask
    # A blur and threshold gives round corners and stays fast at wide borders.
    soft = mask.filter(ImageFilter.GaussianBlur(px / 2))
    return ImageChops.lighter(mask, soft.point(lambda v: 255 if v > 6 else 0))

def render(cut, outline=10, tear=0, crinkle=0, color="#ffffff", seed=1):
    cut = cut.convert("RGBA")
    pad = int(outline + tear * 1.5 + 12)
    base = Image.new("RGBA", (cut.width + pad * 2, cut.height + pad * 2), (0, 0, 0, 0))
    base.paste(cut, (pad, pad))
    w, h = base.size
    rng = np.random.default_rng(int(seed))
    mask = _grow(base.getchannel("A").point(lambda v: 255 if v > 20 else 0), outline)
    if tear:
        m = np.asarray(mask)
        yy, xx = np.mgrid[0:h, 0:w]
        dx = _noise(rng, h, w, 34, tear * 0.8) + _noise(rng, h, w, 11, tear * 0.3) + _noise(rng, h, w, 4, tear * 0.12)
        dy = _noise(rng, h, w, 34, tear * 0.8) + _noise(rng, h, w, 11, tear * 0.3) + _noise(rng, h, w, 4, tear * 0.12)
        m = m[np.clip((yy + dy).astype(int), 0, h - 1), np.clip((xx + dx).astype(int), 0, w - 1)]
        mask = Image.fromarray(m.astype(np.uint8)).filter(ImageFilter.MedianFilter(5))     # no loose crumbs
    mask = mask.filter(ImageFilter.GaussianBlur(0.7))
    face = Image.new("RGBA", (w, h), color)
    face.alpha_composite(base)
    rgb = np.asarray(face.convert("RGB"), np.float32)
    if crinkle:
        k = min(100, int(crinkle)) / 100.0
        shade = _noise(rng, h, w, 40, 20 * k) + _noise(rng, h, w, 14, 8 * k)
        yy, xx = np.mgrid[0:h, 0:w].astype(np.float32)
        r = random.Random(int(seed))
        for _ in range(3 + int(7 * k)):          # creases: a light side and a dark side
            px, py, a = r.uniform(0, w), r.uniform(0, h), r.uniform(0, 3.14159)
            d = (xx - px) * np.cos(a) + (yy - py) * np.sin(a)
            along = -(xx - px) * np.sin(a) + (yy - py) * np.cos(a)
            fade = np.exp(-(along / (max(w, h) * r.uniform(.2, .5))) ** 2)
            shade += np.sign(d) * np.exp(-np.abs(d) / r.uniform(4, 11)) * fade * r.uniform(25, 60) * k
        rgb = np.clip(rgb + shade[..., None], 0, 255)
    if tear and outline:                          # pale paper fibres along the rip
        inner = mask.filter(ImageFilter.MinFilter(5))
        rim = np.asarray(ImageChops.subtract(mask, inner), np.float32) / 255.0
        fibre = np.clip(rgb + _noise(rng, h, w, 2, 45)[..., None] - 8, 0, 255)
        rgb = rgb * (1 - rim[..., None]) + fibre * rim[..., None]
    out = Image.fromarray(rgb.astype(np.uint8), "RGB").convert("RGBA")
    out.putalpha(mask)
    shadow = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    alpha = ImageChops.offset(mask, 2, 4).filter(ImageFilter.GaussianBlur(4)).point(lambda v: v * 90 // 255)
    shadow.putalpha(alpha)
    shadow.alpha_composite(out)
    return shadow
