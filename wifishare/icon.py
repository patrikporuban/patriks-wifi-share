"""Ikona WiFi Share: konektor z dvoch dielov. Spojený = zdieľa, rozpojený = nezdieľa.

Spustením `python icon.py` sa znova vytvorí ui/icon.ico.
"""
from __future__ import annotations

from pathlib import Path

from PIL import Image, ImageDraw

ICO_PATH = Path(__file__).resolve().parent / "ui" / "icon.ico"
ROYAL = ("#547af2", "#9870ff")
GREY = "#96989e"


def draw(status: str = "on", size: int = 64, colors: tuple[str, str] = ROYAL) -> Image.Image:
    """on = spojený farebný, off = rozpojený sivý, ostatné stavy = rozpojený farebný."""
    left, right = (GREY, GREY) if status == "off" else colors
    joined = status == "on"
    ss = 8                                      # kreslíme väčšie a zmenšíme, hrany sú hladké
    img = Image.new("RGBA", (size * ss, size * ss), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    pull = 0 if joined else 9                   # o koľko sa diely rozostúpia
    width = 56 + pull
    k = size * ss / (width + 4)
    oy = (size * ss - 40 * k) / 2

    def box(x0, y0, x1, y1):
        return [(x0 + 2) * k, oy + y0 * k, (x1 + 2) * k, oy + y1 * k]

    r = 12 * k
    d.rounded_rectangle(box(0, 0, 26, 40), r, fill=left, corners=(True, False, False, True))
    d.rectangle(box(25, 11, 34, 29), fill=left)
    d.rounded_rectangle(box(30 + pull, 0, 56 + pull, 40), r, fill=right,
                        corners=(False, True, True, False))
    d.rectangle(box(29 + pull, 7, 38 + pull, 33), fill=(0, 0, 0, 0))
    if joined:                                  # výrez pravého dielu zmazal koniec jazýčka
        d.rectangle(box(25, 11, 34, 29), fill=left)
    return img.resize((size, size), Image.LANCZOS)


def write_ico(path: Path = ICO_PATH) -> None:
    sizes = (16, 20, 24, 32, 40, 48, 64, 128, 256)
    images = [draw("on", s) for s in sizes]
    images[-1].save(path, format="ICO", sizes=[(s, s) for s in sizes], append_images=images[:-1])


if __name__ == "__main__":
    write_ico()
