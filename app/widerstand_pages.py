"""Stadtseiten, Kalender-Feed (ICS) und Event-Markup fuer die Widerstand-Termine.

Rein funktional (testbar ohne DB): Slugs, ICS-Text, schema.org-JSON-LD.
"""
import json
import re
from datetime import datetime, timedelta, timezone

SITE_NAME = "AfD-Monitor"
DEFAULT_DURATION = timedelta(hours=2)

_UMLAUTS = str.maketrans({"ä": "ae", "ö": "oe", "ü": "ue", "ß": "ss"})


def slugify_city(name: str) -> str:
    """'Halle (Saale)' -> 'halle-saale', 'Düsseldorf' -> 'duesseldorf'."""
    s = (name or "").strip().lower().translate(_UMLAUTS)
    s = re.sub(r"[^a-z0-9]+", "-", s).strip("-")
    return s[:80]


def find_city(slug: str, cities) -> str | None:
    """Liefert den echten Stadtnamen zu einem Slug (oder None)."""
    for c in cities:
        if slugify_city(c) == slug:
            return c
    return None


# ── ICS ──────────────────────────────────────────────────────────────────────

def _ics_escape(v: str) -> str:
    v = (v or "").replace("\\", "\\\\").replace(";", "\\;").replace(",", "\\,")
    return re.sub(r"\r\n|\r|\n", lambda _m: "\\n", v)   # lambda: sonst wertet re.sub "\n" wieder zum Zeilenumbruch aus


def _fold(line: str) -> str:
    """RFC 5545: Zeilen auf max. 75 Oktette falten (UTF-8-sicher)."""
    raw = line.encode("utf-8")
    if len(raw) <= 75:
        return line
    parts, cur, cur_len = [], "", 0
    limit = 75
    for ch in line:
        b = len(ch.encode("utf-8"))
        if cur_len + b > limit:
            parts.append(cur)
            cur, cur_len, limit = ch, b, 74   # Folgezeilen beginnen mit Leerzeichen
        else:
            cur += ch
            cur_len += b
    parts.append(cur)
    return "\r\n ".join(parts)


def _utc(dt: datetime) -> str:
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc).strftime("%Y%m%dT%H%M%SZ")


def build_ics(events, cal_name: str = "Widerstand – Demo-Termine",
              site: str = "https://afd-monitor.de", now: datetime | None = None) -> str:
    """events: Objekte mit id, title, city, starts_at, meeting_point, organizer, url, description."""
    now = now or datetime.now(timezone.utc)
    out = ["BEGIN:VCALENDAR", "VERSION:2.0",
           f"PRODID:-//{SITE_NAME}//Widerstand//DE", "CALSCALE:GREGORIAN", "METHOD:PUBLISH",
           f"X-WR-CALNAME:{_ics_escape(cal_name)}", "X-WR-TIMEZONE:Europe/Berlin",
           "REFRESH-INTERVAL;VALUE=DURATION:PT6H", "X-PUBLISHED-TTL:PT6H"]
    for e in events:
        loc = ", ".join(x for x in (e.meeting_point, e.city) if x)
        desc = [x for x in (e.description, f"Veranstalter: {e.organizer}" if e.organizer else None,
                            f"Mehr Infos: {e.url}" if e.url else None) if x]
        out += ["BEGIN:VEVENT",
                f"UID:{e.id}@{re.sub(r'^https?://', '', site)}",
                f"DTSTAMP:{_utc(now)}",
                f"DTSTART:{_utc(e.starts_at)}",
                f"DTEND:{_utc(e.starts_at + DEFAULT_DURATION)}",
                f"SUMMARY:{_ics_escape(e.title)}",
                f"LOCATION:{_ics_escape(loc)}"]
        if desc:
            out.append(f"DESCRIPTION:{_ics_escape(chr(10).join(desc))}")
        if e.url:
            out.append(f"URL:{e.url}")
        out.append("END:VEVENT")
    out.append("END:VCALENDAR")
    return "\r\n".join(_fold(l) for l in out) + "\r\n"


# ── schema.org/Event ─────────────────────────────────────────────────────────

def event_jsonld(e, site: str = "https://afd-monitor.de") -> dict:
    d = {
        "@type": "Event",
        "name": e.title,
        "startDate": e.starts_at.isoformat(),
        "endDate": (e.starts_at + DEFAULT_DURATION).isoformat(),
        "eventStatus": "https://schema.org/EventScheduled",
        "eventAttendanceMode": "https://schema.org/OfflineEventAttendanceMode",
        "location": {
            "@type": "Place",
            "name": e.meeting_point or e.city,
            "address": {"@type": "PostalAddress", "addressLocality": e.city, "addressCountry": "DE"},
        },
    }
    if e.lat is not None and e.lon is not None:
        d["location"]["geo"] = {"@type": "GeoCoordinates", "latitude": e.lat, "longitude": e.lon}
    if e.organizer:
        d["organizer"] = {"@type": "Organization", "name": e.organizer}
    if e.description:
        d["description"] = e.description[:500]
    if e.url:
        d["url"] = e.url
    return d


def jsonld_script(events, site: str = "https://afd-monitor.de") -> str:
    """JSON fuer ein <script type=application/ld+json>; '<' wird maskiert (kein </script>-Ausbruch)."""
    payload = {"@context": "https://schema.org",
               "@graph": [event_jsonld(e, site) for e in events]}
    return json.dumps(payload, ensure_ascii=False).replace("<", "\\u003c")
