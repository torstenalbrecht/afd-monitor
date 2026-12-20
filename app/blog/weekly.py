"""Wochenbericht: aus den Daten einer Woche (Mo–So), ohne KI. Erzeugt per Knopf unter /admin/redaktion.

Alle Zahlen kommen direkt aus der Datenbank; es gibt keinen Modelltext, der etwas erfinden koennte.
Ergebnis: ein Entwurf der Art "wochenbericht" (nicht oeffentlich, nur fuer den Newsletter) (Slug <Montag>-afd-monitor-wochenbericht) und unter
/admin/blog/<slug>/newsletter eine versandfertige Fassung fuer den Newsletter.

    python -m app.blog.weekly [--week 2026-W45] [--dry-run] [--force]
"""
import argparse
import json
import logging
from collections import Counter
from datetime import date, datetime, timedelta, timezone
from typing import Optional

from sqlalchemy import case, func, select, text
from sqlalchemy.orm import Session

from app.config import get_settings
from app.models import AppState

logger = logging.getLogger(__name__)

WEEKDAYS = ("Mo", "Di", "Mi", "Do", "Fr", "Sa", "So")


def last_week(today: Optional[date] = None) -> date:
    """Montag der zuletzt abgeschlossenen Woche."""
    today = today or datetime.now(timezone.utc).date()
    return today - timedelta(days=today.weekday() + 7)


def _range(monday: date):
    start = datetime(monday.year, monday.month, monday.day, tzinfo=timezone.utc)
    return start, start + timedelta(days=7)


def _safe(db, fn, default=None):
    try:
        return fn()
    except Exception as exc:
        logger.warning("Wochenbericht: Abfrage fehlgeschlagen: %s", str(exc).splitlines()[0][:160])
        db.rollback()
        return default


def collect(db: Session, monday: date) -> dict:
    from app.models import CoordinationCluster, CouncilPaper, Post, PostReaction
    from app.stats_public import BUNDESLAND_NAME, source_group

    start, end = _range(monday)
    pstart, pend = start - timedelta(days=7), start
    vis = Post.is_filtered_out.is_(False)
    in_week = (vis, Post.published_at >= start, Post.published_at < end)
    is_x = case((Post.url.contains("/status/"), 1), else_=0)

    total = db.scalar(select(func.count(Post.id)).where(*in_week)) or 0
    prev = db.scalar(select(func.count(Post.id)).where(vis, Post.published_at >= pstart, Post.published_at < pend)) or 0
    groups = Counter()
    for src, x, n in db.execute(select(Post.source, is_x, func.count(Post.id)).where(*in_week)
                                .group_by(Post.source, is_x)):
        groups[source_group(src, bool(x))] += n

    def kw_counts(a, b):
        c = Counter()
        for (mk,) in db.execute(select(Post.matched_keywords).where(vis, Post.published_at >= a, Post.published_at < b,
                                                                     Post.matched_keywords.is_not(None)).limit(60000)):
            c.update(k.strip().lower() for k in (mk or "").split(",") if k.strip())
        return c
    kw, kw_prev = kw_counts(start, end), kw_counts(pstart, pend)
    keywords = [(k, n, kw_prev.get(k, 0)) for k, n in kw.most_common(6)]

    channels = db.execute(select(Post.channel_or_account, func.count(Post.id)).where(*in_week)
                          .group_by(Post.channel_or_account).order_by(func.count(Post.id).desc()).limit(5)).all()
    regions = db.execute(select(Post.bundesland, func.count(Post.id)).where(*in_week, Post.bundesland.is_not(None))
                         .group_by(Post.bundesland).order_by(func.count(Post.id).desc()).limit(5)).all()

    clusters = _safe(db, lambda: list(db.scalars(
        select(CoordinationCluster).where(CoordinationCluster.first_seen_at >= start, CoordinationCluster.first_seen_at < end)
        .order_by(CoordinationCluster.source_count.desc(), CoordinationCluster.post_count.desc()).limit(3))), []) or []
    cluster_total = _safe(db, lambda: db.scalar(select(func.count(CoordinationCluster.id)).where(
        CoordinationCluster.first_seen_at >= start, CoordinationCluster.first_seen_at < end)), 0) or 0
    alerts = _safe(db, lambda: db.scalar(select(func.count(CoordinationCluster.id)).where(
        CoordinationCluster.first_seen_at >= start, CoordinationCluster.first_seen_at < end,
        CoordinationCluster.is_alert.is_(True))), 0) or 0

    viral = _safe(db, lambda: db.scalar(select(func.count(PostReaction.id)).join(Post, Post.id == PostReaction.post_id)
                                        .where(*in_week, PostReaction.is_viral_alert.is_(True))), 0) or 0
    council = _safe(db, lambda: db.scalar(select(func.count(CouncilPaper.id)).where(
        CouncilPaper.first_seen >= start, CouncilPaper.first_seen < end)), 0) or 0
    parl = db.scalar(select(func.count(Post.id)).where(*in_week, Post.source.like("bundestag%") | Post.source.like("landtag%"))) or 0
    fc = _safe(db, lambda: db.execute(text(
        "SELECT titel, url, quelle FROM faktenchecks WHERE published_at >= :a AND published_at < :b "
        "ORDER BY published_at DESC LIMIT 3"), {"a": start, "b": end}).all(), []) or []
    fc_total = _safe(db, lambda: db.execute(text(
        "SELECT count(*) FROM faktenchecks WHERE published_at >= :a AND published_at < :b"), {"a": start, "b": end}).scalar(), 0) or 0

    return {"monday": monday, "sunday": monday + timedelta(days=6), "iso": monday.isocalendar(),
            "total": total, "prev": prev, "groups": groups.most_common(), "keywords": keywords,
            "channels": channels, "regions": [(BUNDESLAND_NAME.get(c, c), n) for c, n in regions if c],
            "clusters": clusters, "cluster_total": cluster_total, "alerts": alerts, "viral": viral,
            "council": council, "parl": parl, "faktenchecks": fc, "fc_total": fc_total}


def _fmt(n) -> str:
    return f"{int(n):,}".replace(",", ".")


def _delta(now: int, before: int) -> str:
    if not before:
        return ""
    pct = round((now - before) / before * 100)
    return f" ({'+' if pct >= 0 else '–'}{abs(pct)} % zur Vorwoche)"


def render(f: dict) -> dict:
    from app.landing import LAND_BY_SLUG, theme_slug
    site = get_settings().site_url.rstrip("/")
    y, w, _ = f["iso"]
    span = f"{f['monday']:%d.%m.} bis {f['sunday']:%d.%m.%Y}"
    top_kw = f["keywords"][0][0] if f["keywords"] else None
    title = f"Wochenbericht KW {w}/{y}: {_fmt(f['total'])} Beiträge" + (f", Thema „{top_kw}“ vorn" if top_kw else "")
    excerpt = (f"Was AfD-Kanäle vom {span} öffentlich verbreitet haben: {_fmt(f['total'])} Beiträge"
               f"{_delta(f['total'], f['prev'])}, {f['cluster_total']} Fälle wortgleicher Verbreitung.")
    L = [f"*Woche vom {span} · automatisch aus den Daten des Monitors erstellt, ohne KI.*", "",
         "## Überblick", "",
         f"Der Monitor hat **{_fmt(f['total'])} Beiträge** erfasst{_delta(f['total'], f['prev'])}."]
    if f["groups"]:
        L.append("Nach Quelle: " + " · ".join(f"{g} {_fmt(n)}" for g, n in f["groups"]) + ".")
    L += ["", f"Mehr Zahlen: [Statistik]({site}/statistik)", ""]

    if f["keywords"]:
        L += ["## Themen der Woche", ""]
        for k, n, p in f["keywords"]:
            L.append(f"- [{k}]({site}/thema/{theme_slug(k)}): {_fmt(n)} Beiträge{_delta(n, p)}")
        L.append("")

    L += ["## Wortgleiche Verbreitung", ""]
    if f["cluster_total"]:
        L.append(f"{f['cluster_total']} Texte liefen wortgleich über mindestens zwei Kanäle, "
                 f"{f['alerts']} davon über drei oder mehr.")
        L.append("")
        for c in f["clusters"]:
            sample = " ".join((c.sample_text or "").split())[:180]
            L.append(f"- **{c.source_count} Kanäle, {c.post_count} Beiträge:** „{sample}{'…' if len(c.sample_text or '') > 180 else ''}“")
        L.append(f"\nDetails: [Koordination]({site}/coordination)")
    else:
        L.append("Keine wortgleichen Texte über mehrere Kanäle erkannt.")
    L.append("")

    if f["channels"] or f["regions"]:
        L += ["## Wer und wo", ""]
        if f["channels"]:
            L.append("Aktivste Kanäle: " + " · ".join(f"{ch} ({_fmt(n)})" for ch, n in f["channels"]) + ".")
            L.append("")
        if f["regions"]:
            parts = []
            for name, n in f["regions"]:
                slug = next((s for s, (_c, nm) in LAND_BY_SLUG.items() if nm == name), None)
                parts.append(f"[{name}]({site}/bundesland/{slug}) ({_fmt(n)})" if slug else f"{name} ({_fmt(n)})")
            L.append("Bundesländer mit den meisten Beiträgen: " + " · ".join(parts) + ".")
        L.append("")

    L += ["## Parlamente, Kommunen, Reichweite", "",
          f"- Parlamentsdokumente (Bundestag, Landtage): {_fmt(f['parl'])}",
          f"- Neue Vorlagen in Stadt- und Gemeinderäten: {_fmt(f['council'])} – [Kommunen]({site}/kommunen)",
          f"- Beiträge mit auffälliger Reichweite (viral): {_fmt(f['viral'])}", ""]

    if f["fc_total"]:
        L += ["## Faktenchecks", "", f"{f['fc_total']} neue Faktenchecks unabhängiger Redaktionen, zum Beispiel:", ""]
        for t, url, q in f["faktenchecks"]:
            L.append(f"- {q}: [{t}]({url})" if url and url.startswith(("http://", "https://")) else f"- {q}: {t}")
        L.append(f"\nAlle: [Faktenchecks]({site}/faktenchecks)")
        L.append("")

    L += ["---", "", "Zahlen und Begriffe erklärt die [Methodik](" + site + "/methodik). "
          "Automatische Erkennungen sind Hinweise, keine Urteile.", "",
          f"**Demokratie braucht Transparenz** – [afd-monitor.de]({site})"]
    return {"title": title, "excerpt": excerpt, "body_md": "\n".join(L)}


def run(db: Session, monday: Optional[date] = None, dry_run: bool = False, force: bool = False,
        publisher: Optional[str] = None) -> dict:
    """Immer als Entwurf; freigegeben und per Newsletter verschickt wird von Hand unter /admin/redaktion."""
    s = get_settings()
    target = publisher or s.blog_publisher
    monday = monday or last_week()
    key = f"weekly:{monday.isoformat()}"
    if not target and not dry_run:
        return {"status": "aus", "hinweis": "BLOG_PUBLISHER ist leer"}
    if not force and db.get(AppState, key):
        return {"status": "uebersprungen", "hinweis": f"Wochenbericht fuer {monday} existiert schon"}
    facts = collect(db, monday)
    if facts["total"] == 0:
        return {"status": "uebersprungen", "hinweis": "keine Beitraege in der Woche"}
    post = render(facts)
    post.update(day=monday, kind="wochenbericht", extra_tags=["wochenbericht"])
    status = "draft"
    result = {"status": status, "titel": post["title"], "text": post["body_md"]}
    if dry_run:
        return result
    from app.blog.publishers import publish_all
    results, errors = publish_all(target, post, status)
    result["ziel"], result["fehler"] = ", ".join(results), errors
    now = datetime.now(timezone.utc)
    row = db.get(AppState, key)
    val = json.dumps({"ziel": result["ziel"], "status": status, "fehler": errors}, ensure_ascii=False)
    if row:
        row.value, row.updated_at = val, now
    else:
        db.add(AppState(key=key, value=val, updated_at=now))
    db.commit()
    return result


# ── Newsletter-Fassung ───────────────────────────────────────────────────────

def newsletter_html(title: str, body_md: str, url: str) -> str:
    """E-Mail-taugliches HTML (Inline-Styles, keine Skripte, keine Tracking-Pixel). Interne Links mit ?ref=newsletter."""
    import re
    from app.textclean import safe_markdown
    site = get_settings().site_url.rstrip("/")
    html = str(safe_markdown(body_md))

    def tag(m):
        href = m.group(1)
        if href.startswith(site) and "ref=" not in href:
            href += ("&" if "?" in href else "?") + "ref=newsletter"
        return f'<a href="{href}" style="color:#1d4ed8;"'
    html = re.sub(r'<a href="([^"]+)"', tag, html)
    for t, st in (("h2", "font-size:18px;margin:24px 0 8px;"), ("p", "margin:0 0 12px;"), ("ul", "margin:0 0 12px;padding-left:20px;"),
                  ("li", "margin:0 0 6px;")):
        html = re.sub(rf"<{t}>", f'<{t} style="{st}">', html)
    from markupsafe import escape
    return (f'<!DOCTYPE html><html lang="de"><head><meta charset="utf-8"><title>{escape(title)}</title></head>'
            f'<body style="margin:0;background:#f5f5f5;">'
            f'<div style="max-width:620px;margin:0 auto;background:#fff;padding:24px;font-family:-apple-system,Segoe UI,'
            f'Helvetica,Arial,sans-serif;font-size:15px;line-height:1.55;color:#1a1a1a;">'
            f'<div style="height:6px;background:linear-gradient(90deg,#e40303,#ff8c00,#ffed00,#008026,#24408e,#732982);'
            f'margin:-24px -24px 20px;"></div>'
            f'<h1 style="font-size:22px;margin:0 0 16px;">{escape(title)}</h1>{html}'
            f'<p style="font-size:12px;color:#666;margin-top:24px;">Mehr auf <a href="{escape(url)}?ref=newsletter" '
            f'style="color:#666;">{escape(url)}</a></p></div></body></html>')


def newsletter_text(title: str, body_md: str, url: str) -> str:
    import re
    t = re.sub(r"\[([^\]]+)\]\(([^)]+)\)", r"\1 (\2)", body_md)
    t = re.sub(r"\*\*?([^*]+)\*\*?", r"\1", t).replace("## ", "").replace("---", "")
    return f"{title}\n{'=' * min(len(title), 70)}\n\n{t.strip()}\n\nMehr auf {url}?ref=newsletter\n"


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Wochenbericht der Vorwoche erzeugen")
    ap.add_argument("--week", help="ISO-Woche, z. B. 2026-W45 (Standard: letzte abgeschlossene Woche)")
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--force", action="store_true")
    a = ap.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    monday = date.fromisocalendar(int(a.week[:4]), int(a.week.split("W")[1]), 1) if a.week else None
    from app.db import SessionLocal
    with SessionLocal() as db:
        res = run(db, monday, dry_run=a.dry_run, force=a.force)
    print(f"Status: {res['status']}" + (f" -- {res['hinweis']}" if res.get("hinweis") else ""))
    for e in res.get("fehler", []) or []:
        print(f"  FEHLER: {e}")
    if a.dry_run and res.get("text"):
        print(f"\n# {res['titel']}\n\n{res['text']}")
    if res.get("ziel"):
        print(f"Ziel: {res['ziel']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
