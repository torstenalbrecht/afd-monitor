"""Liste aller Mitglieder der AfD-Fraktionen in Bundestag und Landtagen mit Rolle, Bundesland und Social-Media-Kennungen.

Quellen (alle oeffentlich):
  - abgeordnetenwatch.de API v2 (CC0): laufende Mandate, aktuelle Fraktion, Landesliste, Wikidata-Kennung
  - Wikidata: Telegram (P3789), X (P2002), TikTok (P7085), YouTube-Kanal (P2397), Instagram (P2003),
    Link zum deutschen Wikipedia-Artikel
  - bundestag.de (nur Bundestag): index.xml und Abgeordnetenprofile -> Bundesland, Mandatsart und weitere
    Social-Media-Links, die mit den Wikidata-Angaben zusammengefuehrt werden
  - Fraktionsrollen: nur Bundestag, von bundestag.de/parlament/fraktionen/afd (Stand im Skript, ROLES_AS_OF).
    Fuer Landtage kann man Rollen in LANDTAG_ROLES nachtragen ("Sachsen": {"Name": "Rolle"}).

Nur Mandate, deren AKTUELLE Fraktion die AfD ist (Fraktionsaustritte fallen raus), und je Parlament nur
die neueste Wahlperiode.
Wikidata wird von Freiwilligen gepflegt: fehlende oder veraltete Kennungen sind moeglich. Die Spalte
"im_monitor" zeigt, ob der Kanal schon unter /admin/channels beobachtet wird.

    docker compose run --rm -v "$PWD/exports:/out" app python3 scripts/fraktionsliste.py --out /out
    ... --parlamente bundestag          # nur Bundestag
    ... --parlamente landtage           # nur die 16 Landtage
    ... --parlamente sachsen,thueringen # einzelne Parlamente
"""
import argparse
import csv
import json
import logging
import re
import sys
import time
from datetime import date
from pathlib import Path

import httpx

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.collectors.abgeordnetenwatch import AwClient, mandate_row  # noqa: E402

logger = logging.getLogger("fraktionsliste")
UA = "afd-monitor/1.0 (+https://afd-monitor.de; Fraktionsliste)"

ROLES_AS_OF = "15.11.2026"
ROLES = {   # Quelle: https://www.bundestag.de/parlament/fraktionen/afd
    "Alice Weidel": "Fraktionsvorsitzende",
    "Tino Chrupalla": "Fraktionsvorsitzender",
    "Sebastian Münzenmaier": "Stellv. Fraktionsvorsitzender",
    "Beatrix von Storch": "Stellv. Fraktionsvorsitzende",
    "Jörn König": "Stellv. Fraktionsvorsitzender",
    "Markus Frohnmaier": "Stellv. Fraktionsvorsitzender",
    "Stefan Keuter": "Stellv. Fraktionsvorsitzender",
    "Bernd Baumann": "Erster Parlamentarischer Geschäftsführer",
    "Stephan Brandner": "Parlamentarischer Geschäftsführer",
    "Götz Frömming": "Parlamentarischer Geschäftsführer",
    "Enrico Komning": "Parlamentarischer Geschäftsführer",
    "Peter Felser": "Parlamentarischer Geschäftsführer",
    "Alexander Gauland": "Ehrenvorsitzender",
}
LANDTAG_ROLES: dict = {}    # z. B. {"Sachsen": {"Jörg Urban": "Fraktionsvorsitzender"}} – von Hand pflegen
LAENDER = ["Baden-Württemberg", "Bayern", "Berlin", "Brandenburg", "Bremen", "Hamburg", "Hessen",
           "Mecklenburg-Vorpommern", "Niedersachsen", "Nordrhein-Westfalen", "Rheinland-Pfalz", "Saarland",
           "Sachsen-Anhalt", "Sachsen", "Schleswig-Holstein", "Thüringen"]   # Sachsen-Anhalt vor Sachsen!
PROPS = {"telegram": "P3789", "x": "P2002", "tiktok": "P7085", "youtube": "P2397", "instagram": "P2003"}
COLUMNS = ["parlament", "name", "rolle", "bundesland", "mandat", "telegram", "x", "tiktok", "youtube", "instagram",
           "wikipedia", "abgeordnetenwatch", "wikidata", "im_monitor", "hinweis"]


# ── reine Funktionen (getestet) ─────────────────────────────────────────────

def norm_name(n: str) -> str:
    """'Dr. Alice Weidel' -> 'Alice Weidel' (Titel weg, fuer den Rollen-Abgleich)."""
    n = re.sub(r"\b(Dr|Prof|Dipl|Ing|med|jur|rer|nat|phil|h\.\s?c)\.\s*", "", n or "")
    return re.sub(r"\s+", " ", n).strip()


def land_from(text: str) -> str:
    t = text or ""
    for land in LAENDER:
        if land.lower() in t.lower():
            return land
    return ""


def electoral_info(m: dict) -> tuple:
    """(Bundesland, Mandatsart) aus electoral_data einer Kandidatur/eines Mandats."""
    ed = m.get("electoral_data") or {}
    lst = ((ed.get("electoral_list") or {}).get("label") or "")
    con = ((ed.get("constituency") or {}).get("label") or "")
    won = ed.get("mandate_won") or ""
    art = {"constituency": "Direktmandat", "list": "Landesliste"}.get(won, won)
    return land_from(lst) or land_from(con), art


def claim_values(entity: dict, prop: str) -> list:
    out = []
    for c in (entity.get("claims") or {}).get(prop, []):
        if c.get("rank") == "deprecated":
            continue
        v = ((c.get("mainsnak") or {}).get("datavalue") or {}).get("value")
        if isinstance(v, str) and v not in out:
            preferred = c.get("rank") == "preferred"
            out.insert(0, v) if preferred else out.append(v)
    return out


def social_from_entity(entity: dict) -> dict:
    vals = {k: claim_values(entity, p) for k, p in PROPS.items()}
    fmt = {
        "telegram": lambda v: f"https://t.me/{v}",
        "x": lambda v: f"https://x.com/{v}",
        "tiktok": lambda v: f"https://www.tiktok.com/@{v.lstrip('@')}",
        "youtube": lambda v: f"https://www.youtube.com/channel/{v}",
        "instagram": lambda v: f"https://www.instagram.com/{v}",
    }
    row = {k: " | ".join(fmt[k](v) for v in vs) for k, vs in vals.items()}
    title = ((entity.get("sitelinks") or {}).get("dewiki") or {}).get("title")
    row["wikipedia"] = f"https://de.wikipedia.org/wiki/{title.replace(' ', '_')}" if title else ""
    return row


# ── Abruf ───────────────────────────────────────────────────────────────────

def fold(s: str) -> str:
    return (s or "").lower().translate(str.maketrans({"ä": "ae", "ö": "oe", "ü": "ue", "ß": "ss"})).replace(" ", "")


def parliament_wanted(parliament: str, wanted: str) -> bool:
    """wanted: 'alle' | 'bundestag' | 'landtage' | kommagetrennte Namen (Umlaute egal)."""
    is_land = bool(land_from(parliament)) and parliament != "Bundestag"
    if wanted == "alle":
        return parliament == "Bundestag" or is_land
    if wanted == "bundestag":
        return parliament == "Bundestag"
    if wanted == "landtage":
        return is_land
    return any(fold(w) in fold(parliament) for w in wanted.split(",") if w.strip())


def start_year(period_label: str) -> int:
    m = re.search(r"(19|20)\d{2}", period_label or "")
    return int(m.group(0)) if m else 0


def current_only(rows: list) -> list:
    """Je Parlament nur die neueste Wahlperiode (aeltere Mandate haben bei abgeordnetenwatch oft kein Enddatum)."""
    latest = {}
    for r in rows:
        latest[r["parliament"]] = max(latest.get(r["parliament"], 0), start_year(r["period_label"]))
    return [r for r in rows if start_year(r["period_label"]) == latest[r["parliament"]]]


def afd_mandates(aw: AwClient, wanted: str = "alle", party_label: str = "AfD") -> list:
    party_id = (aw.get("parties", label=party_label).get("data") or [{}])[0].get("id")
    if not party_id:
        raise SystemExit("Partei bei abgeordnetenwatch nicht gefunden")
    raw = aw.all("candidacies-mandates", type="mandate", **{"politician[entity.party]": party_id})
    out = []
    for m in raw:
        r = mandate_row(m, party_label)
        if not r or not parliament_wanted(r["parliament"], wanted):
            continue
        if m.get("end_date"):                          # Mandat beendet (Nachruecker stehen separat drin)
            continue
        land, r["art"] = electoral_info(m)
        r["land"] = land if r["parliament"] == "Bundestag" else land_from(r["parliament"])
        out.append(r)
    return current_only(out)


HAUS = {"Berlin": "Abgeordnetenhaus Berlin", "Hamburg": "Bürgerschaft Hamburg", "Bremen": "Bürgerschaft Bremen"}


def parlament_name(parliament: str) -> str:
    if parliament == "Bundestag":
        return "Bundestag"
    land = land_from(parliament)
    return HAUS.get(land, f"Landtag {land}") if land else parliament


def role_for(parliament: str, name: str) -> str:
    n = norm_name(name)
    if parliament == "Bundestag":
        return ROLES.get(n, "Abgeordnete/r")
    return LANDTAG_ROLES.get(land_from(parliament), {}).get(n, "Abgeordnete/r")


RETRY_WAITS = (5, 15, 30, 60, 120)      # Sekunden bei Verbindungsabbruch / Serverfehler


def with_retry(fn, what: str, waits=RETRY_WAITS, sleep=time.sleep):
    """Ruft fn() auf; bei Netzfehler oder 5xx bis zu len(waits) neue Versuche, dann None."""
    for attempt in range(len(waits) + 1):
        try:
            return fn()
        except (httpx.TransportError, httpx.HTTPStatusError) as e:
            status = getattr(getattr(e, "response", None), "status_code", 0)
            if isinstance(e, httpx.HTTPStatusError) and status < 500:
                logger.warning("%s: HTTP %s, übersprungen", what, status)
                return None
            if attempt == len(waits):
                logger.warning("%s: aufgegeben nach %d Versuchen (%s)", what, attempt + 1, e)
                return None
            logger.info("%s: %s – neuer Versuch in %d s", what, type(e).__name__, waits[attempt])
            sleep(waits[attempt])


def load_cache(path) -> dict:
    try:
        return json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError, TypeError):
        return {}


def wikidata_ids(aw: AwClient, politician_ids: list, cache_path=None) -> dict:
    """Wikidata-Kennung je Profil. Zwischenstand in cache_path: ein neuer Start setzt dort fort."""
    cache = load_cache(cache_path) if cache_path else {}
    out, failed = {}, 0
    for i, pid in enumerate(politician_ids, 1):
        key = str(pid)
        if key in cache:
            out[pid] = cache[key]
            continue
        data = with_retry(lambda: aw.get(f"politicians/{pid}"), f"Profil {pid}")
        if data is None:
            failed += 1
            continue                                     # nicht cachen -> naechster Lauf versucht es erneut
        out[pid] = cache[key] = (data.get("data") or {}).get("qid_wikidata") or ""
        if cache_path and i % 10 == 0:
            Path(cache_path).write_text(json.dumps(cache), encoding="utf-8")
        if i % 25 == 0:
            logger.info("abgeordnetenwatch: %d/%d Profile", i, len(politician_ids))
    if cache_path:
        Path(cache_path).write_text(json.dumps(cache), encoding="utf-8")
    if failed:
        logger.warning("%d Profile nicht abrufbar – Skript später erneut starten, es setzt fort", failed)
    return out


def wikidata_entities(qids: list) -> dict:
    out = {}
    with httpx.Client(timeout=60, headers={"User-Agent": UA}) as h:
        for i in range(0, len(qids), 50):
            chunk = [q for q in qids[i:i + 50] if q]
            if not chunk:
                continue
            def call(chunk=chunk):
                r = h.get("https://www.wikidata.org/w/api.php", params={
                    "action": "wbgetentities", "ids": "|".join(chunk), "props": "claims|sitelinks",
                    "sitefilter": "dewiki", "format": "json"})
                r.raise_for_status()
                return r.json()
            data = with_retry(call, f"Wikidata {chunk[0]}…")
            out.update((data or {}).get("entities") or {})
            time.sleep(1)
    return out


# ── Ersatz: Wikidata-Eintrag ueber den Namen finden (wenn abgeordnetenwatch keine Kennung hat) ──

def name_keys(name: str) -> list:
    """'Dr. Hans-Peter Max Müller' -> ['hans-peter max muller', 'hans-peter muller'] (Umlaute/Akzente egal)."""
    import unicodedata
    n = norm_name(name).lower()
    n = unicodedata.normalize("NFKD", n.replace("ß", "ss")).encode("ascii", "ignore").decode()
    n = re.sub(r"[^a-z\- ]", " ", n)
    parts = [x for x in n.split() if x]
    if not parts:
        return []
    keys = [" ".join(parts)]
    if len(parts) > 2:
        keys.append(f"{parts[0]} {parts[-1]}")
    return keys


def party_qid(entities: dict) -> str:
    """Wikidata-Kennung der AfD aus den bekannten Abgeordneten (haeufigster Wert von P102 'Partei')."""
    from collections import Counter
    c = Counter(v for e in entities.values() for v in claim_ids(e, "P102"))
    return c.most_common(1)[0][0] if c else ""


def claim_ids(entity: dict, prop: str) -> list:
    out = []
    for c in (entity.get("claims") or {}).get(prop, []):
        v = ((c.get("mainsnak") or {}).get("datavalue") or {}).get("value")
        if isinstance(v, dict) and v.get("id"):
            out.append(v["id"])
    return out


def party_members(afd: str) -> dict:
    """Alle Personen mit Partei = AfD in Wikidata: name_key -> {qid, ...} (deutsche Namen und Aliasse)."""
    q = f"""SELECT ?p ?n WHERE {{ ?p wdt:P31 wd:Q5; wdt:P102 wd:{afd}.
             {{ ?p rdfs:label ?n }} UNION {{ ?p skos:altLabel ?n }} FILTER(LANG(?n) = "de") }}"""
    def call():
        with httpx.Client(timeout=120, headers={"User-Agent": UA, "Accept": "application/sparql-results+json"}) as h:
            r = h.post("https://query.wikidata.org/sparql", data={"query": q})
            r.raise_for_status()
            return r.json()
    data = with_retry(call, "Wikidata-Abfrage AfD-Mitglieder") or {}
    out = {}
    for b in (data.get("results") or {}).get("bindings", []):
        qid = b["p"]["value"].rsplit("/", 1)[-1]
        for k in name_keys(b["n"]["value"]):
            out.setdefault(k, set()).add(qid)
    return out


def match_by_name(name: str, members: dict) -> tuple:
    """(qid, hinweis). Nur eindeutige Treffer; mehrere Personen gleichen Namens -> leer + Hinweis."""
    for k in name_keys(name):
        hits = members.get(k) or set()
        if len(hits) == 1:
            return next(iter(hits)), "Wikidata über den Namen gefunden – bitte prüfen"
        if len(hits) > 1:
            return "", f"mehrere Wikidata-Einträge mit diesem Namen ({', '.join(sorted(hits)[:3])})"
    return "", ""


# ── Zweite Quelle fuer den Bundestag: Abgeordnetenprofile von bundestag.de ──

BT_INDEX = "https://www.bundestag.de/xml/v2/mdb/index.xml"
SOCIAL_URL = re.compile(r"https?://[^\s\"'<>()]+", re.I)


def bundestag_index(xml_text: str) -> list:
    """AfD-Abgeordnete aus index.xml: name, land, gewaehlt, xml_url, bio_url."""
    import xml.etree.ElementTree as ET
    root = ET.fromstring(xml_text)
    out = []
    for m in root.iter("mdb"):
        if "afd" not in (m.get("fraktion") or "").lower():
            continue
        t = lambda tag: (m.findtext(tag) or "").strip()
        nach, _, vor = t("mdbName").partition(",")
        out.append({"id": t("mdbID"), "name": f"{vor.strip()} {nach.strip()}".strip(), "land": t("mdbLand"),
                    "gewaehlt": t("mdbGewaehlt"), "xml_url": t("mdbInfoXMLURL"), "bio_url": t("mdbBioURL")})
    return out


def classify_url(u: str) -> tuple:
    """URL -> (art, normalisierte URL) oder ('', ''). Teilen-Links und Konten des Bundestags fallen raus."""
    u = u.rstrip(".,;)/").split("?")[0].split("#")[0]
    low = u.lower()
    rules = [("telegram", r"https?://(?:www\.)?(?:t\.me|telegram\.me)/(?:s/)?([A-Za-z0-9_]{4,})$", "https://t.me/{}"),
             ("x", r"https?://(?:www\.|mobile\.)?(?:x|twitter)\.com/([A-Za-z0-9_]{1,30})$", "https://x.com/{}"),
             ("tiktok", r"https?://(?:www\.|m\.)?tiktok\.com/@([A-Za-z0-9_.]{2,})$", "https://www.tiktok.com/@{}"),
             ("instagram", r"https?://(?:www\.)?instagram\.com/([A-Za-z0-9_.]{1,30})$", "https://www.instagram.com/{}"),
             ("youtube", r"https?://(?:www\.|m\.)?youtube\.com/((?:channel/|c/|user/|@)[A-Za-z0-9_.\-]+)$",
              "https://www.youtube.com/{}")]
    for art, pat, fmt in rules:
        m = re.match(pat, u, re.I)
        if not m:
            continue
        h = m.group(1)
        if "bundestag" in h.lower() or h.lower() in ("share", "intent", "home", "explore", "p", "reel", "watch"):
            return "", ""
        return art, fmt.format(h)
    return "", ""


def social_urls(text: str) -> dict:
    out = {}
    for u in SOCIAL_URL.findall(text or ""):
        art, url = classify_url(u)
        if art and url.lower() not in {x.lower() for x in out.get(art, [])}:
            out.setdefault(art, []).append(url)
    return out


def merge_links(a: str, b: list) -> str:
    """'url1 | url2' aus Wikidata + Liste aus bundestag.de, ohne Doppelte (Gross-/Kleinschreibung egal)."""
    vals = [x.strip() for x in (a or "").split("|") if x.strip()]
    seen = {v.lower().rstrip("/") for v in vals}
    for v in b or []:
        if v.lower().rstrip("/") not in seen:
            vals.append(v); seen.add(v.lower().rstrip("/"))
    return " | ".join(vals)


def bundestag_profiles(cache_path=None) -> dict:
    """name_key -> {land, gewaehlt, social:{art:[urls]}} fuer alle AfD-Abgeordneten; mit Zwischenspeicher."""
    cache = load_cache(cache_path) if cache_path else {}
    with httpx.Client(timeout=60, headers={"User-Agent": UA}, follow_redirects=True) as h:
        def get_index():
            r = h.get(BT_INDEX); r.raise_for_status(); return r.text
        text = with_retry(get_index, "bundestag.de index.xml")
        if not text:
            return {}
        entries = bundestag_index(text)
        logger.info("bundestag.de: %d AfD-Abgeordnete im Index", len(entries))
        for i, e in enumerate(entries, 1):
            if e["id"] not in cache:
                found = {}
                for url in (e["xml_url"], e["bio_url"]):      # erst XML, dann die Profilseite
                    if not url:
                        continue
                    def get(url=url):
                        r = h.get(url); r.raise_for_status(); return r.text
                    page = with_retry(get, f"bundestag.de {e['name']}")
                    found = social_urls(page or "")
                    if found:
                        break
                    time.sleep(0.5)
                cache[e["id"]] = found
                time.sleep(0.5)
                if cache_path and i % 10 == 0:
                    Path(cache_path).write_text(json.dumps(cache), encoding="utf-8")
        if cache_path:
            Path(cache_path).write_text(json.dumps(cache), encoding="utf-8")
    out = {}
    for e in entries:
        info = {"land": e["land"], "gewaehlt": {"direkt": "Direktmandat"}.get(e["gewaehlt"], e["gewaehlt"]),
                "social": cache.get(e["id"], {})}
        for k in name_keys(e["name"]):
            out.setdefault(k, info)
    return out


def monitored() -> tuple:
    """Bereits beobachtete Kanaele (fuer die Spalte im_monitor); ohne Datenbank leer."""
    try:
        from sqlalchemy import select
        from app.db import SessionLocal
        from app.models import MonitoredChannel, YoutubeChannel
        with SessionLocal() as db:
            ch = {(c.kind, c.handle.lower().lstrip("@")) for c in db.scalars(select(MonitoredChannel))}
            yt = {c.channel_id for c in db.scalars(select(YoutubeChannel))}
        return ch, yt
    except Exception as e:      # noqa: BLE001 - Liste soll auch ohne DB entstehen
        logger.warning("Kanalliste nicht lesbar (%s) – Spalte im_monitor bleibt leer", e)
        return set(), set()


def in_monitor(entity: dict, ch: set, yt: set) -> str:
    hits = []
    for kind, prop in (("telegram", "P3789"), ("tiktok", "P7085")):
        for v in claim_values(entity, prop):
            if (kind, v.lower().lstrip("@")) in ch:
                hits.append(kind)
    if any(v in yt for v in claim_values(entity, "P2397")):
        hits.append("youtube")
    return ", ".join(sorted(set(hits)))


def build(aw: AwClient, wanted: str = "alle", cache_path=None, bt_cache_path=None) -> list:
    mandates = afd_mandates(aw, wanted)
    per = {}
    for m in mandates:
        per[m["parliament"]] = per.get(m["parliament"], 0) + 1
    logger.info("%d laufende AfD-Mandate: %s", len(mandates), ", ".join(f"{k} {v}" for k, v in sorted(per.items())))
    qids = wikidata_ids(aw, [m["politician_id"] for m in mandates], cache_path)
    ents = wikidata_entities(sorted(set(q for q in qids.values() if q)))
    by_name = {}
    missing = [m for m in mandates if m["politician_id"] in qids and not qids[m["politician_id"]]]
    if missing:
        afd = party_qid(ents)
        members = party_members(afd) if afd else {}
        logger.info("Wikidata: %d ohne Kennung, Suche über den Namen unter %d AfD-Mitgliedern (Partei %s)",
                    len(missing), len(members), afd or "?")
        for m in missing:
            by_name[m["politician_id"]] = match_by_name(m["name"], members)
        extra = sorted({q for q, _ in by_name.values() if q} - set(ents))
        ents.update(wikidata_entities(extra))
        logger.info("Wikidata: %d davon über den Namen gefunden", sum(1 for q, _ in by_name.values() if q))
    ch, yt = monitored()
    rows = []
    for m in mandates:
        q = qids.get(m["politician_id"]) or ""
        name_hint = ""
        if not q and m["politician_id"] in by_name:
            q, name_hint = by_name[m["politician_id"]]
        e = ents.get(q) or {}
        s = social_from_entity(e) if e else {k: "" for k in list(PROPS) + ["wikipedia"]}
        name = m["name"]
        if m["politician_id"] not in qids:
            hinweis = ["Profil bei abgeordnetenwatch nicht abrufbar – erneut starten"]
        else:
            hinweis = [name_hint] if name_hint else ([] if q else ["kein Wikidata-Eintrag gefunden"])
        if not m["land"]:
            hinweis.append("Bundesland nicht ermittelt")
        rows.append({
            "parlament": parlament_name(m["parliament"]),
            "name": name, "rolle": role_for(m["parliament"], name), "bundesland": m["land"],
            "mandat": m["art"], **s, "abgeordnetenwatch": m.get("aw_url") or "",
            "wikidata": f"https://www.wikidata.org/wiki/{q}" if q else "",
            "im_monitor": in_monitor(e, ch, yt) if e else "", "hinweis": "; ".join(hinweis)})
    if bt_cache_path is not False and any(r["parlament"] == "Bundestag" for r in rows):
        profiles = bundestag_profiles(bt_cache_path)
        added = 0
        for r in rows:
            if r["parlament"] != "Bundestag":
                continue
            info = next((profiles[k] for k in name_keys(r["name"]) if k in profiles), None)
            if not info:
                r["hinweis"] = "; ".join(x for x in [r["hinweis"], "nicht im Index von bundestag.de gefunden"] if x)
                continue
            if not r["bundesland"] and info["land"]:
                r["bundesland"] = info["land"]
                r["hinweis"] = "; ".join(x for x in r["hinweis"].split("; ") if x and x != "Bundesland nicht ermittelt")
            if not r["mandat"] and info["gewaehlt"]:
                r["mandat"] = info["gewaehlt"]
            for art, urls in info["social"].items():
                before = r.get(art, "")
                r[art] = merge_links(before, urls)
                added += r[art] != before
        logger.info("bundestag.de: %d Kanal-Einträge ergänzt", added)
    rank = {r: i for i, r in enumerate(dict.fromkeys(list(ROLES.values()) + ["Fraktionsvorsitzende", "Fraktionsvorsitzender"]))}
    rows.sort(key=lambda r: (r["parlament"] != "Bundestag", r["parlament"], rank.get(r["rolle"], 99),
                             r["bundesland"], norm_name(r["name"]).split()[-1]))
    return rows


def write(rows: list, out: Path) -> list:
    out.mkdir(parents=True, exist_ok=True)
    base = out / f"afd-fraktionen-{date.today().isoformat()}"
    files = [base.with_suffix(".csv")]
    with files[0].open("w", newline="", encoding="utf-8-sig") as f:      # BOM + ; -> Excel oeffnet direkt
        w = csv.DictWriter(f, fieldnames=COLUMNS, delimiter=";")
        w.writeheader(); w.writerows(rows)
    try:
        from openpyxl import Workbook
        wb = Workbook(); ws = wb.active; ws.title = "Alle"
        sheets = {"Alle": ws}
        for r in rows:                                  # dazu je Parlament ein Blatt
            name = (r["bundesland"] if r["parlament"] != "Bundestag" else "Bundestag")[:31]
            if name not in sheets:
                sheets[name] = wb.create_sheet(name)
        for title, sh in sheets.items():
            sh.append(COLUMNS)
            for r in rows:
                if title == "Alle" or (r["bundesland"] if r["parlament"] != "Bundestag" else "Bundestag")[:31] == title:
                    sh.append([r[c] for c in COLUMNS])
            sh.freeze_panes = "C2"; sh.auto_filter.ref = sh.dimensions
        wb.save(base.with_suffix(".xlsx")); files.append(base.with_suffix(".xlsx"))
    except ImportError:
        pass
    return files


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--out", default="exports", help="Zielordner (CSV, dazu XLSX falls openpyxl da ist)")
    ap.add_argument("--parlamente", default="alle",
                    help="alle | bundestag | landtage | Namen kommagetrennt, z. B. sachsen,thueringen")
    ap.add_argument("--ohne-bundestag-seiten", action="store_true",
                    help="Profile auf bundestag.de nicht abrufen (nur Wikidata)")
    a = ap.parse_args()
    aw = AwClient()
    Path(a.out).mkdir(parents=True, exist_ok=True)
    rows = build(aw, a.parlamente.strip().lower(), Path(a.out) / ".aw-profile-cache.json",
                 False if a.ohne_bundestag_seiten else Path(a.out) / ".bt-profile-cache.json")
    for f in write(rows, Path(a.out)):
        print(f)
    n = len(rows)
    print(f"{n} Abgeordnete in {len({r['parlament'] for r in rows})} Parlamenten · Telegram {sum(bool(r['telegram']) for r in rows)} · X {sum(bool(r['x']) for r in rows)}"
          f" · TikTok {sum(bool(r['tiktok']) for r in rows)} · YouTube {sum(bool(r['youtube']) for r in rows)}"
          f" · Wikipedia {sum(bool(r['wikipedia']) for r in rows)} · Anfragen abgeordnetenwatch {aw.requests}")


if __name__ == "__main__":
    main()
