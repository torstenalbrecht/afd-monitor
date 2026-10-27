"""Landtags-Protokolle: Bayern, Sachsen, Thüringen, NRW.

APIs / Quellen:
- Bayern:    https://www.bayern.landtag.de/api/  (REST, JSON)
- Sachsen:   https://edas.landtag.sachsen.de/    (OData/REST)
- Thüringen: RSS-Feed Drucksachen
- NRW:       https://www.landtag.nrw.de/        (REST)

Fallback fuer alle: öffentliche RSS-Feeds der Landtage.
Gespeichert als Post mit source="landtag_{kuerzel}".
"""
import logging
import re
import sys
from html import unescape
from urllib.parse import urljoin
from datetime import datetime, timedelta, timezone
from typing import Optional

import feedparser
import httpx
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import Post

logger = logging.getLogger(__name__)
REQUEST_TIMEOUT = 20

# RSS-Feeds der Landtage. Adressen von den offiziellen RSS-Seiten der Landtage (Stand 30.09.2026).
# "url": None = keine gueltige Adresse bekannt -> wird uebersprungen (und im Log gemeldet).
# "all_relevant": True = der Feed ist schon AfD-spezifisch, der Stichwortfilter entfaellt.
_BY = "https://www.bayern.landtag.de/webangebot3/views/rssfeed/rssfeed.xhtml"
_BB = "https://www.parlamentsdokumentation.brandenburg.de/cgi-bin/pardok-cache.pl"
_NI = "https://www.landtag-niedersachsen.de/rss/"
_SH = "http://lissh.lvn.ltsh.de/shlt/rss/"
_BW = "https://www.landtag-bw.de/de/"
_ST = "https://www.landtag.sachsen-anhalt.de/rss-feeds/"


def _f(bl, name, url, **kw):
    return {"bundesland": bl, "name": name, "source": "landtag_" + bl.lower(), "url": url, "fallback_url": None, **kw}


# Stand 30.09.2026. [geprueft] = Adresse steht so auf der offiziellen RSS-Seite des Landtags;
# [ungeprueft] = aus der Seitenadresse abgeleitet, konnte von hier aus nicht abgerufen werden
#   (der Diagnose-Log meldet, wenn ein Feed leer bleibt).
# "url": None = keine Feed-Adresse bekannt (wird uebersprungen und im Log gemeldet).
# "all_relevant": True = Feed ist schon AfD-spezifisch, der Stichwortfilter entfaellt.
LANDTAG_FEEDS = [
    # Bayern [geprueft]
    _f("BY", "Bayerischer Landtag (Drucksachen AfD-Fraktion)",
       _BY + "?institution=AfD&titel=Drucksachen+zu+Initiativen+der+AfD-Fraktion", all_relevant=True),
    # Berlin
    _f("BE", "Berliner Abgeordnetenhaus (Schriftliche Anfragen)", "https://www.parlament-berlin.de/rss/anfragen"),
    _f("BE", "Berliner Abgeordnetenhaus (Pressemitteilungen)", "https://www.parlament-berlin.de/rss/meldungen"),
    # Brandenburg [geprueft]
    _f("BB", "Brandenburgischer Landtag (Drucksachen)", _BB + "?id=98"),
    _f("BB", "Brandenburgischer Landtag (Fragen an die Regierung)", _BB + "?id=103"),
    _f("BB", "Brandenburgischer Landtag (Pressemitteilungen)",
       "https://www.landtag.brandenburg.de/cms/detail.php?template=ltbrb_rss_d"),
    # Baden-Wuerttemberg [ungeprueft]
    _f("BW", "Landtag Baden-Württemberg (Drucksachen)", _BW + "rss-feed-neue-drucksachen-509930"),
    _f("BW", "Landtag Baden-Württemberg (Pressemitteilungen)", _BW + "rss-feed-pressemitteilungen-509988"),
    # Niedersachsen [geprueft]
    _f("NI", "Niedersächsischer Landtag (Drucksachen)", _NI + "drucksachen.xml"),
    _f("NI", "Niedersächsischer Landtag (Pressemitteilungen)", _NI + "presse.xml"),
    _f("NI", "Niedersächsischer Landtag (Kurzberichte Plenum)", _NI + "kurzberichte_plenum.xml"),
    # Schleswig-Holstein [geprueft; alte http-Adressen]
    _f("SH", "Landtag Schleswig-Holstein (Drucksachen)", _SH + "aborss002.xml"),
    _f("SH", "Landtag Schleswig-Holstein (Kleine Anfragen)", _SH + "aborss003.xml"),
    _f("SH", "Landtag Schleswig-Holstein (Presseticker)", "http://www.ltsh.de/presseticker/pt.xml"),
    # Sachsen-Anhalt: offizieller AfD-Fraktions-Feed [ungeprueft]
    _f("ST", "Landtag Sachsen-Anhalt (AfD-Fraktion)", _ST + "afd", all_relevant=True),
    # Sachsen / NRW: Adresse von der RSS-Seite des Landtags eintragen (dort nicht abrufbar)
    _f("SN", "Sächsischer Landtag", None),      # https://landtag.sachsen.de/de/aktuelles/rss-feed/index
    _f("NW", "Landtag NRW", None),              # https://www.landtag.nrw.de/home/aktuelles/meldungen-und-berichte/rss-newsfeed.html
    # Ohne RSS-Angebot (nach unserer Suche): TH, HE, MV, RP, HH, HB, SL
    _f("TH", "Thüringer Landtag", None),
    _f("HE", "Hessischer Landtag", None),
    _f("MV", "Landtag Mecklenburg-Vorpommern", None),
    _f("RP", "Landtag Rheinland-Pfalz", None),
    _f("HH", "Hamburgische Bürgerschaft", None),
    _f("HB", "Bremische Bürgerschaft", None),
    _f("SL", "Landtag des Saarlandes", None),
]

AFD_KEYWORDS = [
    "afd", "alternative für deutschland", "alternative fuer deutschland",
    "björn höcke", "bjoern hoecke", "alice weidel", "tino chrupalla",
]


_ALT_RE = re.compile(r"<link\b[^>]*>", re.I)
_A_RE = re.compile(r"<a\b[^>]*href=[\"']([^\"']+)[\"']", re.I)


def discover_feed_urls(html: str, base_url: str) -> list:
    """Findet Feed-Adressen in einer HTML-Seite: erst <link rel=alternate type=rss/atom>, dann Links mit rss/feed/.xml."""
    found, seen = [], set()

    def add(u):
        u = urljoin(base_url, unescape(u.strip()))
        if u.startswith(("http://", "https://")) and u not in seen and u.rstrip("/") != base_url.rstrip("/"):
            seen.add(u); found.append(u)

    for tag in _ALT_RE.findall(html or ""):
        if re.search(r"rel=[\"']?alternate", tag, re.I) and re.search(r"type=[\"']?application/(rss|atom)\+xml", tag, re.I):
            m = re.search(r"href=[\"']([^\"']+)[\"']", tag, re.I)
            if m:
                add(m.group(1))
    for href in _A_RE.findall(html or ""):
        h = href.lower()
        if any(k in h for k in ("rss", ".xml", "/feed", "atom")) and not h.endswith((".pdf", ".jpg", ".png", ".css", ".js")):
            add(href)
    return found


def _fetch(url: str):
    return httpx.get(url, timeout=REQUEST_TIMEOUT, follow_redirects=True, headers={"User-Agent": "afd-monitor/1.0"})


_BAD_XML_CHARS = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f]")
_BARE_AMP = re.compile(r"&(?!(?:amp|lt|gt|quot|apos|#\d+|#x[0-9a-fA-F]+);)")


def sanitize_xml(text: str) -> str:
    """Macht typische Feed-Fehler lesbar: Steuerzeichen entfernen, nackte & maskieren, HTML-Entities wie &nbsp; ersetzen."""
    import html
    text = _BAD_XML_CHARS.sub("", text or "")
    text = re.sub(r"&(?!(?:amp|lt|gt|quot|apos);|#)([A-Za-z][A-Za-z0-9]{1,31});",
                  lambda m: html.unescape(m.group(0)) if html.unescape(m.group(0)) != m.group(0) else "&amp;" + m.group(1) + ";",
                  text)
    return _BARE_AMP.sub("&amp;", text)


def error_excerpt(text: str, exc, width: int = 70) -> str:
    """Stelle im Feed-Text, auf die ein feedparser-Fehler ("<unknown>:12:643: not well-formed") zeigt."""
    m = re.search(r":(\d+):(\d+)", str(exc or ""))
    if not m:
        return ""
    line, col = int(m.group(1)), int(m.group(2))
    lines = (text or "").splitlines()
    if not (1 <= line <= len(lines)):
        return ""
    row = lines[line - 1]
    return repr(row[max(0, col - width):col + width // 2])


def _parse_with_discovery(feed_meta: dict):
    """feedparser; liefert die Adresse nur eine HTML-Seite, wird dort nach der echten Feed-Adresse gesucht."""
    url = feed_meta["url"]
    feed = feedparser.parse(url, request_headers={"User-Agent": "afd-monitor/1.0"})
    if feed.get("entries"):
        return feed
    try:
        r = _fetch(url)
        ctype = r.headers.get("content-type", "")
        if feed.get("bozo") and "html" not in ctype.lower() and not r.text.lstrip()[:15].lower().startswith(("<!doctype", "<html")):
            fixed = feedparser.parse(sanitize_xml(r.text))
            if fixed.get("entries"):
                logger.warning("Landtag %s: Feed war fehlerhaftes XML (%s), nach Bereinigung %d Eintraege",
                               feed_meta["name"], feed.get("bozo_exception"), len(fixed["entries"]))
                return fixed
            logger.warning("Landtag %s: Feed bleibt unlesbar (%s). Stelle im Text: %s",
                           feed_meta["name"], feed.get("bozo_exception"),
                           error_excerpt(r.text, feed.get("bozo_exception")) or "unbekannt")
        if "html" in ctype.lower() or r.text.lstrip()[:15].lower().startswith(("<!doctype", "<html")):
            cands = discover_feed_urls(r.text, str(r.url))
            logger.warning("Landtag %s: %s ist eine HTML-Seite, kein Feed. Kandidaten: %s",
                           feed_meta["name"], url, cands[:6] or "keine gefunden")
            for cand in cands[:6]:
                f2 = feedparser.parse(cand, request_headers={"User-Agent": "afd-monitor/1.0"})
                if f2.get("entries"):
                    logger.warning("Landtag %s: Feed gefunden -> in LANDTAG_FEEDS als url eintragen: %s",
                                   feed_meta["name"], cand)
                    return f2
    except Exception as e:  # Diagnose darf den Lauf nie abbrechen
        logger.warning("Landtag %s: Feed-Suche fehlgeschlagen: %s", feed_meta["name"], e)
    return feed


def _is_afd_relevant(entry: dict) -> bool:
    text = " ".join([
        entry.get("title", ""),
        entry.get("summary", ""),
        entry.get("author", ""),
        str(entry.get("tags", "")),
    ]).lower()
    return any(kw in text for kw in AFD_KEYWORDS)


def _save_entry(db: Session, entry: dict, feed_meta: dict) -> int:
    try:
        title   = entry.get("title", "")
        summary = entry.get("summary", "")
        link    = entry.get("link", "")

        published_parsed = entry.get("published_parsed")
        if published_parsed:
            published_at = datetime(*published_parsed[:6], tzinfo=timezone.utc)
        else:
            published_at = datetime.now(timezone.utc)

        text = f"[{feed_meta['name']}] {title}"
        if summary:
            text += f"\n\n{summary[:2000]}"

        content_hash = Post.make_content_hash(feed_meta["source"], title, text)
        if db.scalars(select(Post).where(Post.content_hash == content_hash)).first():
            return 0

        db.add(Post(
            source              = feed_meta["source"],
            source_id           = entry.get("id", link)[:256],
            channel_or_account  = feed_meta["name"],
            bundesland          = feed_meta["bundesland"],
            text                = text[:5000],
            url                 = link,
            published_at        = published_at,
            content_hash        = content_hash,
            matched_keywords    = f"landtag,afd,{feed_meta['bundesland'].lower()}",
            is_filtered_out     = False,
        ))
        db.commit()
        return 1
    except Exception:
        logger.exception("Fehler beim Speichern von Landtag-Eintrag")
        db.rollback()
        return 0


def collect_landtage(db: Session, lookback_days: int = 7) -> int:
    """Sammelt AfD-relevante Eintraege aus Landtags-RSS-Feeds."""
    cutoff = datetime.now(timezone.utc) - timedelta(days=lookback_days)
    total  = 0

    for feed_meta in LANDTAG_FEEDS:
        if not feed_meta.get("url"):
            logger.warning("Landtag %s: keine Feed-Adresse hinterlegt -- uebersprungen", feed_meta["bundesland"])
            continue
        try:
            feed = _parse_with_discovery(feed_meta)
            entries = feed.get("entries", [])

            if not entries and feed_meta.get("fallback_url"):
                feed    = feedparser.parse(feed_meta["fallback_url"])
                entries = feed.get("entries", [])

            saved = in_window = relevant = 0
            for entry in entries:
                # Datum prüfen
                pp = entry.get("published_parsed")
                if pp:
                    pub = datetime(*pp[:6], tzinfo=timezone.utc)
                    if pub < cutoff:
                        continue
                in_window += 1

                # AfD-Relevanz prüfen
                if not feed_meta.get("all_relevant") and not _is_afd_relevant(entry):
                    continue
                relevant += 1

                saved += _save_entry(db, entry, feed_meta)

            total += saved
            logger.info("Landtag %s: %d neue Eintraege", feed_meta["name"], saved)
            # Diagnose: 0 neue Eintraege ist ohne diese Zahlen nicht von einem toten Feed zu unterscheiden
            if not entries:
                logger.warning(
                    "Landtag %s: Feed liefert KEINE Eintraege (HTTP %s, Fehler: %s, URL: %s) -- URL pruefen",
                    feed_meta["name"], feed.get("status", "?"),
                    feed.get("bozo_exception", "-"), feed.get("href", feed_meta["url"]))
            else:
                logger.info("Landtag %s: %d Eintraege im Feed, %d im Zeitfenster, %d mit AfD-Bezug",
                            feed_meta["name"], len(entries), in_window, relevant)

        except Exception:
            logger.exception("Fehler beim Sammeln von %s", feed_meta["name"])

    logger.info("Landtag-Collector gesamt: %d neue Eintraege", total)
    return total


if __name__ == "__main__":
    # Hilfe: python -m app.collectors.landtag_collector <Seiten-URL>  -> zeigt Feed-Kandidaten der Seite
    for _u in sys.argv[1:]:
        _r = _fetch(_u)
        print(_u, "->", _r.status_code, _r.headers.get("content-type"))
        for _c in discover_feed_urls(_r.text, str(_r.url)):
            _n = len(feedparser.parse(_c).get("entries", []))
            print("  ", _n, "Eintraege" if _n else "(kein Feed)", _c)
