"""Jahresbilanz-Grafik in app/main.py einhaengen (Admin: /admin/jahresbilanz) und im Admin-Menue verlinken.

    python scripts/patch_jahresbilanz.py           # im Repo-Wurzelverzeichnis

Laeuft nur, wenn alle Stellen exakt passen (sonst bleibt alles unveraendert). Ein zweiter Lauf meldet "schon erledigt".
"""
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DATEIEN = {
    ROOT / "app" / "main.py": [
        ('from app import material as _material  # noqa: E402\napp.include_router(_material.init(templates))\n',
         'from app import material as _material  # noqa: E402\napp.include_router(_material.init(templates))\n'
         'from app import jahresbilanz as _jahresbilanz  # noqa: E402\napp.include_router(_jahresbilanz.init(templates))\n',
         "_jahresbilanz.init(templates)"),
    ],
    ROOT / "app" / "templates" / "base.html": [
        ('    <a href="/admin/daten">&#128451; Daten</a>\n',
         '    <a href="/admin/daten">&#128451; Daten</a>\n    <a href="/admin/jahresbilanz">Jahresbilanz</a>\n',
         'href="/admin/jahresbilanz"'),
    ],
}


def plan(src: str, schritte) -> str:
    for alt, neu, marker in schritte:
        if marker in src:
            continue
        assert src.count(alt) == 1, f"Stelle nicht eindeutig gefunden: {alt.strip()[:70]}"
        src = src.replace(alt, neu)
    return src


def main() -> int:
    neu = {}
    for pfad, schritte in DATEIEN.items():
        src = pfad.read_text(encoding="utf-8")
        ergebnis = plan(src, schritte)
        if ergebnis != src:
            neu[pfad] = ergebnis
    if not neu:
        print("schon erledigt")
        return 0
    if ROOT / "app" / "main.py" in neu:
        compile(neu[ROOT / "app" / "main.py"], "app/main.py", "exec")
    for pfad, text in neu.items():
        pfad.write_text(text, encoding="utf-8")
        print(f"{pfad.relative_to(ROOT)} angepasst")
    return 0


if __name__ == "__main__":
    sys.exit(main())
