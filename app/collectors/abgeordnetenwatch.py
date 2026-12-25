"""abgeordnetenwatch.de (API v2, Daten unter CC0): Mandate, Abstimmungen und Nebeneinkuenfte der AfD.

    python -m app.collectors.abgeordnetenwatch [--sidejobs] [--dry-run]

Fair Use laut abgeordnetenwatch: hoechstens 30 Anfragen pro Minute, grosse Abfragen nachts (22-6 Uhr).
Deshalb wartet der Sammler zwischen zwei Anfragen 2,1 Sekunden und holt je Lauf nur eine begrenzte
Zahl neuer Abstimmungen (AW_MAX_POLLS_PER_RUN); der Rest folgt in den naechsten Naechten.
"""
import argparse
import logging
import time
from datetime import date, datetime, timedelta, timezone
from typing import Optional

import httpx
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.config import get_settings

logger = logging.getLogger(__name__)

# Seit Ende Nov. 2026 eigene API-Domain; www.abgeordnetenwatch.de/api/v2 antwortet nur noch mit 307 dorthin
BASE = "https://api.abgeordnetenwatch.de/api/v2"
UA = "afd-monitor/1.0 (+https://afd-monitor.de)"
PAUSE = 2.1
VOTE_VALUES = ("yes", "no", "abstain", "no_show")
SIDEJOB_KEY = "aw:sidejobs_at"
INCOME_LEVELS = ["1–1.000 €", "1.000–3.500 €", "3.500–7.000 €", "7.000–15.000 €", "15.000–30.000 €",
                 "30.000–50.000 €", "50.000–75.000 €", "75.000–100.000 €", "100.000–150.000 €",
                 "150.000–250.000 €", "ab 250.000 €"]
INCOME_MIN = [1, 1000, 3500, 7000, 15000, 30000, 50000, 75000, 100000, 150000, 250000]
INTERVALS = {"0": "einmalig", "1": "monatlich", "2": "jährlich"}


class AwClient:
    def __init__(self, pause: float = PAUSE, client: Optional[httpx.Client] = None):
        self.pause, self._last = pause, 0.0
        self.http = client or httpx.Client(timeout=60, headers={"User-Agent": UA}, follow_redirects=True)
        self.requests = 0

    def get(self, path: str, **params) -> dict:
        wait = self.pause - (time.monotonic() - self._last)
        if wait > 0:
            time.sleep(wait)
        for attempt in range(3):
            self._last = time.monotonic()
            r = self.http.get(f"{BASE}/{path}", params=params)
            self.requests += 1
            if r.status_code == 429:                      # zu schnell: wie empfohlen eine Minute warten
                logger.warning("abgeordnetenwatch: 429, warte 60 s")
                time.sleep(60)
                continue
            r.raise_for_status()
            return r.json()
        r.raise_for_status()
        return {}

    def all(self, path: str, **params) -> list:
        """Alle Seiten einer Liste (je 1000 Eintraege)."""
        out, start = [], 0
        while True:
            data = self.get(path, range_start=start, range_end=start + 1000, **params).get("data") or []
            out += data
            if len(data) < 1000:
                return out
            start += 1000


# ── Abbildung der API-Antworten (rein funktional, testbar) ──────────────────────

def _ref_id(v):
    return v.get("id") if isinstance(v, dict) else None


def parliament_of(period_label: str) -> str:
    """'Bundestag 2025 - 2029' -> 'Bundestag', 'Sachsen 2024 - 2029' -> 'Sachsen'."""
    words = (period_label or "").split()
    while words and (words[-1][:1].isdigit() or words[-1] in ("-", "–")):
        words.pop()
    return " ".join(words) or period_label or "?"


def mandate_row(m: dict, party_label: str) -> Optional[dict]:
    """Nur Mandate, deren aktuelle Fraktion die Partei im Namen traegt (Fraktionsaustritte fallen raus)."""
    period = m.get("parliament_period") or {}
    current = [f for f in (m.get("fraction_membership") or []) if not f.get("valid_until")]
    frac = (current or (m.get("fraction_membership") or [None]))[-1] or {}
    fraction = frac.get("fraction") or {}
    flabel = fraction.get("label") or frac.get("label") or ""
    if party_label.lower() not in flabel.lower():
        return None
    pol = m.get("politician") or {}
    return {
        "id": m["id"], "politician_id": _ref_id(pol) or 0, "name": pol.get("label") or m.get("label", "?"),
        "parliament": parliament_of(period.get("label", "")), "period_id": _ref_id(period) or 0,
        "period_label": period.get("label", ""), "fraction_id": _ref_id(fraction), "fraction_label": flabel or None,
        "aw_url": pol.get("abgeordnetenwatch_url"),
    }


def poll_row(p: dict, parliament: str) -> dict:
    import re
    intro = re.sub(r"<[^>]+>", " ", p.get("field_intro") or "")
    intro = re.sub(r"\s+", " ", intro).strip()[:1500] or None
    d = p.get("field_poll_date")
    return {
        "id": p["id"], "period_id": _ref_id(p.get("field_legislature")) or 0, "parliament": parliament,
        "title": (p.get("label") or "?")[:1024], "poll_date": date.fromisoformat(d) if d else None,
        "accepted": p.get("field_accepted"), "intro": intro, "aw_url": p.get("abgeordnetenwatch_url"),
    }


def sidejob_row(j: dict, mandate_id: int, name: str) -> dict:
    lvl = j.get("income_level")
    d = j.get("data_change_date")
    return {
        "id": j["id"], "mandate_id": mandate_id, "name": name, "label": (j.get("label") or "?")[:1024],
        "organization": ((j.get("sidejob_organization") or {}).get("label") or None),
        "category": str(j["category"]) if j.get("category") is not None else None,
        "income_level": int(lvl) if lvl not in (None, "") else None,
        "interval": str(j["interval"]) if j.get("interval") not in (None, "") else None,
        "data_change_date": date.fromisoformat(d[:10]) if d else None,
    }


# ── Lauf ─────────────────────────────────────────────────────────────────────

def _upsert(db: Session, model, row: dict) -> bool:
    obj = db.get(model, row["id"])
    if obj is None:
        db.add(model(**row))
        return True
    for k, v in row.items():
        setattr(obj, k, v)
    return False


def sync_mandates(db: Session, aw: AwClient, party_label: str) -> list:
    from app.models import AwMandate
    parties = aw.get("parties", label=party_label).get("data") or []
    if not parties:
        raise RuntimeError(f"Partei '{party_label}' bei abgeordnetenwatch nicht gefunden")
    party_id = parties[0]["id"]
    raw = aw.all("candidacies-mandates", type="mandate", **{"politician[entity.party]": party_id})
    rows = [r for r in (mandate_row(m, party_label) for m in raw) if r]
    now = datetime.now(timezone.utc)
    for r in rows:
        _upsert(db, AwMandate, {**r, "updated_at": now})
    db.commit()
    logger.info("abgeordnetenwatch: %d laufende %s-Mandate (%d Rohdaten)", len(rows), party_label, len(raw))
    return rows


def sync_polls(db: Session, aw: AwClient, mandates: list, lookback_days: int, max_polls: int) -> int:
    """Neue Abstimmungen je Wahlperiode, dazu die Stimmen der AfD-Fraktion."""
    from app.models import AwPoll, AwVote
    known = set(db.scalars(select(AwPoll.id)))
    since = (date.today() - timedelta(days=lookback_days)).isoformat()
    periods = {}
    for m in mandates:
        if m["fraction_id"]:
            periods.setdefault(m["period_id"], (m["parliament"], m["fraction_id"]))
    done = 0
    for period_id, (parliament, fraction_id) in periods.items():
        polls = aw.all("polls", field_legislature=period_id, **{"field_poll_date[gte]": since})
        for p in sorted(polls, key=lambda x: x.get("field_poll_date") or ""):
            if p["id"] in known or done >= max_polls:
                continue
            votes = aw.all("votes", poll=p["id"], fraction=fraction_id)
            db.merge(AwPoll(**poll_row(p, parliament), collected_at=datetime.now(timezone.utc)))
            db.flush()
            for v in votes:
                if v.get("vote") in VOTE_VALUES:
                    mand = v.get("mandate") or {}
                    db.merge(AwVote(id=v["id"], poll_id=p["id"], mandate_id=_ref_id(mand) or 0,
                                    name=(mand.get("label") or "?").split(" (")[0][:256], vote=v["vote"]))
            db.commit()
            known.add(p["id"])
            done += 1
    if done >= max_polls:
        logger.info("abgeordnetenwatch: Obergrenze %d Abstimmungen erreicht, Rest folgt beim naechsten Lauf", max_polls)
    logger.info("abgeordnetenwatch: %d neue Abstimmungen", done)
    return done


def sync_sidejobs(db: Session, aw: AwClient, mandates: list) -> int:
    from app.models import AppState, AwSidejob
    n = 0
    now = datetime.now(timezone.utc)
    for m in (m for m in mandates if m["parliament"] == "Bundestag"):
        for j in aw.all("sidejobs", mandates=m["id"]):
            _upsert(db, AwSidejob, {**sidejob_row(j, m["id"], m["name"]), "updated_at": now})
            n += 1
        db.commit()
    row = db.get(AppState, SIDEJOB_KEY)
    if row:
        row.value, row.updated_at = now.isoformat(), now
    else:
        db.add(AppState(key=SIDEJOB_KEY, value=now.isoformat(), updated_at=now))
    db.commit()
    logger.info("abgeordnetenwatch: %d Nebentaetigkeiten", n)
    return n


def _sidejobs_due(db: Session, days: int = 7) -> bool:
    from app.models import AppState
    row = db.get(AppState, SIDEJOB_KEY)
    if not row or not row.updated_at:
        return True
    ts = row.updated_at if row.updated_at.tzinfo else row.updated_at.replace(tzinfo=timezone.utc)
    return datetime.now(timezone.utc) - ts > timedelta(days=days)


def run(db: Session, force_sidejobs: bool = False, aw: Optional[AwClient] = None) -> dict:
    s = get_settings()
    if not s.aw_enabled:
        return {"status": "aus"}
    aw = aw or AwClient()
    mandates = sync_mandates(db, aw, s.aw_party_label)
    polls = sync_polls(db, aw, mandates, s.aw_poll_lookback_days, s.aw_max_polls_per_run)
    jobs = sync_sidejobs(db, aw, mandates) if (force_sidejobs or _sidejobs_due(db)) else None
    return {"mandate": len(mandates), "abstimmungen_neu": polls, "nebentaetigkeiten": jobs, "anfragen": aw.requests}


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    ap = argparse.ArgumentParser(description="abgeordnetenwatch.de: AfD-Mandate, Abstimmungen, Nebeneinkuenfte")
    ap.add_argument("--sidejobs", action="store_true", help="Nebentaetigkeiten jetzt holen (sonst einmal pro Woche)")
    args = ap.parse_args()
    from app.db import SessionLocal
    db = SessionLocal()
    try:
        print(run(db, force_sidejobs=args.sidejobs))
    finally:
        db.close()
