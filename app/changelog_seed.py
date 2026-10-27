"""Changelog-Eintraege fuer die Neuerungen vom 30.09.2026 anlegen.

    python -m app.changelog_seed [--dry-run] [--version 0.10.0]

Die Version wird aus dem hoechsten vorhandenen Eintrag abgeleitet (naechste Nebenversion),
sofern --version nicht gesetzt ist. Bereits vorhandene Titel werden uebersprungen (idempotent).
"""
import argparse
import re
from datetime import date

RELEASE_DATE = date(2026, 9, 30)

# (Kategorie, Titel, Beschreibung) -- Kategorien wie im Admin: neu | verbesserung | fix
ENTRIES = [
    ("neu", "Widerstand: Demonstrationen gegen die AfD",
     "Neuer Bereich mit Karte und Terminliste für Demonstrationen und Kundgebungen. Ein Klick auf eine Stadt "
     "oder ein Bundesland zeigt die Termine. Termine lassen sich über ein Formular einreichen; jeder Eintrag wird "
     "vor der Veröffentlichung geprüft. Es werden keine personenbezogenen Daten der Einreichenden gespeichert."),
    ("neu", "Startseite mit Umschalter Monitor / Widerstand",
     "Die Karte auf der Startseite lässt sich zwischen der AfD-Aktivität (Monitor) und den Demo-Terminen "
     "(Widerstand) umschalten. Der Link /#widerstand öffnet direkt die Termin-Ansicht."),
    ("neu", "Kacheln „Heute im Überblick“",
     "Unter der Karte zeigen vier Kacheln das Wichtigste des Tages: die aktuelle Tagesauswertung, die Zahl der "
     "Posts der letzten 24 Stunden mit den häufigsten Stichworten, neue Faktenchecks und die nächsten Demos."),
    ("neu", "Bundesländer auf der Karte anklicken",
     "Ein Klick auf ein Bundesland hebt es auf der Karte hervor und zeigt die aktivsten Kanäle des Landes "
     "mit Anzahl der Beiträge. Ein zweiter Klick hebt die Auswahl wieder auf."),
    ("neu", "Automatische Quellen-Vorschläge",
     "Neue öffentliche Kanäle von Amtsträgern und Gliederungen werden aus öffentlichen Verzeichnissen, "
     "Webseiten und häufig verlinkten Kanälen vorgeschlagen. Nichts wird automatisch überwacht: "
     "Jeder Vorschlag wird von Hand geprüft und freigegeben."),
    ("neu", "Import von Demo-Terminen aus öffentlichen Terminlisten",
     "Termine aus öffentlichen Listen werden übernommen (nur Datum, Uhrzeit, Ort und Motto) und verlinken "
     "die Quelle. Sie erscheinen erst nach Prüfung auf der Karte."),
    ("neu", "Stadtseiten und Kalender-Abo für Demo-Termine",
     "Jede Stadt mit Terminen hat eine eigene Seite (z. B. /widerstand/dresden) mit allen kommenden "
     "Demonstrationen. Die Termine lassen sich als Kalender abonnieren (.ics) – für alle Städte oder pro Stadt."),
    ("neu", "Narrativ-Radar",
     "Neue Seite, die zeigt, welche Aussagen sich gerade über mehrere Kanäle verbreiten – nicht nur identische "
     "Texte, sondern ähnliche Erzählungen. Die Original-Posts stehen als Beleg dabei, dazu möglicherweise "
     "passende Faktenchecks. Die Gruppierung ist automatisch und kann danebenliegen."),
    ("verbesserung", "Zuverlässigere Datensammlung",
     "Ausfälle einzelner Quellen und verstummte Kanäle werden jetzt automatisch erkannt, damit Lücken in der "
     "Auswertung schneller auffallen."),
    ("verbesserung", "Reichweitenmessung ohne Tracking",
     "Wir zählen Seitenaufrufe selbst – ohne Cookies, ohne Skripte und ohne Speicherung von IP-Adressen. "
     "Gespeichert werden nur Tageszähler. „Do Not Track“ wird respektiert. Details in der Datenschutzerklärung."),
    ("verbesserung", "Umfeld-Medien gekennzeichnet",
     "Medien aus dem Umfeld der AfD, die keine Kanäle der Partei sind, werden als „Umfeld-Medium“ gekennzeichnet. "
     "Ihre Aussagen erscheinen in Zusammenfassungen und im Narrativ-Radar nicht als Position der Partei; "
     "gespeichert werden nur Anrisse."),
    ("neu", "Landtage",
     "Neue Seite „Landtage“ (Menü Parlament): Drucksachen, Anfragen und Mitteilungen aus den Landesparlamenten mit "
     "AfD-Bezug, filterbar nach Bundesland. Es werden alle offiziellen RSS-Angebote der Landtage genutzt."),
    ("verbesserung", "Neue Navigation",
     "Die Menüpunkte sind in fünf Bereiche gegliedert: Lagebild, Akteure, Parlament, Einordnung und Widerstand. "
     "Die Suche sitzt in der Kopfzeile, auf dem Handy gibt es ein aufklappbares Menü."),
    ("verbesserung", "Bessere Auffindbarkeit über Suchmaschinen",
     "Die Sitemap umfasst jetzt alle Bereiche, Personenseiten und Tagesauswertungen mit korrekten "
     "Änderungsdaten."),
]


def parse_version(v: str):
    m = re.match(r"\s*v?(\d+)\.(\d+)(?:\.(\d+))?", v or "")
    return (int(m.group(1)), int(m.group(2)), int(m.group(3) or 0)) if m else None


def next_version(existing: list) -> str:
    """Naechste Nebenversion nach der hoechsten vorhandenen (Fallback: 0.10.0)."""
    parsed = [p for p in (parse_version(v) for v in existing) if p]
    if not parsed:
        return "0.10.0"
    major, minor, _ = max(parsed)
    return f"{major}.{minor + 1}.0"


def seed(db, version: str = None, dry_run: bool = False) -> tuple:
    from sqlalchemy import select
    from app.models import ChangelogEntry
    existing_versions = list(db.scalars(select(ChangelogEntry.version)))
    existing_titles = {t.lower() for t in db.scalars(select(ChangelogEntry.title))}
    version = version or next_version(existing_versions)
    added = 0
    for cat, title, desc in ENTRIES:
        if title.lower() in existing_titles:
            continue
        added += 1
        if not dry_run:
            db.add(ChangelogEntry(version=version, release_date=RELEASE_DATE,
                                  title=title, description=desc, category=cat))
    if not dry_run:
        db.commit()
    return version, added


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--version", help="Version erzwingen, z. B. 0.10.0")
    args = ap.parse_args()
    from app.db import SessionLocal
    db = SessionLocal()
    try:
        version, added = seed(db, args.version, args.dry_run)
    finally:
        db.close()
    print(("[dry-run] " if args.dry_run else "") + f"Version v{version}: {added} neue Einträge, "
          f"{len(ENTRIES) - added} bereits vorhanden")


if __name__ == "__main__":
    main()
