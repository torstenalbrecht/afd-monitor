"""Offizielle Kanäle der AfD-Fraktionen (Bundestag und Landtage) finden, prüfen und einspielen.

    python scripts/fraktionskanaele.py entdecken --out /out        # Webseiten lesen -> fraktionskanaele-<datum>.csv
    python scripts/fraktionskanaele.py einspielen /out/datei.csv    # Vorschau
    python scripts/fraktionskanaele.py einspielen /out/datei.csv --anwenden
    python scripts/fraktionskanaele.py liste                        # was gespeichert ist

Nur was die Fraktion selbst verlinkt (Startseite, Impressum, Kontakt) oder ein Parlament über sie angibt.
"entdecken" schlägt vor, übernommen wird erst nach Prüfung: Spalte "uebernehmen" auf ja/nein setzen.
Ablage in app_state ("fraktion_kanaele"), keine Migration. Parteikonten (Landesverband) gehören nicht hierher.
"""
import argparse
import csv
import json
import re
import sys
from datetime import date, datetime, timezone
from html import unescape
from pathlib import Path
from urllib.parse import urljoin, urlparse

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))  # "app" finden, auch bei Aufruf als Datei

STATE_KEY = "fraktion_kanaele"
PLATTFORMEN = ("webseite", "telegram", "x", "tiktok", "youtube", "instagram", "facebook")

# Startwerte mit Quelle. "fraktion" entspricht Person.party_level aus scripts/fraktionsliste.py.
# Webseiten ohne amtliche Quelle stehen auf "prüfen" und werden beim Entdecken bestätigt oder verworfen.
SEEDS = [
    ("Bundestag", "webseite", "https://www.afdbundestag.de/", "bundestag.de, Fraktionsseite", "ja"),
    ("Bundestag", "facebook", "https://www.facebook.com/afdimbundestag/", "ArchiveTeam-Liste", "prüfen"),
    ("Bundestag", "instagram", "https://www.instagram.com/afdimbundestag/", "ArchiveTeam-Liste", "prüfen"),
    ("Bundestag", "youtube", "https://www.youtube.com/c/AfDFraktionimBundestag", "ArchiveTeam-Liste", "prüfen"),
    ("Landtag Bayern", "webseite", "https://www.afd-landtag.bayern/", "WhatsApp-Kanal der Fraktion", "prüfen"),
    ("Landtag Bayern", "telegram", "https://t.me/AfDLandtagBayern", "WhatsApp-Kanal der Fraktion", "prüfen"),
    ("Landtag Bayern", "x", "https://x.com/AfD_Bayern_LT", "WhatsApp-Kanal der Fraktion", "prüfen"),
    ("Landtag Brandenburg", "webseite", "https://afd-fraktion-brandenburg.de/", "ArchiveTeam-Liste", "prüfen"),
    ("Landtag Brandenburg", "facebook", "https://www.facebook.com/afdfraktionBB/", "ArchiveTeam-Liste", "prüfen"),
    ("Landtag Brandenburg", "instagram", "https://www.instagram.com/afdfraktionbb/", "ArchiveTeam-Liste", "prüfen"),
    ("Landtag Brandenburg", "x", "https://x.com/AfD_FraktionBB", "ArchiveTeam-Liste", "prüfen"),
    ("Landtag Brandenburg", "youtube", "https://www.youtube.com/@AfDFraktionBrandenburg", "ArchiveTeam-Liste", "prüfen"),
    ("Bürgerschaft Hamburg", "webseite", "https://afd-fraktion-hamburg.de/", "PDFs der Fraktion auf dieser Domain", "prüfen"),
    ("Landtag Hessen", "webseite", "https://www.afd-fraktion-hessen.de/", "hessischer-landtag.de, Fraktionen", "ja"),
    ("Landtag Mecklenburg-Vorpommern", "webseite", "https://afd-fraktion-mv.de/", "Fraktionszeitung auf dieser Domain", "prüfen"),
    ("Landtag Niedersachsen", "webseite", "https://www.afd-landtagsfraktion-niedersachsen.de/",
     "Landtagsbroschüre (Schreibweise unsicher)", "prüfen"),
    ("Landtag Sachsen-Anhalt", "webseite", "https://www.afdfraktion-lsa.de/", "Mail-Domain in Landtags-PDF", "prüfen"),
    ("Landtag Thüringen", "webseite", "https://afd-thl.de/", "ArchiveTeam-Liste", "prüfen"),
    ("Landtag Thüringen", "facebook", "https://www.facebook.com/afd.thl/", "ArchiveTeam-Liste", "prüfen"),
    ("Landtag Thüringen", "youtube", "https://www.youtube.com/channel/UC1PO45tNfIfTDEqXMiiCqmQ", "ArchiveTeam-Liste", "prüfen"),
    # ohne gesicherte Webseite: Baden-Württemberg, Berlin, NRW, Rheinland-Pfalz, Saarland, Sachsen.
    # Webseite hier oder in der CSV nachtragen, dann "entdecken" erneut laufen lassen.
]

PATTERNS = {
    "telegram": re.compile(r"^https?://(?:www\.)?(?:t\.me|telegram\.me)/(?!share|joinchat|\+|s/)([A-Za-z0-9_]{4,})/?$", re.I),
    "x": re.compile(r"^https?://(?:www\.|mobile\.)?(?:twitter|x)\.com/(?!intent|share|home|i/)([A-Za-z0-9_]{1,15})/?$", re.I),
    "tiktok": re.compile(r"^https?://(?:www\.)?tiktok\.com/@([A-Za-z0-9_.]+)/?$", re.I),
    "youtube": re.compile(r"^https?://(?:www\.|m\.)?youtube\.com/(@[\w.-]+|c/[\w.-]+|channel/UC[\w-]{22}|user/[\w.-]+)/?$", re.I),
    "instagram": re.compile(r"^https?://(?:www\.)?instagram\.com/(?!p/|reel/|explore/)([A-Za-z0-9_.]+)/?$", re.I),
    "facebook": re.compile(r"^https?://(?:www\.|de-de\.|m\.)?facebook\.com/(?!sharer|share|dialog|plugins)([A-Za-z0-9.\-]+)/?$", re.I),
}
HREF = re.compile(r"""href\s*=\s*["']([^"'#]+)["']""", re.I)
SUBPAGE = re.compile(r"(impressum|kontakt|social|ueber-uns|uber-uns)", re.I)


# ── reine Funktionen (getestet) ─────────────────────────────────────────────

def classify(url: str):
    """URL -> (plattform, normalisierte URL) oder None."""
    u = unescape(url or "").strip().split("?")[0]
    for name, rx in PATTERNS.items():
        m = rx.match(u)
        if m:
            h = m.group(1)
            return name, {"telegram": f"https://t.me/{h}", "x": f"https://x.com/{h}",
                          "tiktok": f"https://www.tiktok.com/@{h}", "youtube": f"https://www.youtube.com/{h}",
                          "instagram": f"https://www.instagram.com/{h}/",
                          "facebook": f"https://www.facebook.com/{h}/"}[name]
    return None


def handle_of(plattform: str, url: str) -> str:
    """Nutzername aus der URL, für den Abgleich mit beobachteten Kanälen."""
    path = urlparse(url).path.strip("/")
    return path.lstrip("@").split("/")[-1].lower() if plattform in ("telegram", "x", "tiktok", "instagram") else path.lower()


def links_in(html: str, base: str) -> list:
    return [urljoin(base, h) for h in HREF.findall(html or "")]


def socials(html: str, base: str) -> dict:
    """Alle Social-Links einer Seite, je Plattform in Reihenfolge des Auftretens."""
    out = {}
    for href in links_in(html, base):
        hit = classify(href)
        if hit and hit[1] not in out.setdefault(hit[0], []):
            out[hit[0]].append(hit[1])
    return {k: v for k, v in out.items() if v}


def subpages(html: str, base: str, limit: int = 3) -> list:
    host = urlparse(base).netloc
    seen = []
    for href in links_in(html, base):
        if urlparse(href).netloc == host and SUBPAGE.search(href) and href not in seen:
            seen.append(href)
    return seen[:limit]


def merge(rows: list, found: dict, fraktion: str, quelle: str) -> list:
    """Gefundene Links zu den Zeilen; vorhandene Einträge werden bestätigt statt verdoppelt."""
    have = {(r["fraktion"], r["url"].rstrip("/").lower()): r for r in rows}
    for plattform, urls in found.items():
        for i, u in enumerate(urls):
            key = (fraktion, u.rstrip("/").lower())
            if key in have:
                r = have[key]
                if quelle not in r["quelle"]:
                    r["quelle"] = f"{r['quelle']}; {quelle}"
                r["uebernehmen"] = "ja"
                continue
            row = {"fraktion": fraktion, "plattform": plattform, "url": u, "quelle": quelle,
                   "uebernehmen": "ja" if i == 0 else "prüfen"}
            rows.append(row)
            have[key] = row
    return rows


def to_state(rows: list) -> dict:
    """Geprüfte Zeilen -> {fraktion: {plattform: [url, ...]}}."""
    out = {}
    for r in rows:
        if (r.get("uebernehmen") or "").strip().lower() not in ("ja", "j", "x", "1"):
            continue
        p = (r.get("plattform") or "").strip().lower()
        if p not in PLATTFORMEN or not (r.get("url") or "").startswith("http"):
            continue
        lst = out.setdefault(r["fraktion"].strip(), {}).setdefault(p, [])
        if r["url"].strip() not in lst:
            lst.append(r["url"].strip())
    return out


# ── Netz und Dateien ────────────────────────────────────────────────────────

def fetch(client, url: str) -> str:
    try:
        r = client.get(url, follow_redirects=True, timeout=20)
        return r.text if r.status_code == 200 and "html" in r.headers.get("content-type", "") else ""
    except Exception as e:  # Webseite fehlt oder blockt: in der CSV vermerken, nicht abbrechen
        print(f"  ! {url}: {type(e).__name__}", file=sys.stderr)
        return ""


def entdecken(out_dir: Path, seed_csv: Path = None) -> Path:
    import httpx
    rows = [dict(zip(("fraktion", "plattform", "url", "quelle", "uebernehmen"), s)) for s in SEEDS]
    if seed_csv:  # eigene Nachträge (z. B. Webseiten für BW, Berlin) mitnehmen
        rows += [r for r in read_csv(seed_csv) if (r["fraktion"], r["url"]) not in {(x["fraktion"], x["url"]) for x in rows}]
    sites = [(r["fraktion"], r["url"]) for r in rows if r["plattform"] == "webseite"]
    headers = {"User-Agent": "afd-monitor.de Recherche (oeffentliche Fraktionsseiten)"}
    with httpx.Client(headers=headers) as client:
        for fraktion, url in sites:
            print(f"{fraktion}: {url}")
            html = fetch(client, url)
            site_row = next(r for r in rows if r["fraktion"] == fraktion and r["url"] == url)
            if not html:
                site_row["quelle"] += "; nicht erreichbar"
                site_row["uebernehmen"] = "prüfen"
                continue
            site_row["uebernehmen"] = "ja"
            merge(rows, socials(html, url), fraktion, "Startseite der Fraktion")
            for sub in subpages(html, url):
                merge(rows, socials(fetch(client, sub), sub), fraktion, f"Fraktionsseite {urlparse(sub).path}")
    rows.sort(key=lambda r: (r["fraktion"] != "Bundestag", r["fraktion"], PLATTFORMEN.index(r["plattform"])
                             if r["plattform"] in PLATTFORMEN else 99))
    out_dir.mkdir(parents=True, exist_ok=True)
    path = out_dir / f"fraktionskanaele-{date.today().isoformat()}.csv"
    with path.open("w", newline="", encoding="utf-8-sig") as f:
        w = csv.DictWriter(f, fieldnames=["fraktion", "plattform", "url", "quelle", "uebernehmen"], delimiter=";")
        w.writeheader(); w.writerows(rows)
    print(f"{len(rows)} Einträge -> {path}")
    return path


def read_csv(path: Path) -> list:
    with path.open(encoding="utf-8-sig", newline="") as f:
        return [{k: (v or "").strip() for k, v in r.items()} for r in csv.DictReader(f, delimiter=";")]


def load_state(db) -> dict:
    from app.models import AppState
    row = db.get(AppState, STATE_KEY)
    try:
        return (json.loads(row.value) if isinstance(row.value, str) else row.value or {}).get("fraktionen", {}) if row else {}
    except ValueError:
        return {}


def einspielen(path: Path, anwenden: bool) -> None:
    data = to_state(read_csv(path))
    viele = []
    for fr, ch in data.items():
        print(f"{fr:34} " + ", ".join(f"{p} {len(u)}" for p, u in ch.items()))
        viele += [f"{fr}: {p} {len(u)}" for p, u in ch.items() if len(u) > 2]
    if viele:
        print("\nAchtung, mehr als zwei Konten je Plattform – meist Konten einzelner Abgeordneter, nicht der Fraktion:")
        print("  " + "\n  ".join(viele))
    if not anwenden:
        print("VORSCHAU – mit --anwenden speichern"); return
    from app.db import SessionLocal
    from app.models import AppState
    val = json.dumps({"stand": datetime.now(timezone.utc).isoformat(), "quelle": path.name, "fraktionen": data},
                     ensure_ascii=False)
    with SessionLocal() as db:
        row = db.get(AppState, STATE_KEY)
        if row:
            row.value, row.updated_at = val, datetime.now(timezone.utc)
        else:
            db.add(AppState(key=STATE_KEY, value=val, updated_at=datetime.now(timezone.utc)))
        db.commit()
    print(f"gespeichert unter {STATE_KEY}: {len(data)} Fraktionen")


def liste() -> None:
    from app.db import SessionLocal
    with SessionLocal() as db:
        for fr, ch in load_state(db).items():
            print(fr)
            for p, urls in ch.items():
                for u in urls:
                    print(f"  {p:10} {u}")


def main() -> None:
    ap = argparse.ArgumentParser(description="Offizielle Kanäle der AfD-Fraktionen")
    sub = ap.add_subparsers(dest="cmd", required=True)
    e = sub.add_parser("entdecken"); e.add_argument("--out", type=Path, default=Path("exports"))
    e.add_argument("--nachtraege", type=Path, help="CSV mit eigenen Zeilen (gleiche Spalten), z. B. weitere Webseiten")
    i = sub.add_parser("einspielen"); i.add_argument("csv", type=Path); i.add_argument("--anwenden", action="store_true")
    sub.add_parser("liste")
    a = ap.parse_args()
    if a.cmd == "entdecken":
        entdecken(a.out, a.nachtraege)
    elif a.cmd == "einspielen":
        einspielen(a.csv, a.anwenden)
    else:
        liste()


if __name__ == "__main__":
    main()
