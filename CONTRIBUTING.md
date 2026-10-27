# Mitmachen

Danke für dein Interesse. Der AfD-Monitor wird von einer Person nebenbei betrieben. Beiträge sind willkommen, aber
nicht jeder Vorschlag kann umgesetzt werden.

## Was besonders hilft

- **Fehlerberichte** mit Schritten zum Nachvollziehen. Sicherheitslücken bitte nicht hier melden, sondern nach
  [SECURITY.md](SECURITY.md).
- **Neue öffentliche Datenquellen**, etwa ein weiteres Landtags-Portal, ein OParl-Endpunkt oder eine
  Faktencheck-Redaktion, möglichst mit Link zur Dokumentation der Schnittstelle.
- **Verbesserungen an den Erkennungen** (Koordination, Narrative, Faktencheck-Abgleich) mit einem Test, der zeigt,
  was vorher falsch lief.
- **Barrierefreiheit** und Darstellung auf kleinen Bildschirmen.

## Grundsätze für Beiträge

- **Nur öffentliche Quellen.** Keine Scraper für geschlossene Gruppen, keine Auswertung von Leaks, keine Daten über
  Privatpersonen. Siehe die [Methodik](https://afd-monitor.de/methodik).
- **Keine Kanallisten und keine Stichwortlisten** in Merge Requests. Die liegen bewusst außerhalb des Repos.
  Beispiele gehören in `*.example`-Dateien.
- **Keine Geheimnisse.** Vor jedem Commit `gitleaks git --staged` oder `make secrets` ausführen.
- **Tests:** `pytest -q` muss durchlaufen. Neue Funktionen bringen eigene Tests mit.
- Code und Kommentare sind deutsch, Bezeichner im Code meist englisch, wie im Bestand.

## Lokal starten

```
cp .env.example .env              # Werte eintragen
docker compose up -d db redis
docker compose run --rm app alembic upgrade head
docker compose up app
```

Mit `make test` laufen die Tests ohne Datenbank (SQLite im Speicher).

## Lizenz

Mit einem Beitrag stimmst du zu, dass er unter der [GNU AGPL-3.0](LICENSE) veröffentlicht wird.
