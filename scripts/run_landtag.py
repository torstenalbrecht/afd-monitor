import logging, sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from app.db import SessionLocal
from app.collectors.landtag_collector import collect_landtage
logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
if __name__ == "__main__":
    db = SessionLocal()
    try:
        n = collect_landtage(db, lookback_days=7)
        print(f"Fertig: {n} neue Landtags-Eintraege")
    finally:
        db.close()