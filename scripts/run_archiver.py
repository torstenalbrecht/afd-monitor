"""Archiv-Pipeline: Screenshots, archive.org, erneute Versuche, Loeschungserkennung.

    docker compose run --rm app python3 scripts/run_archiver.py
    docker compose run --rm app python3 scripts/run_archiver.py --status   # nur Zahlen anzeigen

Mengen und Zeitbudget (.env, optional): ARCHIVE_LIMIT=120, ARCHIVE_RETRY_LIMIT=150, ARCHIVE_CHECK_LIMIT=200,
ARCHIVE_MAX_MINUTES=45 (Job laeuft stuendlich mit 55 Minuten Timeout, deploy/jobs.conf),
ARCHIVE_SOURCES=telegram,rss,tiktok,youtube,x,twitter (nur diese Quellen werden archiviert).
"""
import logging, os, sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from sqlalchemy import text

from app.db import SessionLocal
from app.pipeline.archiver import Budget, Wayback, archive_sources, archive_new_posts, check_deleted_posts, resolve_jobs, retry_wayback

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
logger = logging.getLogger(__name__)


def env_int(name: str, default: int) -> int:
    try:
        return int(os.getenv(name, default))
    except ValueError:
        return default


STATUS_SQL = """
SELECT
  (SELECT count(*) FROM posts p LEFT JOIN post_archives pa ON pa.post_id = p.id
    WHERE p.url IS NOT NULL AND NOT p.is_filtered_out AND pa.id IS NULL AND p.source = ANY(:src)
      AND p.published_at >= now() - interval '30 days')                              AS offen_30_tage,
  (SELECT count(*) FROM posts p WHERE p.url IS NOT NULL AND NOT p.is_filtered_out AND p.source = ANY(:src)
      AND p.published_at >= now() - interval '1 day')                                AS neu_24h,
  (SELECT count(*) FROM post_archives pa JOIN posts p ON p.id = pa.post_id
    WHERE pa.archive_org_url IS NULL AND pa.wayback_attempts < 5 AND pa.wayback_job IS NULL
      AND p.source = ANY(:src))                                                      AS archive_org_offen,
  (SELECT count(*) FROM post_archives WHERE wayback_job IS NOT NULL)                 AS archive_org_in_arbeit,
  (SELECT count(*) FROM post_archives WHERE archive_org_url LIKE 'https://web.archive.org/web/%') AS archive_org_fertig,
  (SELECT count(*) FROM post_archives pa JOIN posts p ON p.id = pa.post_id
    WHERE pa.archive_org_url IS NULL AND pa.wayback_attempts >= 5 AND p.source = ANY(:src)) AS archive_org_aufgegeben,
  (SELECT count(*) FROM post_archives pa JOIN posts p ON p.id = pa.post_id
    WHERE pa.archive_org_url IS NULL AND NOT (p.source = ANY(:src)))                 AS ohne_link_andere_quellen,
  (SELECT count(*) FROM post_archives WHERE is_deleted)                              AS geloescht,
  (SELECT count(*) FROM post_archives WHERE NOT is_deleted AND checked_at IS NULL)   AS nie_geprueft
"""

if __name__ == "__main__":
    db = SessionLocal()
    try:
        if "--status" in sys.argv:
            row = db.execute(text(STATUS_SQL), {"src": archive_sources()}).mappings().first()
            print(f"{'quellen':24} {', '.join(archive_sources())}")
            for k, v in row.items():
                print(f"{k:24} {v}")
            sys.exit(0)
        budget = Budget(env_int("ARCHIVE_MAX_MINUTES", 45))
        wb = Wayback()                                   # eine Bremse fuer den ganzen Lauf
        logger.info("=== archive.org: fertige Auftraege abholen ===")
        resolve_jobs(db, budget=budget)
        logger.info("=== Archivierung ===")
        n1 = archive_new_posts(db, limit=env_int("ARCHIVE_LIMIT", 120), budget=budget, wb=wb)
        logger.info("=== archive.org: erneute Versuche ===")
        n2 = retry_wayback(db, limit=env_int("ARCHIVE_RETRY_LIMIT", 150), budget=budget, wb=wb)
        logger.info("=== Loeschpruefung ===")
        n3 = check_deleted_posts(db, limit=env_int("ARCHIVE_CHECK_LIMIT", 200), budget=budget)
        logger.info("Fertig: %d archiviert, %d nachgeholt, %d als geloescht erkannt", n1, n2, n3)
    finally:
        db.close()
