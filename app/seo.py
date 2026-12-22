"""Sitemap: URL-Sammlung (DB) und XML-Erzeugung (rein funktional, testbar).

Google wertet nur <loc> und ein *korrektes* <lastmod> aus (priority/changefreq werden ignoriert).
Deshalb steht lastmod nur dort, wo wir eine echte Aenderungszeit kennen.
"""
import logging
import os
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from typing import Optional
from xml.sax.saxutils import escape

from sqlalchemy import func, select, text
from sqlalchemy.orm import Session

logger = logging.getLogger(__name__)

SITE = os.environ.get("SITE_URL", "https://afd-monitor.de").rstrip("/")
MAX_URLS = 50_000  # Grenze des Sitemap-Protokolls

# Oeffentliche Bereichsseiten. Dritter Wert: Name der lastmod-Quelle (siehe collect_entries).
STATIC_PAGES = [
    ("/", "summary"), ("/trends", "summary"), ("/widerstand", "demos"),
    ("/faktenchecks", "checks"), ("/narrative", None), ("/persons", "persons"), ("/bundestag", None), ("/landtage", None),
    ("/anfragen", None), ("/cross-partei", None), ("/coordination", None),
    ("/youtube", None), ("/programme", None), ("/archiv", None),
    ("/changelog", "changelog"), ("/kontakt", None),
    ("/abstimmungen", None), ("/werbung", None), ("/reaktionen", None), ("/kommunen", None), ("/in-eigener-sache", None), ("/methodik", None), ("/statistik", "summary"), ("/presse", None), ("/unterstuetzen", None), ("/material", None),
    ("/podcast", "podcast"),
]


@dataclass(frozen=True)
class Entry:
    path: str
    lastmod: Optional[date] = None


def _as_date(v) -> Optional[date]:
    if v is None:
        return None
    if isinstance(v, str):                 # SQLite liefert Zeitstempel aus text()-Abfragen als Text
        try:
            v = datetime.fromisoformat(v[:19])
        except ValueError:
            return None
    return v.date() if isinstance(v, datetime) else v


def build_sitemap(entries: list, site: str = SITE) -> str:
    """Erzeugt das Sitemap-XML (dedupliziert, auf MAX_URLS begrenzt)."""
    seen, rows = set(), []
    for e in entries:
        if e.path in seen:
            continue
        seen.add(e.path)
        lm = f"<lastmod>{e.lastmod.isoformat()}</lastmod>" if e.lastmod else ""
        rows.append(f"  <url><loc>{escape(site + e.path)}</loc>{lm}</url>")
        if len(rows) >= MAX_URLS:
            break
    return ('<?xml version="1.0" encoding="UTF-8"?>\n'
            '<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">\n'
            + "\n".join(rows) + "\n</urlset>\n")


def _safe(db: Session, fn):
    """Eine fehlende Tabelle/Abfrage darf die Sitemap nicht kippen."""
    try:
        return fn()
    except Exception:
        logger.exception("Sitemap: Abfrage fehlgeschlagen")
        db.rollback()
        return None


def collect_entries(db: Session) -> list:
    from app.models import ChangelogEntry, DailySummary, Demonstration, Person

    summaries = _safe(db, lambda: list(db.execute(
        select(DailySummary.summary_date, DailySummary.generated_at)
        .where(DailySummary.bundesland.is_(None))
        .order_by(DailySummary.summary_date.desc()).limit(400)))) or []
    persons = _safe(db, lambda: list(db.execute(
        select(Person.slug, Person.updated_at).where(Person.active.is_(True))
        .order_by(Person.slug)))) or []

    podcast = _safe(db, lambda: list(db.execute(
        text("SELECT slug, coalesce(updated_at, published_at) FROM podcast_episodes "
             "WHERE status = 'published' AND audio_file IS NOT NULL ORDER BY week DESC LIMIT 500")))) or []
    lastmods = {
        "podcast": _as_date(max((p[1] for p in podcast if p[1]), default=None)),
        "summary": _as_date(max((s.generated_at for s in summaries if s.generated_at), default=None)),
        "persons": _as_date(max((p.updated_at for p in persons if p.updated_at), default=None)),
        "demos": _as_date(_safe(db, lambda: db.scalar(
            select(func.max(Demonstration.created_at)).where(Demonstration.status == "approved")))),
        "changelog": _as_date(_safe(db, lambda: db.scalar(select(func.max(ChangelogEntry.release_date))))),
        "checks": _as_date(_safe(db, lambda: db.execute(
            text("SELECT max(published_at) FROM faktenchecks")).scalar())),
    }

    # Stadtseiten nur fuer Orte mit kommenden, freigegebenen Terminen (keine duennen Seiten)
    from app.widerstand_pages import slugify_city
    now = datetime.now(timezone.utc)
    city_rows = _safe(db, lambda: list(db.execute(
        select(Demonstration.city, func.max(Demonstration.created_at))
        .where(Demonstration.status == "approved")
        .where(Demonstration.starts_at >= now - timedelta(hours=3))
        .group_by(Demonstration.city)))) or []

    entries = [Entry(path, lastmods.get(src) if src else None) for path, src in STATIC_PAGES]
    entries += [Entry(f"/widerstand/{slugify_city(c)}", _as_date(lm))
                for c, lm in sorted(city_rows) if slugify_city(c)]
    entries += [Entry(f"/summaries/{s.summary_date.isoformat()}", _as_date(s.generated_at)) for s in summaries]
    entries += [Entry(f"/persons/{p.slug}", _as_date(p.updated_at)) for p in persons]
    entries += [Entry(f"/podcast/{p[0]}", _as_date(p[1])) for p in podcast]
    from app.landing import LAND_BY_SLUG, themes
    entries += [Entry("/bundesland"), Entry("/thema")]
    entries += [Entry(f"/bundesland/{slug}", lastmods.get("summary")) for slug in sorted(LAND_BY_SLUG)]
    entries += [Entry(f"/thema/{slug}", lastmods.get("summary"))
                for slug in list((_safe(db, lambda: themes(db)) or {}).keys())[:60]]
    return entries
