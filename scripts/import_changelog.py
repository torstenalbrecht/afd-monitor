"""Importiert den Changelog in die Datenbank.

Ausfuehren mit:
  docker compose run --rm app python3 scripts/import_changelog.py
"""
import sys
from pathlib import Path
from datetime import date

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.db import SessionLocal
from app.models import ChangelogEntry

ENTRIES = [
    # version, release_date, title, description, category
    # ── v0.9.0 ──────────────────────────────────────────────────────────────
    ("0.9.0", "2026-09-25",
     "Archiv-Funktion",
     "Screenshots von Posts via Playwright, Wayback-Machine-Einreichung, Löschungserkennung. Gelöschte Posts werden dauerhaft unter /archiv dokumentiert.",
     "neu"),
    ("0.9.0", "2026-09-25",
     "Desinformations-Tracking",
     "Automatische Sammlung von Faktenchecks (Correctiv, Tagesschau Faktenfinder, Belltower, Mimikama) via RSS. Keyword-Matching verknüpft Faktenchecks mit gesammelten AfD-Posts.",
     "neu"),
    ("0.9.0", "2026-09-25",
     "Bundestag-Vergleich",
     "Für jede Person unter /persons/{slug}/vergleich: Gegenüberstellung von Plenar-Aktivitäten und Social-Media-Posts der letzten 30 Tage.",
     "neu"),
    ("0.9.0", "2026-09-25",
     "RSS-Feeds",
     "Öffentlich abonnierbare Feeds: /feed/presseschau.rss, /feed/viral-alerts.rss, /feed/bundestag.rss — auch nach Bundesland filterbar.",
     "neu"),
    ("0.9.0", "2026-09-25",
     "Öffentliche JSON-API",
     "REST-API unter /api/v1/: Zusammenfassungen, Posts, Viral-Alerts, Bundestag-Aktivitäten und Personen-Vergleich als JSON.",
     "neu"),
    ("0.9.0", "2026-09-25",
     "Bundestag-Seite",
     "Plenarprotokolle und Drucksachen der AfD-Fraktion direkt aus der DIP-API des Deutschen Bundestages unter /bundestag.",
     "neu"),
    ("0.9.0", "2026-09-25",
     "TikTok-Integration",
     "TikTok-Feeds via RSS-Bridge einbindbar. Handles unter /admin/persons eintragbar, Feed wird automatisch angelegt.",
     "neu"),
    ("0.9.0", "2026-09-25",
     "Social Draft",
     "Tägliche Presseschau als bearbeitbarer Entwurf für Mastodon, Bluesky, X und Instagram unter /admin/social-draft.",
     "neu"),
    ("0.9.0", "2026-09-25",
     "Tor Hidden Service",
     "Anonymer Zugang via .onion-Adresse — im Footer und auf der Datenschutzseite verlinkt.",
     "neu"),
    ("0.9.0", "2026-09-25",
     "KI-Kennzeichnung (EU AI Act Art. 50)",
     "Alle KI-generierten Inhalte sind gekennzeichnet: Zusammenfassungen, Footer, Social Posts und Datenschutzseite.",
     "verbesserung"),
    ("0.9.0", "2026-09-25",
     "Markdown-Rendering",
     "Presseschauen werden korrekt als formatierter Text dargestellt (marked.js).",
     "verbesserung"),
    ("0.9.0", "2026-09-25",
     "Security: Rate-Limiting",
     "Rate-Limiting auf alle Routen ausgeweitet. Brute-Force-Schutz für /admin/login (5 req/min). HSTS, COOP/CORP-Header ergänzt.",
     "verbesserung"),
    ("0.9.0", "2026-09-25",
     "DSGVO-konforme Logs",
     "Scanner-Requests und Suchanfragen werden nicht geloggt. Cloudflare entfernt echte IPs vor dem Server.",
     "verbesserung"),
    ("0.9.0", "2026-09-25",
     "Fix: Bluesky-Posts",
     "Posts wurden nicht gesendet wenn Screenshot fehlschlug. Posts werden jetzt immer abgeschickt, Screenshot ist optional.",
     "fix"),
    ("0.9.0", "2026-09-25",
     "Fix: DIP-API Cursor",
     "cursor=0 gibt 400 zurück — erster Request wird jetzt ohne cursor-Parameter gesendet. fundstelle.urheber als Liste korrekt verarbeitet.",
     "fix"),

    # ── v0.8.0 ──────────────────────────────────────────────────────────────
    ("0.8.0", "2026-09-18",
     "YouTube-Collector",
     "Öffentliche YouTube-Kanäle von AfD-Politikern werden gesammelt. @Handles werden automatisch zu Channel-IDs aufgelöst.",
     "neu"),
    ("0.8.0", "2026-09-18",
     "Koordinationserkennung",
     "Automatische Erkennung wenn mehrere Kanäle denselben Text gleichzeitig verbreiten. Koordinierte Kampagnen werden unter /coordination dokumentiert.",
     "neu"),
    ("0.8.0", "2026-09-18",
     "Personen-Tracker",
     "Profile von AfD-Politikern mit Kanal-Verlinkung unter /persons und /persons/{slug}.",
     "neu"),
    ("0.8.0", "2026-09-18",
     "Volltext-Suche",
     "Alle Posts durchsuchbar unter /search mit GIN-Index auf PostgreSQL und CSV-Export.",
     "neu"),
    ("0.8.0", "2026-09-18",
     "Landtag- und Presse-Collector",
     "RSS-Feeds der Landtage (BY, SN, TH, NW, BE, BB) und Direktfeeds von Tagesschau, Correctiv, Belltower, Netzpolitik, Zeit.",
     "neu"),

    # ── v0.7.0 ──────────────────────────────────────────────────────────────
    ("0.7.0", "2026-09-16",
     "Programm-Tracker",
     "Erkennt automatisch Änderungen an AfD-Wahlprogrammen und Positionspapieren. Stille Überarbeitungen werden dokumentiert.",
     "neu"),
    ("0.7.0", "2026-09-16",
     "Viral-Alert",
     "Automatische Benachrichtigung wenn Posts ungewöhnlich hohe Reichweite erzielen. Reaction-Snapshots alle 3 Stunden.",
     "neu"),

    # ── v0.6.0 ──────────────────────────────────────────────────────────────
    ("0.6.0", "2026-09-14",
     "Trends und Kandidaten",
     "Charts zu Post-Volumen und Engagement über Zeit unter /trends. Kandidatenverwaltung unter /candidates.",
     "neu"),
    ("0.6.0", "2026-09-14",
     "Sitemap und robots.txt",
     "Automatisch generierte Sitemap unter /sitemap.xml für Suchmaschinen.",
     "neu"),

    # ── v0.5.0 ──────────────────────────────────────────────────────────────
    ("0.5.0", "2026-09-12",
     "Anthropic Batch API",
     "Tages-Zusammenfassungen mit Claude Haiku über die Batch API — kostengünstig und asynchron.",
     "neu"),
    ("0.5.0", "2026-09-12",
     "Ollama-Integration",
     "Triage, Reactions und Link-Follower laufen lokal mit Ollama (llama3.2:3b, qwen2.5:7b).",
     "neu"),
    ("0.5.0", "2026-09-12",
     "SigNoz Monitoring",
     "OpenTelemetry Collector auf dev02, Dashboard, nftables-Konfiguration für beide Server.",
     "neu"),
    ("0.5.0", "2026-09-12",
     "RSS-Bridge für TikTok",
     "TikTok- und Facebook-Feeds über selbst gehostete RSS-Bridge auf dem Monitoring-Server (10.0.0.2:3007).",
     "neu"),

    # ── v0.4.0 ──────────────────────────────────────────────────────────────
    ("0.4.0", "2026-09-10",
     "Admin-Bereich",
     "Kanalverwaltung, Kandidaten und Programme im passwortgeschützten Admin-Bereich. CSRF-Schutz, Rate-Limiting.",
     "neu"),
    ("0.4.0", "2026-09-10",
     "Security-Middleware",
     "AdminProtectionMiddleware (CF-JWT), SecurityHeadersMiddleware (CSP, HSTS, X-Frame), DSGVO-Log-Filter.",
     "neu"),
    ("0.4.0", "2026-09-10",
     "Backup-System",
     "Automatisches age-verschlüsseltes Backup zu pCloud. LOCAL_KEEP=3 verhindert Disk-Vollaufen.",
     "neu"),

    # ── v0.3.0 ──────────────────────────────────────────────────────────────
    ("0.3.0", "2026-09-01",
     "Telegram- und RSS-Collector",
     "Sammlung öffentlicher Telegram-Kanäle (Telethon), Nitter-Feeds und Google News.",
     "neu"),
    ("0.3.0", "2026-09-01",
     "Choropleth-Karte",
     "Interaktive Deutschlandkarte mit D3.js und TopoJSON. Bundesland-Einfärbung nach Post-Anzahl (sqrt-Skala).",
     "neu"),
    ("0.3.0", "2026-09-01",
     "Tages-Zusammenfassungen",
     "KI-gestützte tägliche Presseschauen nach Bundesland unter /summaries/{datum}.",
     "neu"),

    # ── v0.1.0 ──────────────────────────────────────────────────────────────
    ("0.1.0", "2026-09-01",
     "Projektstart",
     "FastAPI-Gerüst, PostgreSQL, Redis, Docker Compose, Alembic-Migrationen. Cloudflare Tunnel als Ingress, Tor Hidden Service. Deployment auf Hetzner dev02.",
     "neu"),
]

if __name__ == "__main__":
    db = SessionLocal()
    try:
        # Bestehende Einträge löschen und neu anlegen
        existing = db.query(ChangelogEntry).count()
        if existing > 0:
            print(f"Warnung: {existing} bestehende Einträge vorhanden.")
            antwort = input("Alle löschen und neu anlegen? (ja/nein): ").strip()
            if antwort != "ja":
                print("Abgebrochen.")
                sys.exit(0)
            db.query(ChangelogEntry).delete()
            db.commit()

        for version, release_date, title, description, category in ENTRIES:
            entry = ChangelogEntry(
                version=version,
                release_date=date.fromisoformat(release_date),
                title=title,
                description=description,
                category=category,
            )
            db.add(entry)

        db.commit()
        print(f"✅ {len(ENTRIES)} Changelog-Einträge importiert")
    except Exception as e:
        db.rollback()
        print(f"❌ Fehler: {e}")
    finally:
        db.close()
