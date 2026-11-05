"""Vorschaubilder (Open Graph, 1200x630 PNG) fuer geteilte Links.

Soziale Netzwerke zeigen Links mit Bild deutlich prominenter. SVG wird dort meist nicht angezeigt, deshalb PNG.
Erzeugt mit Pillow und der mitgelieferten Schrift Inter (SIL OFL, app/static/fonts). Ergebnisse werden im
Prozess zwischengespeichert; der Inhalt (Titel, Zahl) ist Teil des Schluessels, Aenderungen erzeugen ein neues Bild.
"""
import hashlib
import io
import threading
from collections import OrderedDict
from functools import lru_cache
from pathlib import Path
from typing import Optional

W, H = 1200, 630
FONT_DIR = Path(__file__).resolve().parent / "static" / "fonts"
BG, FG, MUTED, ACCENT = (20, 21, 26), (240, 240, 240), (160, 163, 172), (111, 162, 255)
RAINBOW = [(228, 3, 3), (255, 140, 0), (255, 237, 0), (0, 128, 38), (36, 64, 142), (115, 41, 130)]
CACHE_MAX = 300
_cache: "OrderedDict[str, bytes]" = OrderedDict()
_lock = threading.Lock()


@lru_cache(maxsize=16)
def _font(bold: bool, size: int):
    from PIL import ImageFont
    name = "Inter-Bold.otf" if bold else "Inter-Regular.otf"
    try:
        return ImageFont.truetype(str(FONT_DIR / name), size)
    except OSError:
        return ImageFont.load_default(size=size)


def _wrap(draw, text: str, font, max_width: int, max_lines: int) -> list:
    words, lines, cur = (text or "").split(), [], ""
    for w in words:
        trial = f"{cur} {w}".strip()
        if draw.textlength(trial, font=font) <= max_width:
            cur = trial
            continue
        if cur:
            lines.append(cur)
        cur = w
        if len(lines) == max_lines:
            break
    if cur and len(lines) < max_lines:
        lines.append(cur)
    if len(lines) == max_lines and " ".join(lines) != " ".join(words):
        last = lines[-1]
        while last and draw.textlength(last + " …", font=font) > max_width:
            last = last.rsplit(" ", 1)[0] if " " in last else last[:-1]
        lines[-1] = last + " …"
    return lines


def render(title: str, kicker: str = "", number: Optional[str] = None, number_label: str = "",
           footer: str = "afd-monitor.de · Demokratie braucht Transparenz") -> bytes:
    key = hashlib.sha256("\x1f".join([title, kicker, number or "", number_label, footer]).encode()).hexdigest()
    with _lock:
        if key in _cache:
            _cache.move_to_end(key)
            return _cache[key]
    png = _draw(title, kicker, number, number_label, footer)
    with _lock:
        _cache[key] = png
        while len(_cache) > CACHE_MAX:
            _cache.popitem(last=False)
    return png


def _draw(title, kicker, number, number_label, footer) -> bytes:
    from PIL import Image, ImageDraw
    img = Image.new("RGB", (W, H), BG)
    d = ImageDraw.Draw(img)
    seg = W / len(RAINBOW)
    for i, c in enumerate(RAINBOW):                       # Regenbogenleiste wie auf der Seite
        d.rectangle([int(i * seg), 0, int((i + 1) * seg), 10], fill=c)

    x, y = 72, 70
    # Logo-Zeile: Lupe + Name
    d.ellipse([x, y + 4, x + 30, y + 34], outline=FG, width=5)
    d.line([x + 26, y + 30, x + 42, y + 46], fill=FG, width=6)
    d.text((x + 58, y), "AfD-Monitor", font=_font(True, 36), fill=FG)
    y += 92

    if kicker:
        d.text((x, y), kicker.upper(), font=_font(True, 26), fill=ACCENT)
        y += 48

    text_w = W - 2 * x - (300 if number else 0)
    size = 64 if len(title) < 70 else 54
    tf = _font(True, size)
    for line in _wrap(d, title, tf, text_w, 4 if not number else 4):
        d.text((x, y), line, font=tf, fill=FG)
        y += int(size * 1.2)

    if number:
        nf = _font(True, 110)
        nx = W - x - d.textlength(number, font=nf)
        d.text((nx, 210), number, font=nf, fill=ACCENT)
        if number_label:
            lf = _font(False, 28)
            for i, line in enumerate(_wrap(d, number_label, lf, 280, 2)):
                d.text((W - x - d.textlength(line, font=lf), 345 + i * 36), line, font=lf, fill=MUTED)

    d.line([x, H - 96, W - x, H - 96], fill=(60, 62, 70), width=2)
    d.text((x, H - 72), footer, font=_font(False, 28), fill=MUTED)

    buf = io.BytesIO()
    img.save(buf, "PNG", optimize=True)
    return buf.getvalue()


def fmt(n: int) -> str:
    return f"{n:,}".replace(",", ".")
