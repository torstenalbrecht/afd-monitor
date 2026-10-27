"""Cross-Partei-Vergleich: AfD vs. andere Fraktionen im Bundestag.

Vergleicht:
- Themenverteilung: Worüber stellt welche Fraktion Anfragen?
- Sprachliche Analyse: Wie unterscheiden sich Formulierungen?
- Aktivitätsniveau: Wie viele Anfragen pro Fraktion?
- Gemeinsame Themen: Wo gibt es Überschneidungen?

Datenquelle: DIP-API (Drucksachen ohne Fraktionsfilter)
"""
import json
import logging
from collections import defaultdict
from datetime import datetime, timedelta, timezone

import httpx
from sqlalchemy import text
from sqlalchemy.orm import Session

from app.config import get_settings
from app.pipeline.anfragen_analyse import _kategorisiere, THEMEN_KATEGORIEN

logger = logging.getLogger(__name__)

DIP_BASE = "https://search.dip.bundestag.de/api/v1"

# Alle relevanten Fraktionen
FRAKTIONEN = {
    "AfD":    ["afd", "alternative für deutschland"],
    "SPD":    ["fraktion der spd", "spd"],
    "CDU/CSU":["fraktion der cdu/csu", "cdu", "csu"],
    "Grüne":  ["fraktion bündnis 90/die grünen", "grünen"],
    "FDP":    ["fraktion der fdp", "fdp"],
    "Linke":  ["fraktion die linke", "linke"],
    "BSW":    ["bsw", "bündnis sahra wagenknecht"],
}


def _detect_fraktion(urheber_list: list) -> str:
    """Erkennt die Fraktion aus der Urheber-Liste."""
    combined = " ".join(str(u) for u in urheber_list).lower()
    for fraktion, keywords in FRAKTIONEN.items():
        if any(kw in combined for kw in keywords):
            return fraktion
    return "Sonstige"


def collect_alle_drucksachen(api_key: str, lookback_days: int = 30) -> list[dict]:
    """Sammelt Drucksachen ALLER Fraktionen aus der DIP-API."""
    cutoff = (datetime.now(timezone.utc) - timedelta(days=lookback_days)).strftime("%Y-%m-%d")
    docs   = []
    try:
        with httpx.Client(timeout=30) as client:
            cursor = None
            while len(docs) < 500:
                params = {
                    "format":        "json",
                    "f.datum.start": cutoff,
                    "f.zuordnung":   "BT",
                    "f.drucksachetyp": "Kleine Anfrage",
                    "rows":          100,
                }
                if cursor:
                    params["cursor"] = cursor
                r = client.get(
                    f"{DIP_BASE}/drucksache",
                    headers={"Authorization": f"ApiKey {api_key}"},
                    params=params,
                )
                if r.status_code != 200:
                    break
                data  = r.json()
                items = data.get("documents", [])
                if not items:
                    break
                for item in items:
                    fs = item.get("fundstelle") or {}
                    if isinstance(fs, list):
                        fs = fs[0] if fs else {}
                    urheber = fs.get("urheber") or []
                    if isinstance(urheber, str):
                        urheber = [urheber]
                    docs.append({
                        "titel":    item.get("titel", ""),
                        "datum":    item.get("datum", ""),
                        "fraktion": _detect_fraktion(urheber),
                        "url":      fs.get("pdf_url") or fs.get("dokumentUrl"),
                        "nr":       item.get("dokumentnummer", ""),
                    })
                cursor = data.get("cursor")
                if not cursor or len(items) < 100:
                    break
    except Exception:
        logger.exception("DIP-API Fehler")
    return docs


def analyse_cross_partei(db: Session, lookback_days: int = 30) -> dict:
    """Vergleicht parlamentarische Aktivitäten aller Fraktionen."""
    s = get_settings()
    if not s.dip_api_key:
        return {"fehler": "DIP_API_KEY nicht konfiguriert"}

    docs = collect_alle_drucksachen(s.dip_api_key, lookback_days)
    if not docs:
        return {"fehler": "Keine Daten aus DIP-API"}

    # Anfragen pro Fraktion
    fraktion_count: dict[str, int]              = defaultdict(int)
    fraktion_themen: dict[str, dict[str, int]]  = defaultdict(lambda: defaultdict(int))
    fraktion_docs: dict[str, list]              = defaultdict(list)

    for doc in docs:
        f = doc["fraktion"]
        fraktion_count[f] += 1
        kategorien = _kategorisiere(doc["titel"])
        for k in kategorien:
            fraktion_themen[f][k] += 1
        fraktion_docs[f].append(doc)

    # Themenüberschneidungen: Wo stellen mehrere Fraktionen Anfragen?
    alle_themen: dict[str, dict[str, int]] = defaultdict(lambda: defaultdict(int))
    for f, themen in fraktion_themen.items():
        for thema, count in themen.items():
            alle_themen[thema][f] = count

    gemeinsame_themen = {
        thema: fraktionen
        for thema, fraktionen in alle_themen.items()
        if len(fraktionen) >= 3  # mind. 3 Fraktionen
    }

    # AfD-spezifische Themen (nur AfD, nicht andere)
    afd_themen = set(fraktion_themen.get("AfD", {}).keys())
    andere_themen = set()
    for f, themen in fraktion_themen.items():
        if f != "AfD":
            andere_themen.update(themen.keys())
    afd_exklusiv = afd_themen - andere_themen

    # Top-Anfragen pro Fraktion
    fraktion_top = {}
    for f, fdocs in fraktion_docs.items():
        fraktion_top[f] = [
            {"titel": d["titel"][:100], "datum": d["datum"], "url": d["url"]}
            for d in fdocs[:3]
        ]

    result = {
        "zeitraum_tage":      lookback_days,
        "gesamt_drucksachen": len(docs),
        "fraktion_count":     dict(sorted(fraktion_count.items(),
                                          key=lambda x: x[1], reverse=True)),
        "fraktion_themen":    {f: dict(sorted(t.items(), key=lambda x: x[1], reverse=True)[:5])
                               for f, t in fraktion_themen.items()},
        "gemeinsame_themen":  gemeinsame_themen,
        "afd_exklusiv_themen": list(afd_exklusiv),
        "fraktion_top":       fraktion_top,
        "erstellt_am":        datetime.now(timezone.utc).isoformat(),
    }

    # Cachen
    db.execute(text("""
        INSERT INTO cross_partei_cache (zeitraum_tage, result_json, created_at)
        VALUES (:tage, :json, NOW())
        ON CONFLICT (zeitraum_tage) DO UPDATE SET
          result_json = EXCLUDED.result_json,
          created_at  = NOW()
    """), {"tage": lookback_days, "json": json.dumps(result, ensure_ascii=False)})
    db.commit()
    logger.info("Cross-Partei-Analyse: %d Drucksachen, %d Fraktionen",
                len(docs), len(fraktion_count))
    return result


def get_cached_cross_partei(db: Session, tage: int = 30) -> dict | None:
    try:
        row = db.execute(text("""
            SELECT result_json FROM cross_partei_cache
            WHERE zeitraum_tage = :tage
              AND created_at > NOW() - INTERVAL '24 hours'
        """), {"tage": tage}).first()
        if row:
            return json.loads(row[0])
    except Exception:
        pass
    return None
