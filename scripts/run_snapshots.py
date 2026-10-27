"""Reaction-Snapshots und Viral-Alert-Check manuell anstoessen."""
import logging
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.db import SessionLocal
from app.pipeline.reactions import check_viral_alerts, process_snapshots

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
logger = logging.getLogger(__name__)

if __name__ == "__main__":
    db = SessionLocal()
    try:
        snaps = process_snapshots(db)
        alerts = check_viral_alerts(db)
    finally:
        db.close()
    logger.info("Fertig: %d Snapshots, %d neue Alerts", snaps, alerts)
