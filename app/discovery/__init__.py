"""Quellen-Discovery: findet neue oeffentliche Kanaele und legt sie als Kandidaten
in die bestehende Review-Warteschlange (/admin/candidates). Es wird nie automatisch
etwas ueberwacht -- ein Mensch gibt jeden Vorschlag frei.

Aufruf:  python -m app.discovery.run [--source wikidata|websites|mentions|all] [--dry-run]
"""
