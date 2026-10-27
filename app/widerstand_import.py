"""Demo-Termine aus externen Listen uebernehmen (z.B. news.de).

    python -m app.widerstand_import [--dry-run] [--approve] [--max-geocode N]

Uebernommen werden nur Fakten (Datum, Uhrzeit, Stadt, Treffpunkt, Motto) -- kein Artikeltext.
Jeder Termin verlinkt die Quelle und landet standardmaessig als 'pending' in der Freigabe.
"""
import argparse
import logging
import re
import time
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Optional
from zoneinfo import ZoneInfo

import httpx

from app.refdata.cities import BUNDESLAENDER, lookup_city

logger = logging.getLogger(__name__)
_BERLIN = ZoneInfo("Europe/Berlin")
SOURCES_FILE = Path(__file__).resolve().parent / "refdata" / "demo_sources.txt"
NOMINATIM = "https://nominatim.openstreetmap.org/search"

MONTHS = {m: i for i, m in enumerate(
    ["januar", "februar", "märz", "april", "mai", "juni", "juli", "august",
     "september", "oktober", "november", "dezember"], 1)}
_MON_RE = "|".join(["Januar", "Februar", "März", "Maerz", "April", "Mai", "Juni", "Juli", "August",
                    "September", "Oktober", "November", "Dezember"])
DATE_TXT = re.compile(rf"(\d{{1,2}})\.\s*({_MON_RE})(?:\s+(\d{{4}}))?", re.I)
DATE_NUM = re.compile(r"(\d{1,2})\.(\d{1,2})\.(\d{4})")
EVENT = re.compile(r"^(?:(?P<d>\d{1,2}\.\d{1,2}\.(?:\d{4})?)\s*[|–-]\s*)?"
                   r"(?P<h>\d{1,2})[.:](?P<m>\d{2})\s*Uhr\s*\|\s*(?P<where>[^|]+?)\s*\|\s*(?P<title>.*\S)\s*$")


@dataclass(frozen=True)
class ParsedDemo:
    starts_at: datetime      # aware, Europe/Berlin
    city: str
    meeting_point: Optional[str]
    title: str
    url: Optional[str] = None         # eigene Termin-Adresse (sonst die Listen-Seite)
    organizer: Optional[str] = None


# ── HTML -> Text ────────────────────────────────────────────────────────────
def html_to_lines(html: str) -> list:
    import lxml.html
    html = re.sub(r"(?i)<br\s*/?>|</(p|li|div|h[1-6]|tr|section|article)>", "\n", html)
    doc = lxml.html.fromstring(html)
    for bad in doc.xpath("//script|//style|//noscript"):
        bad.getparent().remove(bad)
    return [re.sub(r"\s+", " ", l).strip() for l in doc.text_content().splitlines() if l.strip()]


def _date_from(line: str, year_hint: int) -> Optional[date]:
    m = DATE_TXT.search(line)
    try:
        if m:
            mon = MONTHS[m.group(2).lower().replace("ae", "ä")]
            return date(int(m.group(3) or year_hint), mon, int(m.group(1)))
        m = DATE_NUM.search(line)
        if m:
            return date(int(m.group(3)), int(m.group(2)), int(m.group(1)))
    except (ValueError, KeyError):
        return None
    return None


def clean_city(raw: str) -> str:
    c = re.sub(r"\(.*?\)", "", raw).strip(" ,-–")
    return c


def parse_listing(html: str, today: Optional[date] = None) -> tuple:
    """Gibt (Liste[ParsedDemo], Anzahl_nicht_lesbarer_Zeilen) zurueck."""
    today = today or datetime.now(_BERLIN).date()
    lines = html_to_lines(html)
    # Jahr und Startdatum aus Titel/erster Ueberschrift
    year_hint, current = today.year, None
    for l in lines[:15]:
        d = _date_from(l, today.year)
        if d:
            year_hint, current = d.year, d
            break
    out, skipped = [], 0
    for l in lines:
        m = EVENT.match(l)
        if not m:
            if "|" not in l and len(l) < 120:
                d = _date_from(l, year_hint)
                if d:
                    current = d
            elif "Uhr" in l and "|" in l:
                skipped += 1
            continue
        day = _date_from(m.group("d") or "", year_hint) if m.group("d") else current
        if day is None:
            skipped += 1
            continue
        where = m.group("where")
        city, _, place = where.partition(",")
        city = clean_city(city)
        title = m.group("title").strip()
        if not city or len(city) > 60 or not title:
            skipped += 1
            continue
        try:
            dt = datetime(day.year, day.month, day.day, int(m.group("h")), int(m.group("m")), tzinfo=_BERLIN)
        except ValueError:
            skipped += 1
            continue
        out.append(ParsedDemo(dt, city, place.strip() or None, title[:200]))
    # Duplikate innerhalb der Seite entfernen
    uniq = {(d.starts_at, d.city.lower(), d.title.lower()): d for d in out}
    return list(uniq.values()), skipped


# ── schema.org/Event (JSON-LD) -- das nutzen viele Veranstaltungsseiten, unabhaengig vom Layout ──
def _iter_events(node):
    if isinstance(node, list):
        for x in node:
            yield from _iter_events(x)
    elif isinstance(node, dict):
        t = node.get("@type")
        ts = t if isinstance(t, list) else [t]
        if any(isinstance(x, str) and x.endswith("Event") for x in ts):
            yield node
        for k in ("@graph", "itemListElement", "item", "event", "events"):
            if k in node:
                yield from _iter_events(node[k])


def _first_str(v) -> str:
    if isinstance(v, list):
        v = v[0] if v else ""
    if isinstance(v, dict):
        v = v.get("name") or v.get("@id") or ""
    return v.strip() if isinstance(v, str) else ""


def parse_jsonld_events(html: str, base_url: str = "") -> list:
    """Liest <script type=application/ld+json> mit Events (ohne Layout-Annahmen)."""
    import json
    from urllib.parse import urljoin
    out = []
    for raw in re.findall(r"<script[^>]+application/ld\+json[^>]*>(.*?)</script>", html or "", re.I | re.S):
        try:
            data = json.loads(raw.strip())
        except ValueError:
            continue
        for ev in _iter_events(data):
            start = _first_str(ev.get("startDate"))
            try:
                dt = datetime.fromisoformat(start.replace("Z", "+00:00"))
            except ValueError:
                continue
            dt = dt.replace(tzinfo=_BERLIN) if dt.tzinfo is None else dt.astimezone(_BERLIN)
            loc = ev.get("location")
            loc = loc[0] if isinstance(loc, list) and loc else loc
            loc = loc if isinstance(loc, dict) else {}
            addr = loc.get("address")
            addr = addr if isinstance(addr, dict) else {}
            city = clean_city(_first_str(addr.get("addressLocality")))
            place = _first_str(loc.get("name"))
            if not city and place:
                city, place = clean_city(place.split(",")[0]), None
            title = _first_str(ev.get("name"))
            if not city or len(city) > 60 or not title:
                continue
            url = _first_str(ev.get("url"))
            url = urljoin(base_url, url) if url else None
            out.append(ParsedDemo(dt, city, place or None, title[:200],
                                  url if url and url.startswith(("http://", "https://")) else None,
                                  _first_str(ev.get("organizer")) or None))
    uniq = {(d.starts_at, d.city.lower(), d.title.lower()): d for d in out}
    return list(uniq.values())


def probe(url: str) -> None:
    """Diagnose fuer neue Quellen: Abruf, JSON-LD-Events, Termin-Links. Respektiert robots.txt."""
    from urllib.parse import urljoin, urlparse
    from app.discovery.sources import UA, _allowed
    print("robots.txt erlaubt:", _allowed({}, url))
    r = httpx.get(url, headers={"User-Agent": UA}, timeout=20, follow_redirects=True)
    print("HTTP", r.status_code, r.headers.get("content-type"), len(r.content), "Bytes")
    if r.status_code != 200:
        print("-> Seite nicht abrufbar (Schutz gegen Automaten?). Dann: Seite im Browser speichern und mir schicken.")
        return
    html = r.text
    print("JSON-LD-Events:", len(parse_jsonld_events(html, url)))
    print("Zeilen-Parser (news.de-Format):", len(parse_listing(html)[0]))
    host, path = urlparse(url).netloc, urlparse(url).path.rstrip("/")
    links = []
    for href in re.findall(r"href=[\"']([^\"'#]+)", html):
        full = urljoin(url, href)
        if urlparse(full).netloc == host and full.rstrip("/") != url.rstrip("/") and path in full and full not in links:
            links.append(full)
    print(f"Links unterhalb {path or '/'}: {len(links)}")
    for l in links[:15]:
        print("  ", l)


# ── Geocoding: Gazetteer -> bekannte Termine -> Nominatim (gedrosselt) ───────
def parse_nominatim(results: list) -> Optional[tuple]:
    if not results:
        return None
    r = results[0]
    addr = r.get("address", {})
    if addr.get("country_code", "de") != "de":
        return None
    try:
        return float(r["lat"]), float(r["lon"]), BUNDESLAENDER.get(addr.get("state", ""))
    except (KeyError, ValueError):
        return None


def nominatim_lookup(city: str) -> Optional[tuple]:
    r = httpx.get(NOMINATIM, params={"q": city, "countrycodes": "de", "format": "json",
                                     "limit": 1, "addressdetails": 1},
                  headers={"User-Agent": "afd-monitor-demo-import/0.1 (Demo-Termine geocodieren)"}, timeout=20)
    r.raise_for_status()
    return parse_nominatim(r.json())


class Geocoder:
    def __init__(self, db, max_remote: int = 40):
        from sqlalchemy import select
        from app.models import Demonstration
        self.cache = {}
        for city, lat, lon, bl in db.execute(
                select(Demonstration.city, Demonstration.lat, Demonstration.lon, Demonstration.bundesland)
                .where(Demonstration.lat.is_not(None))):
            self.cache.setdefault(city.lower(), (lat, lon, bl))
        self.remote_left = max_remote

    def __call__(self, city: str) -> Optional[tuple]:
        key = city.lower()
        if key in self.cache:
            return self.cache[key]
        hit = lookup_city(city)
        if not hit and self.remote_left > 0:
            self.remote_left -= 1
            try:
                time.sleep(1.1)   # Nominatim-Nutzungsrichtlinie: max. 1 Anfrage/Sekunde
                hit = nominatim_lookup(city)
            except Exception as e:
                logger.warning("Geocoding %s fehlgeschlagen: %s", city, e)
        self.cache[key] = hit
        return hit


# ── Speichern ───────────────────────────────────────────────────────────────
def _utc(dt: datetime) -> datetime:
    """Zeitzonen-unabhaengiger Vergleichswert (naive Werte gelten als UTC)."""
    return dt.astimezone(timezone.utc) if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def store(db, demos: list, source_name: str, source_url: str, geocode, approve: bool = False,
          dry_run: bool = False) -> dict:
    from sqlalchemy import select
    from app.models import Demonstration
    now = datetime.now(timezone.utc)
    existing = {(d.city.lower(), _utc(d.starts_at), d.title.lower()) for d in db.scalars(
        select(Demonstration).where(Demonstration.starts_at >= now - timedelta(days=1)))}
    stats = {"neu": 0, "bekannt": 0, "vergangen": 0, "ohne_koordinaten": 0}
    for d in demos:
        if d.starts_at < now - timedelta(hours=3):
            stats["vergangen"] += 1
            continue
        key = (d.city.lower(), _utc(d.starts_at), d.title.lower())
        if key in existing:
            stats["bekannt"] += 1
            continue
        existing.add(key)
        geo = geocode(d.city)
        if not geo:
            stats["ohne_koordinaten"] += 1
        stats["neu"] += 1
        if dry_run:
            print(f"  {d.starts_at:%d.%m. %H:%M}  {d.city:<22} {d.title[:60]}" + ("" if geo else "   [keine Koordinaten]"))
            continue
        db.add(Demonstration(
            title=d.title, city=d.city, starts_at=d.starts_at, meeting_point=d.meeting_point,
            lat=geo[0] if geo else None, lon=geo[1] if geo else None, bundesland=geo[2] if geo else None,
            organizer=d.organizer, url=d.url or source_url, description=f"Quelle: {source_name} (ungeprueft)",
            status="approved" if approve and geo else "pending", submitted_by_public=False))
    if not dry_run:
        db.commit()
    return stats


def load_sources() -> list:
    if not SOURCES_FILE.exists():
        return []
    return [l.split("#", 1)[0].strip() for l in SOURCES_FILE.read_text(encoding="utf-8").splitlines()
            if l.split("#", 1)[0].strip().startswith("http")]


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--approve", action="store_true", help="Termine mit Koordinaten direkt veroeffentlichen")
    ap.add_argument("--max-geocode", type=int, default=40)
    ap.add_argument("--probe", metavar="URL", help="neue Quelle untersuchen (schreibt nichts)")
    args = ap.parse_args()
    if args.probe:
        probe(args.probe)
        return
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(message)s")
    from app.db import SessionLocal
    from app.discovery.sources import _allowed, _get_html
    db = SessionLocal()
    try:
        geocode = Geocoder(db, args.max_geocode)
        robots: dict = {}
        for url in load_sources():
            if not _allowed(robots, url):
                logger.warning("robots.txt verbietet %s", url)
                continue
            html = _get_html(url)
            if not html:
                logger.warning("Keine HTML-Antwort von %s", url)
                continue
            demos, skipped = parse_listing(html)
            if not demos:       # Fallback: schema.org/Event, unabhaengig vom Layout
                demos = parse_jsonld_events(html, url)
            name = re.sub(r"^www\.", "", httpx.URL(url).host)
            print(f"{name}: {len(demos)} Termine gelesen, {skipped} Zeilen nicht lesbar")
            if not demos:
                print("  -> Nichts erkannt. Seitenformat geaendert? Dann Parser in parse_listing() anpassen.")
            print(store(db, demos, name, url, geocode, approve=args.approve, dry_run=args.dry_run))
    finally:
        db.close()


if __name__ == "__main__":
    main()
