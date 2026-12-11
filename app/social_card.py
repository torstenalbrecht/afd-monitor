"""Statistik-Bild fuer den taeglichen Social-Post (1200x675 PNG, 16:9 wie von Bluesky und Mastodon gezeigt).

Inhalt wie /statistik: Kennzahlen und Beitraege pro Tag nach Quelle (letzte 30 volle Tage).
Gezeichnet mit Pillow und Inter (app/static/fonts), ohne Browser. Dazu ein Alternativtext mit denselben Zahlen.
"""
import io
from datetime import date, datetime, timedelta, timezone
from typing import Optional

from app.og import RAINBOW, _font, fmt

W, H = 1200, 675
BG, FG, MUTED, GRID, BORDER = (255, 255, 255), (20, 20, 24), (90, 92, 100), (226, 228, 232), (220, 222, 226)
# Reihenfolge = Stapel von unten nach oben und Legende (wie auf /statistik)
ORDER = ("Parlamente", "Presse", "Telegram", "Websites", "TikTok/YouTube", "X")
COLORS = {"Parlamente": (128, 120, 220), "Presse": (191, 160, 53), "Telegram": (74, 155, 209),
          "Websites": (46, 107, 80), "TikTok/YouTube": (200, 96, 130), "X": (107, 115, 133)}
MONATE = ("Januar", "Februar", "März", "April", "Mai", "Juni", "Juli", "August", "September", "Oktober",
          "November", "Dezember")


def datum(d: date) -> str:
    return f"{d.day}. {MONATE[d.month - 1]} {d.year}"


def card_data(stats: dict, today: Optional[date] = None, days: int = 30) -> dict:
    """Aus public_stats(): die letzten `days` vollen Tage (heute ist noch unvollstaendig) und Kennzahlen."""
    today = today or datetime.now(timezone.utc).date()
    labels = [date.fromisoformat(x) for x in stats["timeline"]["labels"]]
    series = stats["timeline"]["series"]
    idx = [i for i, d in enumerate(labels) if d < today][-days:]
    groups = [g for g in ORDER if g in series and any(series[g][i] for i in idx)]
    bars = [{"day": labels[i], **{g: series[g][i] for g in groups}} for i in idx]
    totals = {g: sum(b[g] for b in bars) for g in groups}
    yesterday = bars[-1] if bars else {"day": today - timedelta(days=1)}
    fc = (stats.get("faktenchecks") or {}).get("total")
    return {
        "bars": bars, "groups": groups, "totals": totals,
        "yesterday_day": yesterday["day"], "yesterday": sum(yesterday.get(g, 0) for g in groups),
        "sum": sum(totals.values()), "channels": stats["overview"].get("channels") or 0,
        "faktenchecks": fc, "stand": today,
    }


def alt_text(c: dict) -> str:
    parts = " · ".join(f"{g} {fmt(n)}" for g, n in sorted(c["totals"].items(), key=lambda kv: -kv[1]) if n)
    peak = max(c["bars"], key=lambda b: sum(b.get(g, 0) for g in c["groups"]), default=None)
    peak_txt = (f" Höchster Wert am {peak['day'].strftime('%d.%m.')} mit "
                f"{fmt(sum(peak.get(g, 0) for g in c['groups']))} Beiträgen." if peak else "")
    return (f"Statistik des AfD-Monitors, Stand {datum(c['stand'])}. Am {datum(c['yesterday_day'])} erfasst: "
            f"{fmt(c['yesterday'])} Beiträge. In den letzten 30 Tagen: {fmt(c['sum'])} Beiträge ({parts}), "
            f"aus {fmt(c['channels'])} beobachteten Kanälen. Balkendiagramm der Beiträge pro Tag nach Quelle.{peak_txt}")


def _nice_max(v: int) -> int:
    for step in (50, 100, 200, 250, 500, 1000, 2000, 5000, 10000):
        if v <= step * 5:
            return max(step, -(-v // step) * step)
    return v


def render(c: dict) -> bytes:
    from PIL import Image, ImageDraw
    img = Image.new("RGB", (W, H), BG)
    d = ImageDraw.Draw(img)
    seg = W / len(RAINBOW)
    for i, col in enumerate(RAINBOW):
        d.rectangle([int(i * seg), 0, int((i + 1) * seg), 8], fill=col)

    x0 = 56
    # Kopf: Lupe + Name, rechts Stand
    d.ellipse([x0, 36, x0 + 24, 60], outline=FG, width=4)
    d.line([x0 + 21, 57, x0 + 34, 70], fill=FG, width=5)
    d.text((x0 + 46, 32), "AfD-Monitor · Statistik", font=_font(True, 30), fill=FG)
    stand = f"Stand {c['stand'].strftime('%d.%m.%Y')}"
    sf = _font(False, 22)
    d.text((W - x0 - d.textlength(stand, font=sf), 40), stand, font=sf, fill=MUTED)

    # Kennzahlen
    tiles = [(f"Am {c['yesterday_day'].strftime('%d.%m.')}", fmt(c["yesterday"]), "Beiträge erfasst"),
             ("Letzte 30 Tage", fmt(c["sum"]), "Beiträge"),
             ("Beobachtet", fmt(c["channels"]), "Kanäle")]
    if c.get("faktenchecks"):
        tiles.append(("Faktenchecks", fmt(c["faktenchecks"]), "eingeordnet"))
    gap, ty, th = 16, 92, 112
    tw = (W - 2 * x0 - gap * (len(tiles) - 1)) / len(tiles)
    for i, (lab, num, sub) in enumerate(tiles):
        tx = x0 + i * (tw + gap)
        d.rounded_rectangle([tx, ty, tx + tw, ty + th], radius=12, outline=BORDER, width=2)
        d.text((tx + 18, ty + 14), lab.upper(), font=_font(True, 16), fill=MUTED)
        d.text((tx + 18, ty + 36), num, font=_font(True, 44), fill=FG)
        d.text((tx + 18, ty + 84), sub, font=_font(False, 17), fill=MUTED)

    # Diagramm
    title_y = ty + th + 22
    d.text((x0, title_y), "Beiträge pro Tag nach Quelle, letzte 30 Tage", font=_font(True, 22), fill=FG)
    left, right, top, bottom = x0 + 52, W - x0, title_y + 44, H - 74
    bars = c["bars"]
    vmax = _nice_max(max((sum(b.get(g, 0) for g in c["groups"]) for b in bars), default=0) or 1)
    lf = _font(False, 16)
    for k in range(5):
        v = vmax * k // 4
        yy = bottom - (bottom - top) * k / 4
        d.line([left, yy, right, yy], fill=GRID, width=1)
        lab = fmt(v)
        d.text((left - 10 - d.textlength(lab, font=lf), yy - 10), lab, font=lf, fill=MUTED)
    if bars:
        slot = (right - left) / len(bars)
        bw = max(4, slot * 0.72)
        for i, b in enumerate(bars):
            bx = left + i * slot + (slot - bw) / 2
            yy = bottom
            for g in c["groups"]:
                h = (bottom - top) * b.get(g, 0) / vmax
                if h >= 0.5:
                    d.rectangle([bx, yy - h, bx + bw, yy], fill=COLORS.get(g, MUTED))
                yy -= h
            if i % 5 == 0 or i == len(bars) - 1:
                lab = b["day"].strftime("%d.%m.")
                d.text((bx + bw / 2 - d.textlength(lab, font=lf) / 2, bottom + 6), lab, font=lf, fill=MUTED)

    # Legende + Fuss
    ly, lx = H - 34, x0
    gf = _font(False, 18)
    for g in c["groups"]:
        d.rectangle([lx, ly + 3, lx + 22, ly + 17], fill=COLORS.get(g, MUTED))
        d.text((lx + 30, ly - 2), g, font=gf, fill=FG)
        lx += 30 + d.textlength(g, font=gf) + 24
    site = "afd-monitor.de/statistik"
    d.text((W - x0 - d.textlength(site, font=gf), ly - 2), site, font=gf, fill=MUTED)

    buf = io.BytesIO()
    img.save(buf, "PNG")
    return buf.getvalue()
