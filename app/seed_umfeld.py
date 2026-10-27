"""Umfeld-Medien aus app/refdata/umfeld_media.json als Kanaele anlegen.

    python -m app.seed_umfeld            # Trockenlauf: zeigt, was passieren wuerde
    python -m app.seed_umfeld --apply    # anlegen/aktualisieren und bestehende Posts kennzeichnen

Regeln:
- Nur Eintraege mit geprueftem 'feed' werden angelegt (kind=rss). Ohne Feed: nur Hinweis.
- Die Notiz enthaelt die belegte Einstufung samt Quelle. Ohne 'quelle' steht keine Einstufung, nur ein neutraler Hinweis.
- Bestehende Kanaele: Kategorie wird angeglichen, eine vorhandene Notiz bleibt erhalten (ausser --overwrite-notes).
"""
import json
import logging
from pathlib import Path
from typing import Optional

from app.umfeld import UMFELD, apply_channel_category, clean_category

logger = logging.getLogger(__name__)

SEED_FILE = Path(__file__).resolve().parent / "refdata" / "umfeld_media.json"
NOTE_PREFIX = "Seed Umfeld"


def load_entries(path: Path = SEED_FILE) -> list:
    data = json.loads(path.read_text(encoding="utf-8"))
    return [e for e in data.get("entries", []) if isinstance(e, dict)]


def build_note(e: dict) -> str:
    """Oeffentlich sichtbare Notiz (Kanalseite): belegte Fremdeinordnung + Quelle, sonst neutral."""
    if clean_category(e.get("category") or "") != UMFELD:
        return (e.get("typ") or "")[:500]
    einstufung, quelle = (e.get("einstufung") or "").strip(), (e.get("quelle") or "").strip()
    if einstufung and quelle:
        return f"Umfeld-Medium. Einordnung (Fremdeinschaetzung): {einstufung} Quelle: {quelle}"
    return "Umfeld-Medium. Einordnung noch nicht belegt."


def plan(entries: list) -> tuple:
    """-> (importierbar, uebersprungen[(name, grund)])."""
    todo, skipped = [], []
    for e in entries:
        name = e.get("name", "?")
        if e.get("monitor") is False:
            skipped.append((name, "wird nicht beobachtet (Referenzquelle)"))
        elif not e.get("feed"):
            hint = e.get("feed_status") or "kein Feed hinterlegt"
            cand = e.get("feed_candidate")
            skipped.append((name, hint + (f" Kandidat: {cand}" if cand else "")))
        else:
            todo.append(e)
    return todo, skipped


def seed(db, entries: list, apply: bool = False, overwrite_notes: bool = False,
         shorten: bool = False) -> list:
    """Legt Kanaele an / gleicht Kategorien ab. Gibt Berichtszeilen zurueck."""
    from sqlalchemy import select
    from app.models import MonitoredChannel

    todo, skipped = plan(entries)
    report = []
    for e in todo:
        cat = clean_category(e.get("category") or "")
        note = build_note(e)
        bl: Optional[str] = e.get("bundesland")
        ch = db.scalars(select(MonitoredChannel).where(MonitoredChannel.kind == "rss")
                        .where(MonitoredChannel.handle == e["feed"])).first()
        if ch is None:
            report.append(f"NEU      {e['name']} [{cat}] {e['feed']}")
            if apply:
                ch = MonitoredChannel(kind="rss", handle=e["feed"], bundesland=bl, category=cat, note=note)
                db.add(ch)
                db.commit()
        else:
            changes = []
            if ch.category != cat:
                changes.append(f"Kategorie {ch.category}->{cat}")
            if not ch.note or overwrite_notes:
                changes.append("Notiz")
            if not changes:
                report.append(f"UNVERAENDERT {e['name']}")
                continue
            report.append(f"UPDATE   {e['name']}: {', '.join(changes)}")
            if apply:
                ch.category = cat
                if not ch.note or overwrite_notes:
                    ch.note = note
                db.commit()
        if apply and ch is not None:
            n = apply_channel_category(db, ch, shorten=shorten)
            if n:
                report.append(f"         {n} vorhandene Posts gekennzeichnet")
    report += [f"UEBERSPRUNGEN {name}: {why}" for name, why in skipped]
    return report


if __name__ == "__main__":
    import argparse
    from app.db import SessionLocal
    ap = argparse.ArgumentParser(description="Umfeld-Medien aus umfeld_media.json anlegen")
    ap.add_argument("--apply", action="store_true", help="wirklich schreiben (ohne: Trockenlauf)")
    ap.add_argument("--overwrite-notes", action="store_true", help="vorhandene Notizen ersetzen")
    ap.add_argument("--shorten", action="store_true",
                    help="bereits gespeicherte Umfeld-Texte auf Anriss-Laenge kuerzen (NICHT umkehrbar)")
    a = ap.parse_args()
    logging.basicConfig(level=logging.INFO)
    with SessionLocal() as db:
        for line in seed(db, load_entries(), apply=a.apply, overwrite_notes=a.overwrite_notes, shorten=a.shorten):
            print(line)
    if not a.apply:
        print("\nTrockenlauf. Mit --apply schreiben.")
