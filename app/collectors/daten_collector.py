"""Datenquellen: Parteispenden, Lobbyregister, Wahlprogramm-Diffs.

Quellen:
1. Parteispendenberichte — Bundestag veröffentlicht Rechenschaftsberichte
   Neue Großspenden (>50.000 €) werden als Alert gespeichert.

2. Lobbyregister — Bundestagsverwaltung API
   AfD-nahe Organisationen tracken.

3. Wahlprogramme der Landesverbände — Programm-Tracker Erweiterung
   Alle 16 Landesverbände automatisch auf Änderungen prüfen.
"""
import logging
import re
from datetime import datetime, timedelta, timezone

import httpx
import feedparser
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import Post, ProgramDocument

logger = logging.getLogger(__name__)
REQUEST_TIMEOUT = 30

# ── Parteispenden ──────────────────────────────────────────────────────────────
# Bundestag veröffentlicht Großspenden-Meldungen als Drucksachen
# und als RSS via DIP

SPENDEN_FEEDS = [
    {
        "name": "Bundestag Großspenden AfD",
        "url": "https://www.bundestag.de/rss/parteispenden",
        "bundesland": None,
    },
]

# ── Lobbyregister ──────────────────────────────────────────────────────────────
LOBBYREGISTER_BASE = "https://www.lobbyregister.bundestag.de/suche"

LOBBY_SEARCH_TERMS = [
    "AfD",
    "Alternative für Deutschland",
    "Desiderius-Erasmus-Stiftung",
    "Institut für Staatspolitik",
    "Compact",
]

# ── Wahlprogramme Landesverbände ───────────────────────────────────────────────
LANDESVERBANDS_PROGRAMME = [
    {"bundesland": "BY", "name": "AfD Bayern — Programm",
     "url": "https://www.afd-bayern.de/programm/"},
    {"bundesland": "SN", "name": "AfD Sachsen — Programm",
     "url": "https://afd-sachsen.de/programm/"},
    {"bundesland": "TH", "name": "AfD Thüringen — Programm",
     "url": "https://afd-thueringen.de/programm/"},
    {"bundesland": "NW", "name": "AfD NRW — Programm",
     "url": "https://afd-nrw.de/programm/"},
    {"bundesland": "BE", "name": "AfD Berlin — Programm",
     "url": "https://afd-berlin.de/programm/"},
    {"bundesland": "BB", "name": "AfD Brandenburg — Programm",
     "url": "https://afd-brandenburg.de/programm/"},
    {"bundesland": "MV", "name": "AfD MV — Programm",
     "url": "https://afd-mv.de/programm/"},
    {"bundesland": "ST", "name": "AfD Sachsen-Anhalt — Programm",
     "url": "https://afd-lsa.de/programm/"},
    {"bundesland": "HE", "name": "AfD Hessen — Programm",
     "url": "https://afd-hessen.de/programm/"},
    {"bundesland": "NI", "name": "AfD Niedersachsen — Programm",
     "url": "https://afd-niedersachsen.de/programm/"},
    {"bundesland": "SH", "name": "AfD Schleswig-Holstein — Programm",
     "url": "https://afd-sh.de/programm/"},
    {"bundesland": "RP", "name": "AfD Rheinland-Pfalz — Programm",
     "url": "https://afd-rlp.de/programm/"},
    {"bundesland": "SL", "name": "AfD Saarland — Programm",
     "url": "https://afd-saarland.de/programm/"},
    {"bundesland": "HH", "name": "AfD Hamburg — Programm",
     "url": "https://afd-hamburg.de/programm/"},
    {"bundesland": "HB", "name": "AfD Bremen — Programm",
     "url": "https://afd-bremen.de/programm/"},
    {"bundesland": "BW", "name": "AfD Baden-Württemberg — Programm",
     "url": "https://www.afd-bw.de/programm/"},
]


def collect_spenden(db: Session) -> int:
    """Sammelt Großspenden-Meldungen an die AfD."""
    total = 0
    for feed_meta in SPENDEN_FEEDS:
        try:
            feed = feedparser.parse(feed_meta["url"])
            for entry in feed.get("entries", []):
                title = entry.get("title", "").lower()
                if "afd" not in title and "alternative" not in title:
                    continue
                text = f"[Parteispende] {entry.get('title','')}\n\n{entry.get('summary','')[:1000]}"
                content_hash = Post.make_content_hash("spenden", "Bundestag", text)
                if db.scalars(select(Post).where(Post.content_hash == content_hash)).first():
                    continue
                db.add(Post(
                    source             = "spenden",
                    source_id          = entry.get("id", "")[:256],
                    channel_or_account = "Parteispenden AfD",
                    bundesland         = None,
                    text               = text[:5000],
                    url                = entry.get("link"),
                    published_at       = datetime.now(timezone.utc),
                    content_hash       = content_hash,
                    matched_keywords   = "spenden,afd,finanzen",
                    is_filtered_out    = False,
                ))
                total += 1
            if total:
                db.commit()
        except Exception:
            logger.exception("Fehler beim Sammeln von Parteispenden")
    return total


def collect_landesverbands_programme(db: Session) -> int:
    """Registriert Wahlprogramme aller 16 Landesverbände im Programm-Tracker."""
    registered = 0
    for prog in LANDESVERBANDS_PROGRAMME:
        existing = db.scalars(
            select(ProgramDocument).where(ProgramDocument.url == prog["url"])
        ).first()
        if not existing:
            db.add(ProgramDocument(
                level = f"Land_{prog['bundesland']}",
                title = prog["name"],
                url   = prog["url"],
            ))
            registered += 1
    if registered:
        db.commit()
        logger.info("Landesverbands-Programme: %d neu registriert", registered)
    return registered


def collect_lobbyregister(db: Session) -> int:
    """Sucht nach AfD-nahen Organisationen im Lobbyregister."""
    total = 0
    try:
        with httpx.Client(timeout=REQUEST_TIMEOUT) as client:
            for term in LOBBY_SEARCH_TERMS:
                resp = client.get(
                    LOBBYREGISTER_BASE,
                    params={"q": term, "page": 0, "size": 10},
                    headers={"Accept": "application/json"},
                )
                if resp.status_code != 200:
                    continue
                try:
                    data = resp.json()
                except Exception:
                    continue

                for item in data.get("content", []):
                    name = item.get("name", "")
                    reg_nr = item.get("registerNumber", "")
                    text = f"[Lobbyregister] {name} (Nr. {reg_nr})\nSuchbegriff: {term}"
                    content_hash = Post.make_content_hash("lobbyregister", name, text)
                    if db.scalars(select(Post).where(Post.content_hash == content_hash)).first():
                        continue
                    db.add(Post(
                        source             = "lobbyregister",
                        source_id          = reg_nr[:256],
                        channel_or_account = "Lobbyregister Bundestag",
                        bundesland         = None,
                        text               = text[:5000],
                        url                = f"https://www.lobbyregister.bundestag.de/suche/{reg_nr}",
                        published_at       = datetime.now(timezone.utc),
                        content_hash       = content_hash,
                        matched_keywords   = "lobbyregister,afd,transparenz",
                        is_filtered_out    = False,
                    ))
                    total += 1
        if total:
            db.commit()
    except Exception:
        logger.exception("Fehler beim Abrufen des Lobbyregisters")
    logger.info("Lobbyregister: %d neue Eintraege", total)
    return total


def run_all(db: Session) -> dict:
    """Alle Datenquellen auf einmal."""
    return {
        "spenden":     collect_spenden(db),
        "lobbyregister": collect_lobbyregister(db),
        "landesverbands_programme": collect_landesverbands_programme(db),
    }
