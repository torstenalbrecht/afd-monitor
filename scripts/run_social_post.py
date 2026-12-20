"""Social-Post von Hand aus der Konsole (statt ueber /admin/redaktion/social).

Es gibt keinen Timer mehr: Gepostet wird nur, was du ausdruecklich mit --jetzt abschickst, und nur zu einer
veroeffentlichten bundesweiten Presseschau. Text und Bild wie im Admin-Vorschlag (app/social_post.py).

    python3 scripts/run_social_post.py                              # Status der letzten Tage
    python3 scripts/run_social_post.py --datum 2026-12-19           # Vorschlag anzeigen, nichts posten
    python3 scripts/run_social_post.py --datum 2026-12-19 --jetzt [--nur mastodon] [--ohne-bild]
"""
import argparse
import logging
import sys
from datetime import date
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from sqlalchemy import select                      # noqa: E402

from app import social_post as sp, social_state as social   # noqa: E402
from app.config import get_settings                # noqa: E402
from app.db import SessionLocal                    # noqa: E402
from app.models import DailySummary                # noqa: E402  (zeigt nur freigegebene Presseschauen)

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--datum", help="Tag der Presseschau, JJJJ-MM-TT")
    ap.add_argument("--jetzt", action="store_true", help="wirklich posten")
    ap.add_argument("--nur", choices=sorted(sp.POSTERS), help="nur auf dieser Plattform")
    ap.add_argument("--ohne-bild", action="store_true")
    a = ap.parse_args()
    settings = get_settings()
    on = [p for p, ok in social.configured(settings).items() if ok]
    db = SessionLocal()
    try:
        if not a.datum:
            for s in db.scalars(select(DailySummary).where(DailySummary.bundesland.is_(None))
                                .order_by(DailySummary.summary_date.desc()).limit(7)):
                st = social.load_state(db, s.summary_date)
                print(f"{s.summary_date}  gepostet: {', '.join(st) or '-'}")
            return 0
        day = date.fromisoformat(a.datum)
        s = db.scalars(select(DailySummary).where(DailySummary.summary_date == day,
                                                  DailySummary.bundesland.is_(None))).first()
        if not s:
            print(f"Keine veroeffentlichte bundesweite Presseschau fuer {day} -- erst unter /admin/redaktion freigeben.")
            return 1
        ziele = [a.nur] if a.nur else on
        texte = {p: sp.build_text(s, sp.LIMITS[p]) for p in ziele}
        for p, t in texte.items():
            print(f"\n--- {p} ({len(t)}/{sp.LIMITS[p]} Zeichen) ---\n{t}")
        if not a.jetzt:
            print("\nNichts gepostet (ohne --jetzt).")
            return 0
        bild, alt = (None, "") if a.ohne_bild else sp.make_card(db)
        for p, (ok, msg) in sp.post(db, day, texte, bild, alt, settings).items():
            print(f"{p}: {'OK' if ok else 'FEHLER'} {msg}")
    finally:
        db.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
