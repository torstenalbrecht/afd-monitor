"""Grossspenden an die AfD (ueber 35.000 Euro) von bundestag.de, oeffentliche Seite /spenden.

Quelle: Die Bundestagspraesidentin veroeffentlicht Spenden, die im Einzelfall 35.000 Euro uebersteigen
(§ 25 Abs. 3 Satz 3 PartG, bis 04.03.2024: 50.000 Euro), je Jahr unter
https://www.bundestag.de/parlament/praesidium/parteienfinanzierung/fundstellen50000/<jahr>

Datenschutz: Gespeichert und angezeigt werden Spender (Name bzw. Firma), Ort und ggf. Land, Betrag, Daten
und die Drucksache. Strasse und Hausnummer werden beim Einlesen verworfen und nie gespeichert.

Ablage ohne Migration in app_state ("spenden:<jahr>", JSON-Liste). Neue Spenden erzeugen zusaetzlich einen
Beitrag (Quelle "spenden"), damit sie in Monitor und Presseschau auftauchen, und eine Benachrichtigung.

    python -m app.spenden                 # aktuelles und Vorjahr abrufen (Timer)
    python -m app.spenden --jahre 2024 2025 2026 --dry-run
"""
import argparse
import html
import json
import logging
import re
from datetime import date, datetime, timezone

import httpx
from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse

logger = logging.getLogger(__name__)
BASE_URL = "https://www.bundestag.de/parlament/praesidium/parteienfinanzierung/fundstellen50000/{jahr}"
UA = "afd-monitor/1.0 (+https://afd-monitor.de; Grossspenden)"
STATE_PREFIX = "spenden:"
FIRST_YEAR = 2024
PARTY = re.compile(r"\bAfD\b|Alternative\s+f(ü|ue)r\s+Deutschland", re.I)
ORG = re.compile(r"\b(GmbH|mbH|AG|KG|OHG|GbR|UG|SE|e\.\s?V\.|eG|Ltd\.?|Inc\.?|LLC|S\.A\.|Stiftung|Verband|"
                 r"Verein|Holding|Gruppe|Group|Bank|Kanzlei)\b", re.I)
PLZ_LINE = re.compile(r"^(?:[A-Z]{1,3}[-\s])?(\d{4,5})\s+(.+)$")
COUNTRIES = {"schweiz", "österreich", "oesterreich", "usa", "vereinigte staaten", "liechtenstein", "luxemburg",
             "niederlande", "belgien", "frankreich", "italien", "spanien", "polen", "tschechien", "dänemark",
             "vereinigtes königreich", "großbritannien", "ungarn", "zypern", "monaco", "kanada"}

router = APIRouter()
_templates = None


def init(templates) -> APIRouter:
    global _templates
    _templates = templates
    return router


# ── Einlesen (reine Funktionen, getestet) ───────────────────────────────────

def _text(fragment: str) -> list:
    """HTML-Zelle -> Liste von Textzeilen (an <br>, <p>, <li> getrennt)."""
    f = re.sub(r"(?i)<br\s*/?>|</p>|</li>|</div>", "\n", fragment or "")
    f = re.sub(r"<[^>]+>", " ", f)
    lines = [re.sub(r"\s+", " ", html.unescape(x)).strip() for x in f.split("\n")]
    return [x for x in lines if x]


def parse_amount(s: str):
    m = re.search(r"(\d{1,3}(?:\.\d{3})+|\d+)(?:,(\d{1,2}))?", s or "")
    if not m:
        return None
    return float(m.group(1).replace(".", "") + "." + (m.group(2) or "0"))


def parse_date(s: str):
    m = re.search(r"(\d{1,2})\.(\d{1,2})\.(\d{4})", s or "")
    return date(int(m.group(3)), int(m.group(2)), int(m.group(1))).isoformat() if m else None


def parse_donor(lines: list) -> dict:
    """Spender-Zelle -> Name, Ort, Land, Art. Strasse/Hausnummer werden verworfen."""
    lines = [l for l in lines if not l.lower().startswith("c/o")]
    plz_i = next((i for i, l in enumerate(lines) if PLZ_LINE.match(l)), None)
    if plz_i is None:
        name_lines, ort, land = lines[:1], "", ""
    else:
        before = lines[:plz_i]
        # letzte Zeile vor der PLZ ist meist die Strasse (enthaelt eine Ziffer oder "str")
        if before and (re.search(r"\d", before[-1]) or re.search(r"(?i)str(\.|asse|aße)|weg\b|platz\b", before[-1])):
            before = before[:-1]
        name_lines = before or lines[:1]
        ort = PLZ_LINE.match(lines[plz_i]).group(2).strip()
        rest = [l for l in lines[plz_i + 1:] if l.lower().strip(" .") in COUNTRIES]
        land = rest[0] if rest else ""
    name = re.sub(r"\s+", " ", " ".join(name_lines)).strip(" ,")
    return {"spender": name, "ort": ort, "land": land, "art": "Organisation" if ORG.search(name) else "Privatperson"}


def parse_page(page: str, jahr: int, url: str) -> list:
    """Alle AfD-Zeilen einer Jahresseite."""
    out = []
    for tr in re.findall(r"(?is)<tr[^>]*>(.*?)</tr>", page or ""):
        cells = re.findall(r"(?is)<t[dh][^>]*>(.*?)</t[dh]>", tr)
        if len(cells) < 4 or not PARTY.search(" ".join(_text(cells[0]))):
            continue
        partei = " ".join(_text(cells[0]))
        betrag = parse_amount(" ".join(_text(cells[1])))
        if betrag is None:
            continue
        donor = parse_donor(_text(cells[2]))
        eingang = parse_date(" ".join(_text(cells[3])))
        anzeige_cell = cells[4] if len(cells) > 4 else ""
        drs = re.search(r"(\d{2}/\d{3,6})", " ".join(_text(anzeige_cell)))
        href = re.search(r'href="([^"]+)"', anzeige_cell or "")
        hinweis = " ".join(" ".join(_text(c)) for c in cells[5:]).strip()
        out.append({
            "jahr": jahr, "partei": partei, "betrag": betrag, **donor,
            "datum_spende": eingang, "datum_anzeige": parse_date(" ".join(_text(anzeige_cell))),
            "drucksache": drs.group(1) if drs else "",
            "drucksache_url": html.unescape(href.group(1)) if href else "",
            "quelle": url, "hinweis": hinweis[:300],
        })
    return out


def key(d: dict) -> str:
    return f"{d['jahr']}|{d['spender'].lower()}|{d['betrag']:.2f}|{d.get('datum_spende') or ''}"


# ── Abruf und Ablage ────────────────────────────────────────────────────────

def fetch_year(jahr: int, client=None) -> list:
    url = BASE_URL.format(jahr=jahr)
    h = client or httpx.Client(timeout=60, headers={"User-Agent": UA}, follow_redirects=True)
    r = h.get(url)
    r.raise_for_status()
    return parse_page(r.text, jahr, url)


def load(db, jahr: int) -> list:
    from app.models import AppState
    row = db.get(AppState, f"{STATE_PREFIX}{jahr}")
    try:
        return json.loads(row.value) if row and row.value else []
    except ValueError:
        return []


def save(db, jahr: int, items: list) -> None:
    from app.models import AppState
    k, now = f"{STATE_PREFIX}{jahr}", datetime.now(timezone.utc)
    payload = json.dumps(items, ensure_ascii=False)
    row = db.get(AppState, k)
    if row:
        row.value, row.updated_at = payload, now
    else:
        db.add(AppState(key=k, value=payload, updated_at=now))


def euro(v) -> str:
    return f"{v:,.2f}".replace(",", "X").replace(".", ",").replace("X", ".").removesuffix(",00") + " €"


def _post_for(db, d: dict) -> None:
    from sqlalchemy import select
    from app.models import Post
    ort = f" ({d['ort']}{', ' + d['land'] if d['land'] else ''})" if d["ort"] else ""
    text = (f"[Großspende] {euro(d['betrag'])} an {d['partei']} von {d['spender']}{ort}. "
            f"Eingang {d['datum_spende'] or '?'}, veröffentlicht als Drucksache {d['drucksache'] or '?'}.")
    h = Post.make_content_hash("spenden", "Bundestag", text)
    if db.scalars(select(Post).where(Post.content_hash == h)).first():
        return
    db.add(Post(source="spenden", source_id=key(d)[:256], channel_or_account="Großspenden (Bundestag)",
                bundesland=None, text=text[:5000], url=d["drucksache_url"] or d["quelle"],
                published_at=datetime.now(timezone.utc), content_hash=h,
                matched_keywords="spenden,afd,finanzen", is_filtered_out=False))


def run(db, jahre: list, dry_run: bool = False, notify: bool = True) -> dict:
    neu_all = []
    with httpx.Client(timeout=60, headers={"User-Agent": UA}, follow_redirects=True) as h:
        for jahr in jahre:
            try:
                items = fetch_year(jahr, h)
            except Exception as e:      # noqa: BLE001
                logger.warning("Spenden %s: Abruf fehlgeschlagen (%s)", jahr, e)
                continue
            old = load(db, jahr)
            known = {key(x) for x in old}
            neu = [x for x in items if key(x) not in known]
            logger.info("Spenden %s: %d AfD-Einträge auf der Seite, %d neu", jahr, len(items), len(neu))
            if not items and old:
                logger.warning("Spenden %s: Seite ohne AfD-Einträge, Bestand bleibt (Seitenaufbau geändert?)", jahr)
                continue
            neu_all += neu
            if dry_run:
                for x in items:
                    print(f"{x['datum_spende']}  {euro(x['betrag']):>16}  {x['spender']} ({x['ort']}) "
                          f"[{x['art']}] Drs. {x['drucksache']}")
                continue
            # vollstaendige Liste der Seite speichern (Korrekturen der Bundestagsverwaltung uebernehmen)
            merged = {key(x): x for x in old}
            merged.update({key(x): x for x in items})
            save(db, jahr, sorted(merged.values(), key=lambda x: x.get("datum_spende") or "", reverse=True))
            for x in neu:
                _post_for(db, x)
    if not dry_run:
        db.commit()
    if neu_all and notify and not dry_run:
        try:
            from app import notify as _n
            _n.send("AfD-Monitor", "Neue Großspende(n) an die AfD:\n" + "\n".join(
                f"- {euro(x['betrag'])} von {x['spender']} ({x['ort']})" for x in neu_all[:10]))
        except Exception:
            logger.exception("Benachrichtigung fehlgeschlagen")
    return {"neu": len(neu_all), "jahre": jahre}


# ── Seite /spenden ──────────────────────────────────────────────────────────

def all_items(db) -> list:
    out = []
    for jahr in range(FIRST_YEAR, date.today().year + 1):
        out += load(db, jahr)
    return out


@router.get("/spenden", response_class=HTMLResponse)
def spenden_page(request: Request, jahr: int = 0):
    import app.db as _db
    with _db.SessionLocal() as db:
        items = all_items(db)
    years = sorted({x["jahr"] for x in items}, reverse=True)
    sel = jahr if jahr in years else 0
    shown = [x for x in items if not sel or x["jahr"] == sel]
    shown.sort(key=lambda x: (x.get("datum_spende") or ""), reverse=True)
    per_year = {y: sum(x["betrag"] for x in items if x["jahr"] == y) for y in years}
    donors = {}
    for x in shown:
        d = donors.setdefault(x["spender"], {"spender": x["spender"], "ort": x["ort"], "summe": 0.0, "n": 0})
        d["summe"] += x["betrag"]; d["n"] += 1
    top = sorted(donors.values(), key=lambda d: -d["summe"])[:10]
    return _templates.TemplateResponse(request, "spenden.html", {
        "items": shown, "years": years, "sel": sel, "per_year": per_year, "top": top,
        "total": sum(x["betrag"] for x in shown), "euro": euro})


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    ap = argparse.ArgumentParser(description="Großspenden an die AfD von bundestag.de")
    y = date.today().year
    ap.add_argument("--jahre", type=int, nargs="+", default=[y - 1, y])
    ap.add_argument("--dry-run", action="store_true", help="nur anzeigen, nichts speichern")
    a = ap.parse_args()
    from app.db import SessionLocal
    with SessionLocal() as db:
        print(run(db, [j for j in a.jahre if j >= FIRST_YEAR], a.dry_run))


if __name__ == "__main__":
    main()
