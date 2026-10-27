"""Desinformations-Tracking: Faktenchecks sammeln und mit Posts verknüpfen.

Quellen:
- Correctiv Faktenchecks: https://correctiv.org/faktencheck/feed/
- Tagesschau Faktenfinder: https://www.tagesschau.de/faktenfinder/feed/rss/
- Belltower.News: https://www.belltower.news/category/faktencheck/feed/
- MIMIKAMA: https://www.mimikama.org/feed/

Pipeline:
1. RSS-Feeds der Faktencheck-Quellen sammeln
2. Neue Faktenchecks in DB speichern
3. Keywords aus Titel+Summary extrahieren
4. Matching gegen aktuelle Posts (letzten 30 Tage)
5. Treffer in post_faktenchecks speichern
"""
import logging
import re
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime

import feedparser
import httpx
from sqlalchemy import select, text
from sqlalchemy.orm import Session

from app.models import Post

logger = logging.getLogger(__name__)

# (Quelle, [Feed-Adressen; die erste mit Eintraegen gewinnt], Pflicht-Stichworte oder None)
# Belltower hat keinen eigenen Faktencheck-Feed (die alte Kategorie-Adresse liefert 404): Der Hauptfeed wird
# deshalb nur uebernommen, wenn der Beitrag selbst als Faktencheck/Desinformations-Beitrag erkennbar ist.
FAKT_TERMS = ("faktencheck", "faktencheck", "desinformation", "falschmeldung", "fake news", "falschbehauptung",
              "faktenfinder", "stimmt das")
FAKTENCHECK_FEEDS = [
    ("correctiv",  ["https://correctiv.org/faktencheck/feed/"], None),
    ("tagesschau", ["https://www.tagesschau.de/faktenfinder/index~rss2.xml",
                    "https://www.tagesschau.de/faktenfinder/feed/rss/"], None),
    ("belltower",  ["https://www.belltower.news/feed/"], FAKT_TERMS),
    ("mimikama",   ["https://www.mimikama.org/feed/"], None),
    # Ergaenzt 20.10.2026. Feed-Adressen nicht von hier pruefbar: Steht als letzte Adresse eine normale
    # Webseite, sucht _load_feed dort den verlinkten Feed (<link rel="alternate">). Welche Quelle
    # tatsaechlich liefert, zeigt /admin/health je Quelle.
    ("dpa",        ["https://dpa-factchecking.com/germany/feed/", "https://dpa-factchecking.com/germany/"], None),
    ("afp",        ["https://faktencheck.afp.com/rss.xml", "https://faktencheck.afp.com/"], None),
    ("br24",       ["https://www.br.de/nachrichten/faktenfuchs-faktencheck"], FAKT_TERMS + ("faktenfuchs",)),
    ("zdfheute",   ["https://www.zdf.de/rss/zdf/nachrichten", "https://www.zdfheute.de/"], FAKT_TERMS + ("zdfheute check",)),
    ("dw",         ["https://rss.dw.com/rdf/rss-de-all"], FAKT_TERMS),
    ("gadmo",      ["https://gadmo.eu/feed/", "https://gadmo.eu/"], None),
    ("volksverpetzer", ["https://www.volksverpetzer.de/feed/"], FAKT_TERMS + ("stimmt nicht", "fake")),
]

# AfD-relevante Keywords — nur Faktenchecks mit diesen Begriffen werden gematcht
AFD_KEYWORDS = [
    "afd", "weidel", "höcke", "chrupalla", "gauland", "brandner",
    "remigration", "migration", "abschiebung", "asyl", "flüchtling",
    "rechtsextrem", "rechtsradikal", "populismus", "desinformation",
    "wahlbetrug", "impfung",  # häufige AfD-Themen
]


def _parse_date(entry) -> datetime | None:
    """Parst das Datum eines RSS-Eintrags."""
    for field in ("published", "updated", "created"):
        val = getattr(entry, field, None)
        if val:
            try:
                return parsedate_to_datetime(val).astimezone(timezone.utc)
            except Exception:
                pass
    return None


def _extract_keywords(text: str) -> list[str]:
    """Extrahiert relevante Keywords aus einem Text."""
    text_lower = text.lower()
    found = []
    for kw in AFD_KEYWORDS:
        if kw in text_lower:
            found.append(kw)
    # Zusätzlich: Wörter die mindestens 2x vorkommen und > 5 Zeichen
    words = re.findall(r'\b[a-zäöüß]{6,}\b', text_lower)
    freq  = {}
    for w in words:
        freq[w] = freq.get(w, 0) + 1
    frequent = [w for w, c in freq.items() if c >= 2][:10]
    return list(set(found + frequent))


def _is_afd_relevant(titel: str, summary: str) -> bool:
    """Prüft ob ein Faktencheck AfD-relevant ist."""
    combined = (titel + " " + (summary or "")).lower()
    return any(kw in combined for kw in AFD_KEYWORDS)


_ALT_FEED = re.compile(r"<link\b[^>]*\brel=[\"']alternate[\"'][^>]*>", re.I)


def discover_feed_urls(html: str, base_url: str) -> list:
    """<link rel="alternate" type="application/rss+xml|atom+xml" href="..."> aus einer Webseite."""
    from urllib.parse import urljoin
    out = []
    for tag in _ALT_FEED.findall(html or ""):
        if not re.search(r"type=[\"']application/(rss|atom)\+xml", tag, re.I):
            continue
        m = re.search(r"href=[\"']([^\"']+)", tag, re.I)
        if m:
            u = urljoin(base_url, m.group(1).replace("&amp;", "&"))
            if u.startswith(("http://", "https://")) and u not in out:
                out.append(u)
    return out


def _get(url: str):
    return httpx.get(url, timeout=20, follow_redirects=True,
                     headers={"User-Agent": "Mozilla/5.0 (compatible; afd-monitor/1.0; +https://afd-monitor.de)"})


def _load_feed(url: str):
    """Feed laden (mit User-Agent, den manche Seiten verlangen) und den HTTP-Status fuer die Diagnose mitgeben.
    Liefert die Adresse eine HTML-Seite statt eines Feeds, wird der dort verlinkte Feed benutzt."""
    try:
        r = _get(url)
        feed = feedparser.parse(r.content)
        feed["http_status"] = r.status_code
        if not feed.entries and r.status_code == 200 and "html" in r.headers.get("content-type", ""):
            for alt in discover_feed_urls(r.text, str(r.url))[:3]:
                r2 = _get(alt)
                f2 = feedparser.parse(r2.content)
                if f2.entries:
                    f2["http_status"] = r2.status_code
                    f2["discovered"] = alt
                    logger.info("Faktencheck-Feed gefunden: %s -> %s", url, alt)
                    return f2
        return feed
    except Exception as e:
        feed = feedparser.parse("")
        feed["http_status"] = f"Fehler: {e}"
        return feed


LASTRUN_KEY = "lastrun:faktenchecks"


def _mark_run(db: Session) -> None:
    from app.models import AppState
    now = datetime.now(timezone.utc)
    row = db.get(AppState, LASTRUN_KEY)
    if row:
        row.value, row.updated_at = now.isoformat(), now
    else:
        db.add(AppState(key=LASTRUN_KEY, value=now.isoformat(), updated_at=now))


FEED_STATE_PREFIX = "faktencheck_feed:"
MATCH_KEY = "lastrun:faktencheck_match"


def _record_feed(db: Session, quelle: str, ok: bool, info: dict) -> None:
    """Zustand je Quelle fuer /admin/health: last_ok bleibt beim Fehlschlag stehen, damit das Alter stimmt."""
    import json
    from app.models import AppState
    now = datetime.now(timezone.utc)
    key = FEED_STATE_PREFIX + quelle
    row = db.get(AppState, key)
    old = json.loads(row.value) if row and row.value else {}
    val = {**info, "ok": ok, "last_try": now.isoformat(),
           "last_ok": now.isoformat() if ok else old.get("last_ok"),
           "fail_since": None if ok else (old.get("fail_since") or now.isoformat())}
    if row:
        row.value, row.updated_at = json.dumps(val), now
    else:
        db.add(AppState(key=key, value=json.dumps(val), updated_at=now))


def _mark_match(db: Session, matched: int, checks: int) -> None:
    import json
    from app.models import AppState
    now = datetime.now(timezone.utc)
    val = json.dumps({"verknuepft": matched, "faktenchecks": checks})
    row = db.get(AppState, MATCH_KEY)
    if row:
        row.value, row.updated_at = val, now
    else:
        db.add(AppState(key=MATCH_KEY, value=val, updated_at=now))


def collect_faktenchecks(db: Session) -> int:
    """Sammelt Faktenchecks aus RSS-Feeds und speichert sie."""
    total = 0
    feeds_ok = 0
    for quelle, feed_urls, must_have in FAKTENCHECK_FEEDS:
        try:
            feed = None
            for feed_url in feed_urls:
                feed = _load_feed(feed_url)
                if feed.entries:
                    break
                logger.warning("Faktencheck-Feed leer: %s (%s, HTTP %s)", quelle, feed_url, feed.get("http_status"))
            if not feed or not feed.entries:
                status = feed.get("http_status") if feed else None
                _record_feed(db, quelle, False, {"http": str(status), "eintraege": 0,
                                                 "grund": "Feed leer oder nicht lesbar" if status == 200 else f"HTTP {status}"})
                db.commit()
                continue
            feeds_ok += 1
            relevant_before = total

            for entry in feed.entries[:20]:
                url   = entry.get("link", "")
                titel = entry.get("title", "")
                if not url or not titel:
                    continue

                summary = entry.get("summary", "") or entry.get("description", "")
                summary = re.sub(r'<[^>]+>', '', summary)[:1000]  # HTML entfernen

                if must_have and not any(t in (titel + " " + summary).lower() for t in must_have):
                    continue
                if not _is_afd_relevant(titel, summary):
                    continue

                pub_date = _parse_date(entry)
                keywords = _extract_keywords(titel + " " + summary)

                # Bewertung aus Text extrahieren (heuristisch)
                bewertung = None
                rating_patterns = {
                    "falsch":           r"\bfalsch\b",
                    "teilweise falsch": r"teilweise\s+falsch",
                    "irreführend":      r"irref[üu]hrend",
                    "richtig":          r"\brichtig\b|\bwahr\b",
                    "übertrieben":      r"[üu]bertrieben",
                }
                combined = (titel + " " + summary).lower()
                for label, pattern in rating_patterns.items():
                    if re.search(pattern, combined):
                        bewertung = label
                        break

                # In DB speichern (ignoriere Duplikate via unique URL)
                db.execute(text("""
                    INSERT INTO faktenchecks
                      (titel, quelle, url, published_at, summary, bewertung, keywords)
                    VALUES
                      (:titel, :quelle, :url, :published_at,
                       :summary, :bewertung, :keywords)
                    ON CONFLICT (url) DO UPDATE SET
                      summary   = EXCLUDED.summary,
                      bewertung = COALESCE(EXCLUDED.bewertung, faktenchecks.bewertung)
                """), {
                    "titel":        titel[:512],
                    "quelle":       quelle,
                    "url":          url,
                    "published_at": pub_date,
                    "summary":      summary,
                    "bewertung":    bewertung,
                    "keywords":     ",".join(keywords),
                })
                total += 1
            _record_feed(db, quelle, True, {"http": str(feed.get("http_status")), "eintraege": len(feed.entries),
                                            "relevant": total - relevant_before,
                                            "feed": feed.get("discovered") or feed_url, "entdeckt": bool(feed.get("discovered"))})
            db.commit()             # je Quelle sichern: ein Fehler bei der naechsten Quelle rollt diese nicht zurueck

        except Exception as e:
            db.rollback()
            logger.exception("Fehler bei Faktencheck-Feed: %s", quelle)
            try:
                _record_feed(db, quelle, False, {"grund": f"{type(e).__name__}: {str(e)[:120]}"})
                db.commit()
            except Exception:
                db.rollback()

    if feeds_ok:
        _mark_run(db)     # Health misst den letzten erfolgreichen Lauf, nicht nur neue Eintraege
    db.commit()
    logger.info("Faktenchecks gesammelt: %d neue/aktualisierte (%d Feeds erreichbar)", total, feeds_ok)
    return total


def match_faktenchecks(db: Session) -> int:
    """Verknüpft Faktenchecks mit relevanten Posts."""
    cutoff = datetime.now(timezone.utc) - timedelta(days=30)

    # Alle Faktenchecks der letzten 30 Tage
    result = db.execute(text("""
        SELECT id, titel, summary, keywords, bewertung
        FROM faktenchecks
        WHERE created_at >= :cutoff
        ORDER BY created_at DESC
        LIMIT 100
    """), {"cutoff": cutoff})
    checks = result.fetchall()

    matched = 0
    for check_id, titel, summary, keywords_str, bewertung in checks:
        keywords = [k.strip() for k in (keywords_str or "").split(",") if k.strip()]
        if not keywords:
            continue

        # Posts finden die Keywords enthalten
        for kw in keywords[:5]:  # max 5 Keywords pro Faktencheck
            posts = db.execute(text("""
                SELECT id FROM posts
                WHERE text ILIKE :pattern
                  AND published_at >= :cutoff
                  AND is_filtered_out = false
                LIMIT 20
            """), {"pattern": f"%{kw}%", "cutoff": cutoff}).fetchall()

            for (post_id,) in posts:
                # Relevanz-Score: Anzahl übereinstimmender Keywords / Gesamt
                score = sum(
                    1 for k in keywords
                    if k in (db.execute(text("SELECT text FROM posts WHERE id=:id"),
                              {"id": str(post_id)}).scalar() or "").lower()
                ) / max(len(keywords), 1)

                db.execute(text("""
                    INSERT INTO post_faktenchecks
                      (post_id, faktencheck_id, relevanz_score, matched_at)
                    VALUES (:post_id, :fc_id, :score, NOW())
                    ON CONFLICT (post_id, faktencheck_id) DO UPDATE SET
                      relevanz_score = GREATEST(
                        post_faktenchecks.relevanz_score,
                        EXCLUDED.relevanz_score
                      )
                """), {
                    "post_id": str(post_id),
                    "fc_id":   str(check_id),
                    "score":   score,
                })
                matched += 1

    _mark_match(db, matched, len(checks))
    db.commit()
    logger.info("Faktencheck-Matching: %d Verknüpfungen", matched)
    return matched
