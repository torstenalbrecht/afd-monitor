"""Podcast zum Wochenbericht in app/main.py einhaengen: Router (app/podcast.py), Menue-Schalter, robots.txt.

    python scripts/patch_podcast.py           # im Repo-Wurzelverzeichnis

Laeuft nur, wenn alle Stellen exakt passen (sonst bleibt alles unveraendert). Ein zweiter Lauf meldet "schon erledigt".
"""
import sys
from pathlib import Path

MAIN = Path(__file__).resolve().parent.parent / "app" / "main.py"

SCHRITTE = [
    ('templates.env.globals["newsletter_on"] = _newsletter_on\n',
     'templates.env.globals["newsletter_on"] = _newsletter_on\n\n\n'
     'def _podcast_on() -> bool:\n'
     '    from app import podcast\n'
     '    return podcast.enabled()\n\n\n'
     'templates.env.globals["podcast_on"] = _podcast_on\n',
     'templates.env.globals["podcast_on"]'),
    ('        "Allow: /material\\n"\n',
     '        "Allow: /material\\n"\n        "Allow: /podcast\\n"\n',
     '"Allow: /podcast\\n"'),
    ('from app import material as _material  # noqa: E402\napp.include_router(_material.init(templates))\n',
     'from app import material as _material  # noqa: E402\napp.include_router(_material.init(templates))\n'
     'from app import podcast as _podcast  # noqa: E402\napp.include_router(_podcast.init(templates))\n',
     'app.include_router(_podcast.init(templates))'),
]


def plan(src: str) -> str:
    for alt, neu, marker in SCHRITTE:
        if marker in src:
            continue
        assert src.count(alt) == 1, f"Stelle nicht eindeutig gefunden: {alt.strip()[:70]}"
        src = src.replace(alt, neu)
    return src


def main() -> int:
    src = MAIN.read_text(encoding="utf-8")
    neu = plan(src)
    if neu == src:
        print("schon erledigt")
        return 0
    compile(neu, str(MAIN), "exec")
    MAIN.write_text(neu, encoding="utf-8")
    print("app/main.py angepasst")
    return 0


if __name__ == "__main__":
    sys.exit(main())
