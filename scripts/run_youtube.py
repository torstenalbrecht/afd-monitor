"""YouTube-Videos manuell sammeln."""
import logging, sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from app.db import SessionLocal
from app.collectors.youtube_collector import collect_all_channels
logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
if __name__ == "__main__":
    db = SessionLocal()
    try:
        n = collect_all_channels(db)
    finally:
        db.close()
    print(f"Fertig: {n} neue Videos")
