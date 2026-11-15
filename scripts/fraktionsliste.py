"""Liste aller Mitglieder der AfD-Fraktionen in Bundestag und Landtagen mit Rolle, Bundesland und Social-Media-Kennungen.

Quellen (alle oeffentlich):
  - abgeordnetenwatch.de API v2 (CC0): laufende Mandate, aktuelle Fraktion, Landesliste, Wikidata-Kennung
  - Wikidata: Telegram (P3789), X (P2002), TikTok (P7085), YouTube-Kanal (P2397), Instagram (P2003),
    Link zum deutschen Wikipedia-Artikel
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


def wikidata_ids(aw: AwClient, politician_ids: list) -> dict:
    out = {}
    for i, pid in enumerate(politician_ids, 1):
        p = aw.get(f"politicians/{pid}").get("data") or {}
        out[pid] = p.get("qid_wikidata") or ""
        if i % 25 == 0:
            logger.info("abgeordnetenwatch: %d/%d Profile", i, len(politician_ids))
    return out


def wikidata_entities(qids: list) -> dict:
    out = {}
    with httpx.Client(timeout=60, headers={"User-Agent": UA}) as h:
        for i in range(0, len(qids), 50):
            chunk = [q for q in qids[i:i + 50] if q]
            if not chunk:
                continue
            r = h.get("https://www.wikidata.org/w/api.php", params={
                "action": "wbgetentities", "ids": "|".join(chunk), "props": "claims|sitelinks",
                "sitefilter": "dewiki", "format": "json"})
            r.raise_for_status()
            out.update(r.json().get("entities") or {})
            time.sleep(1)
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


def build(aw: AwClient, wanted: str = "alle") -> list:
    mandates = afd_mandates(aw, wanted)
    per = {}
    for m in mandates:
        per[m["parliament"]] = per.get(m["parliament"], 0) + 1
    logger.info("%d laufende AfD-Mandate: %s", len(mandates), ", ".join(f"{k} {v}" for k, v in sorted(per.items())))
    qids = wikidata_ids(aw, [m["politician_id"] for m in mandates])
    ents = wikidata_entities(sorted(set(q for q in qids.values() if q)))
    ch, yt = monitored()
    rows = []
    for m in mandates:
        q = qids.get(m["politician_id"]) or ""
        e = ents.get(q) or {}
        s = social_from_entity(e) if e else {k: "" for k in list(PROPS) + ["wikipedia"]}
        name = m["name"]
        hinweis = [] if q else ["keine Wikidata-Kennung"]
        if not m["land"]:
            hinweis.append("Bundesland nicht ermittelt")
        rows.append({
            "parlament": parlament_name(m["parliament"]),
            "name": name, "rolle": role_for(m["parliament"], name), "bundesland": m["land"],
            "mandat": m["art"], **s, "abgeordnetenwatch": m.get("aw_url") or "",
            "wikidata": f"https://www.wikidata.org/wiki/{q}" if q else "",
            "im_monitor": in_monitor(e, ch, yt) if e else "", "hinweis": "; ".join(hinweis)})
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
    a = ap.parse_args()
    aw = AwClient()
    rows = build(aw, a.parlamente.strip().lower())
    for f in write(rows, Path(a.out)):
        print(f)
    n = len(rows)
    print(f"{n} Abgeordnete in {len({r['parlament'] for r in rows})} Parlamenten · Telegram {sum(bool(r['telegram']) for r in rows)} · X {sum(bool(r['x']) for r in rows)}"
          f" · TikTok {sum(bool(r['tiktok']) for r in rows)} · YouTube {sum(bool(r['youtube']) for r in rows)}"
          f" · Wikipedia {sum(bool(r['wikipedia']) for r in rows)} · Anfragen abgeordnetenwatch {aw.requests}")


if __name__ == "__main__":
    main()
