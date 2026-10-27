"""Presse-Monitoring: Google News, Tagesschau, Correctiv, Spiegel, Zeit.

Sammelt Medienberichte über die AfD aus deutschen Nachrichtenquellen.
Ermöglicht den Vergleich: was berichten Medien vs. was kommuniziert die AfD selbst.

Gespeichert als Post mit source="presse".
"""
import logging
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from typing import Optional
from urllib.parse import quote

import feedparser
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import Post

logger = logging.getLogger(__name__)

# Google News RSS-Suche
GOOGLE_NEWS_BASE = "https://news.google.com/rss/search?hl=de&gl=DE&ceid=DE:de&q="

PRESSE_FEEDS = [
    # Google News (verschiedene Suchbegriffe)
    {
        "name": "Google News: AfD",
        "url": GOOGLE_NEWS_BASE + quote("AfD"),
        "bundesland": None,
    },
    {
        "name": "Google News: AfD Koordination",
        "url": GOOGLE_NEWS_BASE + quote("AfD Koordination Kampagne"),
        "bundesland": None,
    },
    {
        "name": "Google News: Höcke",
        "url": GOOGLE_NEWS_BASE + quote("Björn Höcke"),
        "bundesland": None,
    },
    {
        "name": "Google News: Weidel",
        "url": GOOGLE_NEWS_BASE + quote("Alice Weidel"),
        "bundesland": None,
    },
    # Direktfeeds
    {
        "name": "Tagesschau: AfD",
        "url": "https://www.tagesschau.de/xml/rss2_ressort_afd",
        "bundesland": None,
    },
    {
        "name": "Correctiv",
        "url": "https://correctiv.org/feed/",
        "bundesland": None,
        "filter_keywords": ["afd", "rechts", "höcke", "weidel", "chrupalla"],
    },
    {
        "name": "Belltower News",
        "url": "https://www.belltower.news/feed/",
        "bundesland": None,
    },
    {
        "name": "Netzpolitik",
        "url": "https://netzpolitik.org/feed/",
        "bundesland": None,
        "filter_keywords": ["afd", "rechts", "desinformation"],
    },
    {
        "name": "Zeit Online: AfD",
        "url": "https://newsfeed.zeit.de/suche/AfD",
        "bundesland": None,
    },
]

AFD_KEYWORDS = [
    "afd", "alternative für deutschland", "björn höcke", "alice weidel",
    "tino chrupalla", "rechtsextrem", "rechtspopulis", "junge alternative",
    "identitäre", "remigration",
]


def _parse_date(entry: dict) -> Optional[datetime]:
    for field in ("published", "updated"):
        val = entry.get(field, "")
        if val:
            try:
                return parsedate_to_datetime(val)
            except Exception:
                pass
    pp = entry.get("published_parsed") or entry.get("updated_parsed")
    if pp:
        try:
            return datetime(*pp[:6], tzinfo=timezone.utc)
        except Exception:
            pass
    return None


def _is_relevant(entry: dict, feed_meta: dict) -> bool:
    text = " ".join([
        entry.get("title", ""),
        entry.get("summary", ""),
    ]).lower()

    # Feed-spezifische Keywords
    feed_kws = feed_meta.get("filter_keywords", AFD_KEYWORDS)
    return any(kw in text for kw in feed_kws)


def _save_entry(db: Session, entry: dict, feed_meta: dict) -> int:
    try:
        title   = entry.get("title", "").strip()
        summary = entry.get("summary", "").strip()
        link    = entry.get("link", "")

        if not title:
            return 0

        published_at = _parse_date(entry) or datetime.now(timezone.utc)

        # Quellenname aus Google News extrahieren
        source_name = feed_meta["name"]
        if "Google News" in source_name and " - " in title:
            parts       = title.rsplit(" - ", 1)
            title       = parts[0].strip()
            source_name = parts[1].strip() if len(parts) > 1 else source_name

        text = f"[Presse] {title}"
        if summary and len(summary) > 20:
            # HTML-Tags entfernen
            import re
            clean = re.sub(r"<[^>]+>", "", summary).strip()
            if clean:
                text += f"\n\n{clean[:1000]}"
        text += f"\n\nQuelle: {source_name}"

        content_hash = Post.make_content_hash("presse", source_name, title)
        if db.scalars(select(Post).where(Post.content_hash == content_hash)).first():
            return 0

        db.add(Post(
            source              = "presse",
            source_id           = (entry.get("id") or link)[:256],
            channel_or_account  = source_name,
            bundesland          = feed_meta.get("bundesland"),
            text                = text[:5000],
            url                 = link,
            published_at        = published_at,
            content_hash        = content_hash,
            matched_keywords    = "presse,afd,medien",
            is_filtered_out     = False,
        ))
        db.commit()
        return 1
    except Exception:
        logger.exception("Fehler beim Speichern von Presse-Eintrag")
        db.rollback()
        return 0


def collect_presse(db: Session, lookback_hours: int = 26) -> int:
    """Sammelt AfD-relevante Medienberichte."""
    cutoff = datetime.now(timezone.utc) - timedelta(hours=lookback_hours)
    total  = 0

    for feed_meta in PRESSE_FEEDS:
        try:
            feed    = feedparser.parse(
                feed_meta["url"],
                request_headers={
                    "User-Agent": "Mozilla/5.0 (compatible; afd-monitor/1.0)",
                    "Accept-Language": "de-DE,de;q=0.9",
                },
            )
            entries = feed.get("entries", [])
            saved   = 0

            for entry in entries:
                pub = _parse_date(entry)
                if pub and pub < cutoff:
                    continue
                if not _is_relevant(entry, feed_meta):
                    continue
                saved += _save_entry(db, entry, feed_meta)

            total += saved
            logger.info("Presse %s: %d neue Artikel", feed_meta["name"], saved)

        except Exception:
            logger.exception("Fehler beim Sammeln von %s", feed_meta["name"])

    logger.info("Presse-Collector gesamt: %d neue Artikel", total)
    return total
