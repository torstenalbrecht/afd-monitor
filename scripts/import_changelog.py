"""Importiert den Changelog in die Datenbank.

Ausfuehren mit:
  docker compose run --rm app python3 scripts/import_changelog.py          # nur fehlende Eintraege ergaenzen
  docker compose run --rm -it app python3 scripts/import_changelog.py --reset   # alles loeschen und neu anlegen

Ohne --reset bleiben Eintraege, die im Admin-Bereich (/admin/changelog) angelegt wurden, erhalten.
Ein Eintrag gilt als vorhanden, wenn Version und Titel uebereinstimmen.
"""
import sys
from pathlib import Path
from datetime import date

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.db import SessionLocal
from app.models import ChangelogEntry

ENTRIES = [
    # version, release_date, title, description, category
    # ── v0.15.0 ─────────────────────────────────────────────────────────────
    ("0.15.0", "2026-11-11",
     "Übersichtlichere Startseite",
     "Die Startseite ist neu sortiert: Die aktuelle Presseschau steht ganz oben, daneben die Themen des Tages. Darunter folgen die Karte, die letzten fünf Tagesauswertungen mit Bundesland-Auswahl und die neuesten Faktenchecks, am Ende Newsletter und anonymer Hinweis. Auf dem Handy steht alles in einer Spalte, die Details zu einem Bundesland öffnen sich als Fläche von unten.",
     "verbesserung"),
    ("0.15.0", "2026-11-11",
     "Kürzere Navigation",
     "Statt neun Menüpunkten gibt es vier Bereiche (Lagebild, Akteure & Parlament, Einordnung, Über) und den Newsletter. Auf dem Handy bleibt die Kopfzeile stehen, die Bereiche klappen einzeln auf, „Hinweis geben“ und „Newsletter“ stehen als Knöpfe ganz oben im Menü. Die Demo-Termine liegen jetzt unter „Über“.",
     "verbesserung"),
    ("0.15.0", "2026-11-11",
     "Aussagekräftigere Themen",
     "„Themen heute“ blendet Wörter aus, die fast jeder Beitrag trägt oder die nur die Quelle bezeichnen (zum Beispiel AfD, Presse, Medien, Bundestag, Landtag und die Namen der Bundesländer). So stehen die eigentlichen Themen oben. Gespeichert bleiben alle Stichworte.",
     "verbesserung"),
    ("0.15.0", "2026-11-11",
     "Einheitliche Zahlen",
     "Die Presseschau auf der Startseite nennt dieselbe Beitragszahl wie die Liste der Tagesauswertungen. Oben steht klar beschriftet die Zahl der Posts der letzten 24 Stunden.",
     "fix"),
    ("0.15.0", "2026-11-11",
     "Kanalliste räumt sich selbst auf",
     "Kanäle, die seit 14 Tagen still, verstummt oder deaktiviert sind, werden aus der Beobachtung genommen. Ihre bereits gesammelten Beiträge bleiben im Archiv und in allen Auswertungen erhalten.",
     "verbesserung"),
    ("0.15.0", "2026-11-11",
     "Telegram und RSS wieder pünktlich",
     "Bei sehr vielen neuen Beiträgen auf einmal brach das Speichern ab, Telegram und RSS hingen dadurch bis zu einem Tag hinterher. Neue Beiträge werden jetzt in Paketen gespeichert.",
     "fix"),

    # ── v0.14.0 ───────────────────────────────────────────────────────────────────────
    ("0.14.0", "2026-11-09",
     "Seite Unterstützen",
     "Unter /unterstuetzen: Quellen vorschlagen, Fehler melden und mitentwickeln, den Monitor verbreiten oder den Betrieb mit einer Spende sichern.",
     "neu"),

    # ── v0.13.0 ─────────────────────────────────────────────────────────────
    ("0.13.0", "2026-11-06",
     "Presseschau mit Überblick über alle Beiträge",
     "Die tägliche Presseschau bekommt Zahlen zum ganzen Tag (Quellen, aktivste Kanäle, Stichworte, Bundesländer, Kampagnen) und bis zu 300 statt 80 Texte im Wortlaut. Auffällige Beiträge und Kampagnen kommen zuerst, wortgleiche Texte zählen nur einmal. Über jeder Presseschau steht jetzt, wie viele Beiträge es insgesamt waren und wie viele davon im Wortlaut ausgewertet wurden. Erklärt unter /methodik#presseschau.",
     "verbesserung"),
    ("0.13.0", "2026-11-06",
     "Neue Navigation",
     "Neues Menü „Über AfD-Monitor“ mit Methodik, Presse, Kontakt, Quellcode, Changelog, Unterstützen und „Folge uns“ (Mastodon, Instagram, Bluesky, X). „In eigener Sache“ und Newsletter direkt im Header, der Footer enthält nur noch Impressum, Datenschutz und Tor.",
     "verbesserung"),

    ("0.13.0", "2026-11-06",
     "Weniger Faktencheck-Quellen",
     "dpa, AFP, BR24 und GADMO werden nicht mehr abgerufen. Faktenchecks kommen weiter von CORRECTIV, tagesschau Faktenfinder, ZDFheute, Deutscher Welle, Mimikama, Volksverpetzer und Belltower.News.",
     "verbesserung"),

    # ── v0.12.0 ─────────────────────────────────────────────────────────────
    ("0.12.0", "2026-11-05",
     "Newsletter",
     "Tagesbericht (jeden Morgen) und/oder Wochenbericht (montags) per E-Mail unter /newsletter. Double-Opt-in, Versand über den eigenen Mailserver, keine IP-Speicherung, kein Öffnungs- oder Klick-Tracking, Abmelden mit einem Klick.",
     "neu"),
    ("0.12.0", "2026-11-05",
     "Wochenbericht",
     "Jeden Montag ein Wochenbericht im Blog mit den Zahlen der Vorwoche: Beiträge, Themen, Kampagnen, Parlamente und Faktenchecks. Ohne KI-Text, direkt aus der Datenbank.",
     "neu"),
    ("0.12.0", "2026-11-05",
     "Seiten für Bundesländer und Themen",
     "Eigene Seiten für alle 16 Bundesländer (/bundesland) und für häufige Themen (/thema) mit Verlauf, aktivsten Kanälen und neuesten Beiträgen.",
     "neu"),
    ("0.12.0", "2026-11-05",
     "Presseseite und Vorschaubilder",
     "Informationen für Redaktionen unter /presse. Beim Teilen von Blogbeiträgen, Presseschauen, Bundesland-, Themen- und Statistikseiten erscheinen automatisch erzeugte Vorschaubilder.",
     "neu"),
    ("0.12.0", "2026-11-05",
     "Hinweis „Unabhängiges Projekt“",
     "Jede Seite stellt klar, dass der AfD-Monitor nicht von der AfD betrieben wird und in keiner Verbindung zur Partei steht.",
     "verbesserung"),

    # ── v0.11.0 ─────────────────────────────────────────────────────────────
    ("0.11.0", "2026-10-30",
     "Blog unter afd-monitor.de/blog",
     "Eigener Blog mit Tagesberichten aus den Daten des Monitors, Einordnungen und redaktionell geprüfter Satire. Mit RSS-Feed unter /blog/feed.xml.",
     "neu"),
    ("0.11.0", "2026-10-30",
     "Öffentliche Statistik",
     "Unter /statistik: Beiträge im Zeitverlauf, Verteilung auf Quellen, Regionen und Themen, Parlamentsaktivität und Faktenchecks.",
     "neu"),
    ("0.11.0", "2026-10-30",
     "Schnellere Vorprüfung neuer Beiträge",
     "Die Vorprüfung läuft in Paketen mit Zeitbudget und konzentriert sich auf die letzten 48 Stunden. Kommt der lokale Server nicht hinterher, übernimmt Claude (Anthropic) einen pro Tag begrenzten Teil. Die Bewertung von Antworten bleibt immer lokal.",
     "verbesserung"),

    # ── v0.10.0 ─────────────────────────────────────────────────────────────
    ("0.10.0", "2026-10-27",
     "Quellcode öffentlich",
     "Der Quellcode des AfD-Monitors ist unter der Lizenz AGPL-3.0 öffentlich. Kanallisten, Zugangsdaten und Sitzungsdaten bleiben privat; jeder Export wird automatisch auf Geheimnisse geprüft.",
     "neu"),
    ("0.10.0", "2026-10-27",
     "Methodik-Seite",
     "Unter /methodik ist beschrieben, welche Quellen ausgewertet werden, wie Kanäle ausgewählt werden, wie Kampagnen erkannt werden, wo KI zum Einsatz kommt und wo die Grenzen der Methode liegen.",
     "neu"),
    ("0.10.0", "2026-10-27",
     "Sicherheit",
     "Härtung des Admin-Bereichs (Sitzungen, Schutz vor Fremdanfragen, Begrenzung von Anmeldeversuchen), Schutz beim Abrufen verlinkter Seiten und strengere Bereinigung KI-erzeugter Texte.",
     "verbesserung"),
    ("0.10.0", "2026-10-27",
     "Stabilere Datensammlung",
     "Nicht erreichbare RSS-Server bremsen den Abruf nicht mehr aus, Telegram-Kanäle mit geänderter Kennung werden neu aufgelöst, sehr lange Links brechen die Auswertung nicht mehr ab, und hängende Hintergrundjobs blockieren das lokale Sprachmodell nicht mehr.",
     "fix"),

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

def import_entries(db, reset: bool = False) -> int:
    if reset:
        db.query(ChangelogEntry).delete()
        db.commit()
    have = {(e.version, e.title) for e in db.query(ChangelogEntry)}
    added = 0
    for version, release_date, title, description, category in ENTRIES:
        if (version, title) in have:
            continue
        db.add(ChangelogEntry(version=version, release_date=date.fromisoformat(release_date),
                              title=title, description=description, category=category))
        added += 1
    db.commit()
    return added


if __name__ == "__main__":
    reset = "--reset" in sys.argv
    db = SessionLocal()
    try:
        if reset:
            existing = db.query(ChangelogEntry).count()
            if existing and input(f"{existing} Einträge löschen und neu anlegen? (ja/nein): ").strip() != "ja":
                print("Abgebrochen.")
                sys.exit(0)
        n = import_entries(db, reset)
        print(f"✅ {n} Changelog-Einträge importiert ({len(ENTRIES) - n} schon vorhanden)")
    except Exception as e:
        db.rollback()
        print(f"❌ Fehler: {e}")
    finally:
        db.close()
