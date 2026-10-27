"""Triage + Agent manuell anstoessen"""
import logging
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.agent.investigation_agent import investigate_pending
from app.agent.triage import triage_pending
from app.db import SessionLocal

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
logger = logging.getLogger(__name__)


def main():
    db = SessionLocal()
    try:
        r = triage_pending(db)
        count = investigate_pending(db)
    finally:
        db.close()
    logger.info("Triage: %d direkt, %d eskaliert. Agent: %d Posts.", r["resolved"], r["escalated"], count)


if __name__ == "__main__":
    main()
