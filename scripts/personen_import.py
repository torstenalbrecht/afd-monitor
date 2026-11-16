"""Personen (/persons) aus der Fraktionsliste fuellen (CSV von scripts/fraktionsliste.py).

Regeln:
  - Abgleich ueber den Slug bzw. den Namen ohne Titel ("Dr. Alice Weidel" = "Alice Weidel").
  - Neue Abgeordnete werden angelegt (aktiv).
  - Bei vorhandenen Personen werden nur LEERE Felder ergaenzt. Rolle, Bundesland und Ebene
    (Bundestag / Landtag X) werden nur mit --aktualisieren ueberschrieben; Handles nie.
  - Es werden KEINE Kanaele angelegt (kein Telegram-/TikTok-/YouTube-Eintrag unter /admin/channels).
    Neue Kanaele bitte einzeln pruefen und freigeben.
  - Wer nicht mehr in der Liste steht (z. B. Fraktionsaustritt), wird nur gemeldet;
    mit --deaktivieren werden diese Personen auf inaktiv gesetzt (nur Personen mit Ebene Bundestag/Landtag).
  - Ohne --anwenden wird nichts gespeichert (Vorschau).

    docker compose run --rm -v "$PWD/exports:/out" app python3 scripts/personen_import.py /out/afd-fraktionen-<datum>.csv
    ... --anwenden [--aktualisieren] [--deaktivieren]
"""
import argparse
import csv
import re
import sys
import unicodedata
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

TITLE = re.compile(r"\b(Dr|Prof|Dipl|Ing|med|jur|rer|nat|phil|h\.\s?c)\.\s*")
EBENE_PREFIX = ("Bundestag", "Landtag", "Abgeordnetenhaus", "Bürgerschaft")


# ── reine Funktionen (getestet) ─────────────────────────────────────────────

def plain_name(n: str) -> str:
    return re.sub(r"\s+", " ", TITLE.sub("", n or "")).strip()


def slugify(n: str) -> str:
    s = plain_name(n).lower().translate(str.maketrans({"ä": "ae", "ö": "oe", "ü": "ue", "ß": "ss"}))
    s = unicodedata.normalize("NFKD", s).encode("ascii", "ignore").decode()
    return re.sub(r"[^a-z0-9]+", "-", s).strip("-")[:120]


def first(cell: str) -> str:
    return (cell or "").split("|")[0].strip()


def handle(cell: str, kind: str) -> str:
    """URL aus der Fraktionsliste -> Handle, wie es im Personen-Formular steht."""
    u = first(cell)
    if not u:
        return ""
    pats = {"telegram": r"t\.me/([^/?#]+)", "x": r"(?:x|twitter)\.com/([^/?#]+)",
            "tiktok": r"tiktok\.com/@?([^/?#]+)", "youtube": r"youtube\.com/channel/([^/?#]+)"}
    m = re.search(pats[kind], u)
    if kind == "youtube":            # das Feld kennt nur Kanal-IDs (UC…); @Namen o. Ä. bleiben leer
        return m.group(1) if m and m.group(1).startswith("UC") else ""
    return (m.group(1) if m else u).lstrip("@")[:128]


def row_to_fields(r: dict) -> dict:
    return {
        "name": plain_name(r.get("name", "")) or r.get("name", ""),
        "role": (r.get("rolle") or "").strip() or None,
        "bundesland": (r.get("bundesland") or "").strip()[:32] or None,
        "party_level": (r.get("parlament") or "").strip()[:64] or None,
        "telegram_handle": handle(r.get("telegram"), "telegram") or None,
        "twitter_handle": handle(r.get("x"), "x") or None,
        "tiktok_handle": handle(r.get("tiktok"), "tiktok") or None,
        "youtube_channel_id": handle(r.get("youtube"), "youtube")[:64] or None,
        "wikipedia_url": first(r.get("wikipedia")) or None,
    }


OFFICE = ("role", "bundesland", "party_level")
SOCIAL = ("telegram_handle", "twitter_handle", "tiktok_handle", "youtube_channel_id", "wikipedia_url")


def changes_for(person, fields: dict, aktualisieren: bool) -> dict:
    """Welche Felder einer vorhandenen Person geaendert wuerden."""
    out = {}
    for k in OFFICE + SOCIAL:
        new, old = fields.get(k), getattr(person, k, None)
        if not new or new == old:
            continue
        if not old or (aktualisieren and k in OFFICE):
            out[k] = (old, new)
    return out


# ── Lauf ────────────────────────────────────────────────────────────────────

def run(csv_path: Path, anwenden: bool, aktualisieren: bool, deaktivieren: bool) -> None:
    from sqlalchemy import select
    from app.db import SessionLocal
    from app.models import Person

    with csv_path.open(encoding="utf-8-sig", newline="") as f:
        rows = [r for r in csv.DictReader(f, delimiter=";") if (r.get("name") or "").strip()]
    if not rows:
        raise SystemExit("CSV leer oder falsches Format (Trennzeichen ;)")

    now = datetime.now(timezone.utc)
    neu, geaendert, unveraendert, seen = [], [], 0, set()
    with SessionLocal() as db:
        persons = list(db.scalars(select(Person)))
        by_slug = {p.slug: p for p in persons}
        by_name = {plain_name(p.name).lower(): p for p in persons}
        used_slugs = set(by_slug)
        for r in rows:
            fields = row_to_fields(r)
            slug = slugify(fields["name"])
            p = by_slug.get(slug) or by_name.get(fields["name"].lower())
            if p is None:
                if slug in used_slugs:                       # gleicher Name, andere Person
                    slug = f"{slug}-{slugify(fields['bundesland'] or 'x')}"
                used_slugs.add(slug)
                neu.append((fields["name"], fields["party_level"]))
                if anwenden:
                    p = Person(slug=slug, active=True, added_at=now, updated_at=now,
                               **{k: v for k, v in fields.items() if v})
                    db.add(p)
                    by_slug[slug] = p
                seen.add(slug)
                continue
            seen.add(p.slug)
            ch = changes_for(p, fields, aktualisieren)
            if not p.active and aktualisieren:               # wieder in der Fraktion -> wieder aktiv
                ch["active"] = (False, True)
            if not ch:
                unveraendert += 1
                continue
            geaendert.append((p.name, ch))
            if anwenden:
                for k, (_, v) in ch.items():
                    setattr(p, k, v)
                p.updated_at = now

        weg = [p for p in persons if p.active and p.slug not in seen
               and (p.party_level or "").startswith(EBENE_PREFIX)]
        if anwenden and deaktivieren:
            for p in weg:
                p.active, p.updated_at = False, now
        if anwenden:
            db.commit()

    modus = "GESPEICHERT" if anwenden else "VORSCHAU (nichts gespeichert, mit --anwenden speichern)"
    print(f"{modus}\n{len(rows)} Zeilen · {len(neu)} neu · {len(geaendert)} ergänzt · {unveraendert} unverändert")
    for n, lvl in neu[:400]:
        print(f"  + {n} ({lvl or '?'})")
    for n, ch in geaendert[:400]:
        print(f"  ~ {n}: " + ", ".join(f"{k}: {o or '—'} → {v}" for k, (o, v) in ch.items()))
    if weg:
        verb = "deaktiviert" if (anwenden and deaktivieren) else "nicht mehr in der Liste (mit --deaktivieren auf inaktiv)"
        print(f"{len(weg)} {verb}:")
        for p in weg:
            print(f"  - {p.name} ({p.party_level})")


def main() -> None:
    ap = argparse.ArgumentParser(description="Personen aus der Fraktionsliste fuellen")
    ap.add_argument("csv", type=Path)
    ap.add_argument("--anwenden", action="store_true", help="wirklich speichern (sonst nur Vorschau)")
    ap.add_argument("--aktualisieren", action="store_true", help="Rolle, Bundesland, Ebene auch überschreiben")
    ap.add_argument("--deaktivieren", action="store_true", help="nicht mehr gelistete Abgeordnete auf inaktiv setzen")
    a = ap.parse_args()
    run(a.csv, a.anwenden, a.aktualisieren, a.deaktivieren)


if __name__ == "__main__":
    main()
