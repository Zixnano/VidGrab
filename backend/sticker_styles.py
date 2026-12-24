"""Extra sticker borders, drawn on top of sticker_art.render."""
from PIL import Image
from sticker_art import render

STYLES = ("classic", "double", "holographic", "polaroid")


def styled(cut, look):
    look = dict(look)
    style = look.pop("style", "classic")
    cut = cut.convert("RGBA")
    if style == "polaroid":
        side = max(8, cut.width // 14)
        frame = Image.new("RGBA", (cut.width + side * 2, cut.height + side * 5), "#f7f4ec")
        frame.alpha_composite(cut, (side, side))
        return frame
    out = render(cut, **look)
    if style == "double":
        out = render(out, outline=5, color="#1a1a1a")
        return render(out, outline=5, color=look.get("color", "#ffffff"))
    if style == "holographic":
        stops = ("#ff9ad5", "#ffe59a", "#9affd0", "#9ac8ff", "#d29aff")
        strip = Image.new("RGB", (len(stops), 1))
        for x, colour in enumerate(stops):
            strip.paste(colour, (x, 0, x + 1, 1))
        foil = strip.resize(out.size, Image.BILINEAR).convert("RGBA")
        foil.putalpha(out.getchannel("A"))
        foil.alpha_composite(cut, ((out.width - cut.width) // 2, (out.height - cut.height) // 2))
        return foil
    return out
