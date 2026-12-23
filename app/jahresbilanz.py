"""Jahresbilanz als Grafik: was der Monitor in einem Jahr dokumentiert hat.

    docker compose run --rm app python -m app.jahresbilanz 2026            # PNGs nach exports/
    /admin/jahresbilanz?jahr=2026                                           # Vorschau mit allen Zahlen

Nur Zaehlungen aus der eigenen Datenbank (dieselben Abgrenzungen wie im Wochenbericht: ohne herausgefilterte
Beitraege, Presseschau-Entwuerfe zaehlen nicht). Keine Inhalte, keine Namen von Personen, kein KI-Text.
Formate: "hoch" 1080x1350 (Mastodon, Bluesky, Instagram) und "quer" 1600x900 (Links, Praesentationen).
Gestaltung wie die Vorschaubilder in app/og.py (Inter, dunkler Grund, Regenbogenleiste).
"""
import argparse
import io
import logging
from collections import Counter
from datetime import date, datetime
from pathlib import Path
from typing import Optional
from zoneinfo import ZoneInfo

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import HTMLResponse, Response
from sqlalchemy import case, func, select, text

from app.og import ACCENT, BG, FG, MUTED, RAINBOW, _font, fmt

logger = logging.getLogger(__name__)
router = APIRouter()
_templates = None
TZ = ZoneInfo("Europe/Berlin")
MONATE_KURZ = ("Jan", "Feb", "Mär", "Apr", "Mai", "Jun", "Jul", "Aug", "Sep", "Okt", "Nov", "Dez")
MONATE = ("Januar", "Februar", "März", "April", "Mai", "Juni", "Juli", "August", "September", "Oktober",
          "November", "Dezember")
FORMATE = {"hoch": (1080, 1350), "quer": (1600, 900)}
QUELLEN_FARBEN = {"Telegram": (111, 162, 255), "X": (232, 232, 232), "Websites": (126, 211, 160),
                  "TikTok/YouTube": (255, 140, 105), "Parlamente": (196, 160, 255), "Presse": (255, 214, 102)}
LINIE = (60, 62, 70)
BALKEN = (52, 62, 92)


def init(templates):
    global _templates
    _templates = templates
    return router


def _session():
    from app.db import SessionLocal
    return SessionLocal()


def _safe(db, fn, default=0):
    try:
        return fn()
    except Exception as exc:   # noqa: BLE001 -- Tabelle fehlt o. ae.: Kachel entfaellt statt Absturz
        logger.warning("Jahresbilanz: %s", str(exc).splitlines()[0][:160])
        db.rollback()
        return default


# ── Zahlen ───────────────────────────────────────────────────────────────────

def collect(db, jahr: int, stand: Optional[date] = None) -> dict:
    from app.models import (CoordinationCluster, CouncilPaper, DailySummary, Demonstration, MetaAd, Post,
                            PostReaction)
    from app.stats_public import source_group

    a = datetime(jahr, 1, 1, tzinfo=TZ)
    b = datetime(jahr + 1, 1, 1, tzinfo=TZ)
    heute = stand or datetime.now(TZ).date()
    vis = (Post.is_filtered_out.is_(False), Post.published_at >= a, Post.published_at < b)

    total = db.scalar(select(func.count(Post.id)).where(*vis)) or 0
    umfeld = db.scalar(select(func.count(Post.id)).where(*vis, Post.category == "umfeld")) or 0
    kanaele = db.scalar(select(func.count(func.distinct(Post.channel_or_account))).where(*vis)) or 0
    laender = db.scalar(select(func.count(func.distinct(Post.bundesland))).where(*vis, Post.bundesland.is_not(None))) or 0

    monate = [0] * 12
    if db.get_bind().dialect.name == "postgresql":
        monat = func.extract("month", func.timezone("Europe/Berlin", Post.published_at))
        for mo, n in db.execute(select(monat, func.count(Post.id)).where(*vis).group_by(monat)):
            monate[int(mo) - 1] = n
    else:                                   # SQLite (Tests): in Python zaehlen
        for (ts,) in db.execute(select(Post.published_at).where(*vis)):
            if ts.tzinfo is None:
                ts = ts.replace(tzinfo=ZoneInfo("UTC"))
            monate[ts.astimezone(TZ).month - 1] += 1

    is_x = case((Post.url.contains("/status/"), 1), else_=0)
    quellen = Counter()
    for src, x, n in db.execute(select(Post.source, is_x, func.count(Post.id)).where(*vis).group_by(Post.source, is_x)):
        quellen[source_group(src, bool(x))] += n

    erster = db.scalar(select(func.min(Post.collected_at)))
    presseschauen = _safe(db, lambda: db.scalar(select(func.count(DailySummary.id)).where(
        DailySummary.bundesland.is_(None), DailySummary.summary_date >= date(jahr, 1, 1),
        DailySummary.summary_date < date(jahr + 1, 1, 1))) or 0)
    presse_laender = _safe(db, lambda: db.scalar(select(func.count(DailySummary.id)).where(
        DailySummary.bundesland.is_not(None), DailySummary.summary_date >= date(jahr, 1, 1),
        DailySummary.summary_date < date(jahr + 1, 1, 1))) or 0)
    cl = (CoordinationCluster.first_seen_at >= a, CoordinationCluster.first_seen_at < b)
    cluster = _safe(db, lambda: db.scalar(select(func.count(CoordinationCluster.id)).where(*cl)) or 0)
    cluster_alarm = _safe(db, lambda: db.scalar(select(func.count(CoordinationCluster.id)).where(
        *cl, CoordinationCluster.is_alert.is_(True))) or 0)
    viral = _safe(db, lambda: db.scalar(select(func.count(PostReaction.id)).join(Post, Post.id == PostReaction.post_id)
                                        .where(*vis, PostReaction.is_viral_alert.is_(True))) or 0)
    parlament = db.scalar(select(func.count(Post.id)).where(
        *vis, Post.source.like("bundestag%") | Post.source.like("landtag%"))) or 0
    kommunal = _safe(db, lambda: db.scalar(select(func.count(CouncilPaper.id)).where(
        CouncilPaper.first_seen >= a, CouncilPaper.first_seen < b)) or 0)
    anzeigen = _safe(db, lambda: db.scalar(select(func.count(MetaAd.id)).where(MetaAd.start_at >= a, MetaAd.start_at < b)) or 0)
    faktenchecks = _safe(db, lambda: db.execute(text(
        "SELECT count(*) FROM faktenchecks WHERE published_at >= :a AND published_at < :b"), {"a": a, "b": b}).scalar() or 0)
    demos = _safe(db, lambda: db.scalar(select(func.count(Demonstration.id)).where(
        Demonstration.status == "approved", Demonstration.starts_at >= a, Demonstration.starts_at < b)) or 0)

    return {"jahr": jahr, "stand": min(heute, date(jahr, 12, 31)), "total": total, "umfeld": umfeld,
            "kanaele": kanaele, "laender": laender, "monate": monate, "quellen": quellen.most_common(),
            "seit": erster.astimezone(TZ).date() if erster and erster.tzinfo else (erster.date() if erster else None),
            "presseschauen": presseschauen, "presse_laender": presse_laender, "cluster": cluster,
            "cluster_alarm": cluster_alarm, "viral": viral, "parlament": parlament, "kommunal": kommunal,
            "anzeigen": anzeigen, "faktenchecks": faktenchecks, "demos": demos}


KACHELN = [   # Schluessel, lange Beschriftung, kurze (Querformat)
    ("kanaele", "beobachtete Kanäle und Konten", "beobachtete Kanäle und Konten"),
    ("cluster", "Texte wortgleich über mehrere Kanäle verbreitet", "Texte wortgleich über mehrere Kanäle"),
    ("presseschauen", "tägliche Presseschauen mit Quellen", "tägliche Presseschauen mit Quellen"),
    ("parlament", "Dokumente aus Bundestag und Landtagen", "Parlamentsdokumente (Bund, Länder)"),
    ("kommunal", "Vorlagen aus Stadt- und Gemeinderäten", "Vorlagen aus Kommunalparlamenten"),
    ("anzeigen", "Werbeanzeigen von AfD-Seiten (Meta)", "Werbeanzeigen von AfD-Seiten (Meta)"),
    ("faktenchecks", "Faktenchecks unabhängiger Redaktionen", "Faktenchecks unabhängiger Redaktionen"),
    ("viral", "Beiträge mit auffällig hoher Reichweite", "Beiträge mit auffällig hoher Reichweite"),
    ("demos", "Termine für Proteste gegen Rechts", "Termine für Proteste gegen Rechts"),
]


def kacheln(f: dict, n: int = 6, kurz: bool = False) -> list:
    """(Zahl, Beschriftung) in fester Reihenfolge; Nullen fallen weg, damit keine leeren Kacheln entstehen."""
    return [(fmt(f[k]), kz if kurz else lang) for k, lang, kz in KACHELN if f.get(k)][:n]


def untertitel(f: dict) -> str:
    return ("öffentliche Beiträge von AfD-Kanälen und Umfeld-Medien dokumentiert" if f["umfeld"]
            else "öffentliche Beiträge von AfD-Kanälen dokumentiert")


def fussnote(f: dict) -> str:
    s = f"Stand {f['stand']:%d.%m.%Y}"
    if f["seit"] and f["seit"].year == f["jahr"] and f["seit"] > date(f["jahr"], 1, 15):
        s += f" · erfasst seit {f['seit'].day}. {MONATE[f['seit'].month - 1]}"
    return s + " · nur öffentliche Quellen · Methodik: afd-monitor.de/methodik"


# ── Zeichnen ─────────────────────────────────────────────────────────────────

def _logo(d, x, y, s=1.0):
    d.ellipse([x, y + 4 * s, x + 30 * s, y + 34 * s], outline=FG, width=max(3, int(5 * s)))
    d.line([x + 26 * s, y + 30 * s, x + 42 * s, y + 46 * s], fill=FG, width=max(4, int(6 * s)))
    d.text((x + 58 * s, y - 2 * s), "AfD-Monitor", font=_font(True, int(36 * s)), fill=FG)


def _umbruch(d, text_, font, breite):
    zeilen, cur = [], ""
    for w in text_.split():
        t = f"{cur} {w}".strip()
        if d.textlength(t, font=font) <= breite or not cur:
            cur = t
        else:
            zeilen.append(cur)
            cur = w
    if cur:
        zeilen.append(cur)
    return zeilen


def _monate(d, f, x, y, w, h, aktuell_bis: int):
    """Balken je Monat; der laufende Monat ist schraffiert heller (noch nicht abgeschlossen)."""
    werte = f["monate"]
    top = max(werte) or 1
    gap = w * 0.018
    bw = (w - gap * 11) / 12
    lf = _font(False, max(16, int(h * 0.085)))
    vf = _font(True, max(15, int(h * 0.075)))
    beschr = int(h * 0.14)
    for i, v in enumerate(werte):
        bx = x + i * (bw + gap)
        bh = (h - beschr - int(h * 0.12)) * v / top
        farbe = ACCENT if v == top else BALKEN
        if v:
            d.rounded_rectangle([bx, y + h - beschr - bh, bx + bw, y + h - beschr], radius=int(bw * 0.12), fill=farbe)
            if v == top:
                t = fmt(v)
                d.text((bx + bw / 2 - d.textlength(t, font=vf) / 2, y + h - beschr - bh - vf.size * 1.35), t,
                       font=vf, fill=ACCENT)
        lbl = MONATE_KURZ[i]
        d.text((bx + bw / 2 - d.textlength(lbl, font=lf) / 2, y + h - beschr + int(h * 0.035)), lbl, font=lf,
               fill=MUTED if i < aktuell_bis else (90, 92, 100))
    d.line([x, y + h - beschr, x + w, y + h - beschr], fill=LINIE, width=2)


def _quellen(d, f, x, y, w, size):
    q = [(n, c) for n, c in f["quellen"] if c]
    gesamt = sum(c for _, c in q) or 1
    hb = int(size * 0.9)
    cx = x
    for i, (name, c) in enumerate(q):
        bw = w * c / gesamt if i < len(q) - 1 else x + w - cx
        d.rectangle([cx, y, cx + bw, y + hb], fill=QUELLEN_FARBEN.get(name, MUTED))
        cx += bw
    lf = _font(False, size)
    lx, ly = x, y + hb + int(size * 0.7)
    for name, c in q:
        pct = c * 100 / gesamt
        label = f"{name} {pct:.0f} %" if pct >= 1 else f"{name} <1 %"
        lw = size * 0.9 + 10 + d.textlength(label, font=lf) + size * 1.4
        if lx + lw > x + w:
            lx, ly = x, ly + int(size * 1.6)
        d.rectangle([lx, ly + size * 0.2, lx + size * 0.8, ly + size], fill=QUELLEN_FARBEN.get(name, MUTED))
        d.text((lx + size * 0.8 + 10, ly), label, font=lf, fill=MUTED)
        lx += lw
    return ly + int(size * 1.4)


def render(f: dict, format_: str = "hoch") -> bytes:
    from PIL import Image, ImageDraw
    W, H = FORMATE[format_]
    img = Image.new("RGB", (W, H), BG)
    d = ImageDraw.Draw(img)
    seg = W / len(RAINBOW)
    for i, c in enumerate(RAINBOW):
        d.rectangle([int(i * seg), 0, int((i + 1) * seg), 12], fill=c)
    aktuell_bis = 12 if f["stand"] >= date(f["jahr"], 12, 31) else f["stand"].month - 1
    rows = kacheln(f)

    if format_ == "hoch":
        m = 72
        _logo(d, m, 58)
        d.text((m, 136), f"JAHRESBILANZ {f['jahr']}", font=_font(True, 28), fill=ACCENT)
        d.text((m, 172), fmt(f["total"]), font=_font(True, 128), fill=FG)
        y = 172 + 150
        sf = _font(False, 32)
        for z in _umbruch(d, untertitel(f), sf, W - 2 * m):
            d.text((m, y), z, font=sf, fill=MUTED)
            y += 42
        y += 22
        d.text((m, y), "Beiträge je Monat", font=_font(True, 22), fill=MUTED)
        _monate(d, f, m, y + 34, W - 2 * m, 220, aktuell_bis)
        y += 34 + 220 + 22
        y = _quellen(d, f, m, y, W - 2 * m, 22) + 18
        cols, gx, gy = 2, 24, 12
        cw = (W - 2 * m - gx) / cols
        zf, tf = _font(True, 50), _font(False, 23)
        ch = 134
        for i, (zahl, label) in enumerate(rows):
            cx, cy = m + (i % cols) * (cw + gx), y + (i // cols) * (ch + gy)
            d.rounded_rectangle([cx, cy, cx + cw, cy + ch], radius=14, fill=(28, 29, 36))
            d.text((cx + 22, cy + 12), zahl, font=zf, fill=FG)
            for j, z in enumerate(_umbruch(d, label, tf, cw - 44)[:2]):
                d.text((cx + 22, cy + 74 + j * 27), z, font=tf, fill=MUTED)
        d.line([m, H - 74, W - m, H - 74], fill=LINIE, width=2)
        d.text((m, H - 56), fussnote(f), font=_font(False, 20), fill=MUTED)
    else:
        m = 72
        _logo(d, m, 58)
        d.text((m, 140), f"JAHRESBILANZ {f['jahr']}", font=_font(True, 28), fill=ACCENT)
        d.text((m, 178), fmt(f["total"]), font=_font(True, 132), fill=FG)
        sf = _font(False, 32)
        y = 178 + 152
        for z in _umbruch(d, untertitel(f), sf, 700):
            d.text((m, y), z, font=sf, fill=MUTED)
            y += 42
        rx = 840
        d.text((rx, 150), "Beiträge je Monat", font=_font(True, 22), fill=MUTED)
        _monate(d, f, rx, 186, W - m - rx, 270, aktuell_bis)
        _quellen(d, f, m, max(y + 30, 470), 700, 22)
        rows = kacheln(f, kurz=True)
        cols, gx = 3, 24
        cw = (W - 2 * m - gx * (cols - 1)) / cols
        zf, tf = _font(True, 48), _font(False, 22)
        ch, y0 = 122, 590 if len(rows) > 3 else 640
        for i, (zahl, label) in enumerate(rows[:6]):
            cx, cy = m + (i % cols) * (cw + gx), y0 + (i // cols) * (ch + 0)
            if i // cols:
                cy += 12
            d.rounded_rectangle([cx, cy, cx + cw, cy + ch - 12], radius=14, fill=(28, 29, 36))
            d.text((cx + 22, cy + 14), zahl, font=zf, fill=FG)
            zeile = label
            while d.textlength(zeile, font=tf) > cw - 44 and " " in zeile:
                zeile = zeile.rsplit(" ", 1)[0]
            d.text((cx + 22, cy + 72), zeile, font=tf, fill=MUTED)
        d.text((m, H - 26 - 22), fussnote(f), font=_font(False, 20), fill=MUTED)

    buf = io.BytesIO()
    img.save(buf, "PNG")
    return buf.getvalue()


def alt_text(f: dict) -> str:
    """Bildbeschreibung fuer Mastodon/Bluesky (Barrierefreiheit)."""
    top = max(range(12), key=lambda i: f["monate"][i])
    teile = [f"Jahresbilanz {f['jahr']} des AfD-Monitors: {fmt(f['total'])} {untertitel(f)}.",
             f"Die meisten Beiträge im {MONATE[top]} ({fmt(f['monate'][top])})."]
    if f["quellen"]:
        g = sum(c for _, c in f["quellen"]) or 1
        teile.append("Nach Quelle: " + ", ".join(f"{n} {c * 100 / g:.0f} %" for n, c in f["quellen"][:4]) + ".")
    teile += [f"{z} {t}." for z, t in kacheln(f)]
    teile.append(fussnote(f) + ".")
    return " ".join(teile)


# ── Admin-Vorschau und Download ──────────────────────────────────────────────

def _jahr(jahr: Optional[int]) -> int:
    j = jahr or datetime.now(TZ).year
    if not 2020 <= j <= datetime.now(TZ).year:
        raise HTTPException(404)
    return j


@router.get("/admin/jahresbilanz", response_class=HTMLResponse)
def admin_seite(request: Request, jahr: Optional[int] = None):
    j = _jahr(jahr)
    db = _session()
    try:
        f = collect(db, j)
    finally:
        db.close()
    return _templates.TemplateResponse(request, "admin_jahresbilanz.html", {
        "f": f, "kacheln": kacheln(f, 9), "alt": alt_text(f), "untertitel": untertitel(f), "fussnote": fussnote(f),
        "monate": list(zip(MONATE, f["monate"])), "jahre": list(range(2025, datetime.now(TZ).year + 1))})


@router.get("/admin/jahresbilanz/{jahr}-{format_}.png")
def admin_png(jahr: int, format_: str):
    if format_ not in FORMATE:
        raise HTTPException(404)
    db = _session()
    try:
        f = collect(db, _jahr(jahr))
    finally:
        db.close()
    return Response(render(f, format_), media_type="image/png", headers={
        "Cache-Control": "no-store",
        "Content-Disposition": f'inline; filename="afd-monitor-jahresbilanz-{jahr}-{format_}.png"'})


def main(argv=None) -> int:
    p = argparse.ArgumentParser(description="Jahresbilanz-Grafik erzeugen")
    p.add_argument("jahr", type=int, nargs="?", default=datetime.now(TZ).year)
    p.add_argument("--out", default="exports")
    a = p.parse_args(argv)
    db = _session()
    try:
        f = collect(db, a.jahr)
    finally:
        db.close()
    out = Path(a.out)
    out.mkdir(parents=True, exist_ok=True)
    for name in FORMATE:
        ziel = out / f"afd-monitor-jahresbilanz-{a.jahr}-{name}.png"
        ziel.write_bytes(render(f, name))
        print(ziel)
    (out / f"afd-monitor-jahresbilanz-{a.jahr}-alt.txt").write_text(alt_text(f) + "\n", encoding="utf-8")
    print(alt_text(f))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
