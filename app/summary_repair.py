"""Fehlerhafte Presseschau loeschen, damit ihre Beitraege neu zusammengefasst werden koennen.

    python -m app.summary_repair --list [--days 10]       # nur anzeigen, nichts aendern
    python -m app.summary_repair --from-date 2026-09-24 --date 2026-10-04 --regenerate   # Zeitraum, nur Bund
    python -m app.summary_repair --date 2026-10-04 [--all | --bundesland BY] [--dry-run] [--regenerate]

Loescht die Zusammenfassung (und ihre Beitragsverknuepfungen) des Tages. Ohne --all/--bundesland nur die bundesweite;
mit --all zusaetzlich alle Bundeslaender-Zusammenfassungen dieses Tages (und --regenerate erzeugt genau diese neu). Die Beitraege selbst bleiben erhalten.
Mit --regenerate wird danach sofort neu erzeugt (verpasste Tage bis SUMMARY_CATCHUP_DAYS werden nachgeholt).
"""
import argparse
import logging
from datetime import date

from sqlalchemy import delete, select

from app.db import SessionLocal
from app.models import DailySummary, SummaryItem

logger = logging.getLogger(__name__)


def _day_cond(day: date, from_day: date = None):
    return DailySummary.summary_date == day if from_day is None else DailySummary.summary_date.between(from_day, day)


def scopes_for(db, day: date, from_day: date = None) -> list:
    """Alle Bereiche (None = Bund, sonst Kuerzel) mit einer Zusammenfassung an diesem Tag (bzw. in diesem Zeitraum)."""
    return sorted(set(db.scalars(select(DailySummary.bundesland).where(_day_cond(day, from_day)).execution_options(entwuerfe=True))),
                  key=lambda x: (x is not None, x or ""))


def delete_summary(db, day: date, bundesland=None, all_scopes: bool = False, from_day: date = None) -> int:
    cond = _day_cond(day, from_day)
    if not all_scopes:
        cond = cond & (DailySummary.bundesland.is_(None) if bundesland is None else DailySummary.bundesland == bundesland)
    ids = list(db.scalars(select(DailySummary.id).where(cond).execution_options(entwuerfe=True)))
    if not ids:
        return 0
    db.execute(delete(SummaryItem).where(SummaryItem.summary_id.in_(ids)))
    db.execute(delete(DailySummary).where(DailySummary.id.in_(ids)))
    db.commit()
    return len(ids)


def list_summaries(db, days: int = 10) -> list:
    """Zeilen (Datum, Bereich, Anzahl, erzeugt, aeltester/neuester Beitrag) der letzten Tage."""
    from datetime import datetime, timedelta, timezone
    from sqlalchemy import func
    since = (datetime.now(timezone.utc) - timedelta(days=days)).date()
    from app.models import Post
    q = (select(DailySummary.summary_date, DailySummary.bundesland, DailySummary.post_count,
                DailySummary.generated_at, func.min(Post.published_at), func.max(Post.published_at))
         .join(SummaryItem, SummaryItem.summary_id == DailySummary.id, isouter=True)
         .join(Post, Post.id == SummaryItem.post_id, isouter=True)
         .where(DailySummary.summary_date >= since)
         .group_by(DailySummary.id)
         .order_by(DailySummary.summary_date.desc(), DailySummary.bundesland.asc().nulls_first()))
    return list(db.execute(q.execution_options(entwuerfe=True)))


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--date", help="Datum der Presseschau, YYYY-MM-DD")
    ap.add_argument("--list", action="store_true", help="vorhandene Zusammenfassungen anzeigen")
    ap.add_argument("--days", type=int, default=10)
    ap.add_argument("--from-date", help="Zeitraum: loescht alle Tage von hier bis --date (YYYY-MM-DD)")
    ap.add_argument("--bundesland", default=None)
    ap.add_argument("--all", action="store_true", help="alle Bereiche (Bund und Laender) dieses Tages")
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--regenerate", action="store_true")
    a = ap.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    db = SessionLocal()
    try:
        if a.list:
            for d, bl, n, gen, mn, mx in list_summaries(db, a.days):
                print(f"{d} {bl or 'Bund':5} {n:3} Beitraege  erzeugt {gen:%Y-%m-%d %H:%M}  "
                      f"Beitraege von {mn:%m-%d %H:%M} bis {mx:%m-%d %H:%M}" if mn else
                      f"{d} {bl or 'Bund':5} {n:3} Beitraege  erzeugt {gen:%Y-%m-%d %H:%M}  (ohne Verknuepfung)")
            return 0
        if not a.date:
            ap.error("--date oder --list angeben")
        day = date.fromisoformat(a.date)
        from_day = date.fromisoformat(a.from_date) if a.from_date else None
        scopes = scopes_for(db, day, from_day) if a.all else [a.bundesland]
        if a.dry_run:
            rows = list(db.execute(select(DailySummary.bundesland, DailySummary.post_count)
                                   .where(_day_cond(day, from_day)).execution_options(entwuerfe=True)))
            rows = [r for r in rows if a.all or r[0] == a.bundesland]
            print(f"[dry-run] wuerde {len(rows)} Zusammenfassung(en) loeschen: {[(b or 'Bund', n) for b, n in rows]}")
            return 0
        n = delete_summary(db, day, a.bundesland, all_scopes=a.all, from_day=from_day)
        print(f"{n} Zusammenfassung(en) geloescht.")
        if a.regenerate:
            from app.pipeline.summarize import generate_daily_summaries
            created = generate_daily_summaries(db, bundeslaender=scopes)
            print(f"{len(created)} Zusammenfassung(en) neu erstellt: "
                  f"{sorted(str(s.summary_date) for s in created)}")
    finally:
        db.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
