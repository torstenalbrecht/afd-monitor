"""Koordinations-Erkennung manuell anstoßen."""
import logging, sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from app.db import SessionLocal
from app.pipeline.coordination import detect_coordination
logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
if __name__ == "__main__":
    db = SessionLocal()
    try:
        n = detect_coordination(db)
    finally:
        db.close()
    print(f"Fertig: {n} neue Cluster")
