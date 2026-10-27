"""Bundestag DIP API — Aktivitaeten der AfD-Fraktion.

Sammelt Aktivitaeten (Kleine Anfragen, Antraege, Reden) der AfD im Bundestag.
Speichert sie als Posts mit source="bundestag".

Echte API-Feldstruktur (ermittelt durch Tests):
- id, aktivitaetsart, typ, person_id, wahlperiode, datum, titel, aktualisiert
- fundstelle: Dict mit pdf_url, dokumentnummer, drucksachetyp, herausgeber,
              urheber (LIST von Strings), datum, dokumentart
- vorgangsbezug: LIST von Dicts mit vorgangsposition, vorgangstyp, titel, id

Wichtig:
- cursor=0 gibt 400 zurueck -- ersten Request OHNE cursor senden
- Naechsten cursor aus data["cursor"] der API-Antwort lesen
- f.zuordnung und f.fraktion funktionieren beim /aktivitaet-Endpoint nicht
- f.wahlperiode=21 verwenden
- AfD-Relevanz: urheber-Liste auf "afd"/"alternative" prüfen
"""
import logging
from datetime import datetime, timedelta, timezone

import httpx
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.config import get_settings
from app.models import Post

logger = logging.getLogger(__name__)

DIP_BASE        = "https://search.dip.bundestag.de/api/v1"
REQUEST_TIMEOUT = 30
WAHLPERIODE     = "21"


def _headers(api_key: str) -> dict:
    return {"Authorization": f"ApiKey {api_key}"}


def _get_urheber(fundstelle: dict) -> str:
    """Gibt urheber als lowercase-String zurück -- urheber ist eine Liste."""
    raw = fundstelle.get("urheber") or []
    if isinstance(raw, str):
        return raw.lower()
    return " ".join(str(u) for u in raw).lower()


def _is_afd_relevant(item: dict) -> bool:
    """Prüft ob eine Aktivitaet AfD-relevant ist."""
    afd_terms = ("afd", "alternative für deutschland", "alternative fuer deutschland")

    # 1. Fundstelle.urheber prüfen
    fundstelle = item.get("fundstelle") or {}
    if isinstance(fundstelle, list):
        fundstelle = fundstelle[0] if fundstelle else {}
    urheber = _get_urheber(fundstelle)
    if any(t in urheber for t in afd_terms):
        return True

    # 2. Vorgangsbezug.urheber prüfen
    for bezug in (item.get("vorgangsbezug") or []):
        bezug_urheber = str(bezug.get("urheber") or "").lower()
        if any(t in bezug_urheber for t in afd_terms):
            return True

    # 3. Titel des Vorgangsbezugs -- manchmal steht AfD im Thema
    for bezug in (item.get("vorgangsbezug") or []):
        bezug_titel = str(bezug.get("titel") or "").lower()
        if any(t in bezug_titel for t in afd_terms):
            return True

    return False


def _save_item(db: Session, item: dict) -> int:
    """Speichert eine Aktivitaet als Post. Gibt 1 bei Neuanlage, 0 bei Duplikat."""
    try:
        item_id = str(item.get("id", ""))
        art     = item.get("aktivitaetsart", "Aktivitaet")
        datum   = item.get("datum", "")

        if not datum:
            return 0

        try:
            published_at = datetime.fromisoformat(datum + "T12:00:00+00:00")
        except ValueError:
            return 0

        # Fundstelle -- kann Dict oder Liste sein
        fundstelle = item.get("fundstelle") or {}
        if isinstance(fundstelle, list):
            fundstelle = fundstelle[0] if fundstelle else {}
        url    = fundstelle.get("pdf_url") or fundstelle.get("dokumentUrl")
        dok_nr = fundstelle.get("dokumentnummer", "")

        # Thema aus Vorgangsbezug (nicht aus titel -- der enthaelt den Abgeordneten-Namen)
        bezuege = item.get("vorgangsbezug") or []
        thema   = bezuege[0].get("titel", "") if bezuege else ""

        # Urheber aus Fundstelle
        urheber = _get_urheber(fundstelle)

        # Text zusammensetzen
        parts = [f"[{art}]"]
        if thema:
            parts.append(thema)
        if urheber:
            parts.append(f"Urheber: {urheber}")
        if dok_nr:
            parts.append(f"Drucksache: {dok_nr}")
        text = "\n\n".join(parts)

        content_hash = Post.make_content_hash("bundestag", art, text)
        if db.scalars(select(Post).where(Post.content_hash == content_hash)).first():
            return 0

        db.add(Post(
            source              = "bundestag",
            source_id           = f"dip-aktivitaet-{item_id}",
            channel_or_account  = art,
            bundesland          = None,
            text                = text[:5000],
            url                 = url,
            published_at        = published_at,
            content_hash        = content_hash,
            matched_keywords    = f"bundestag,afd,{art.lower()[:30]}",
            is_filtered_out     = False,
        ))
        db.commit()
        return 1

    except Exception:
        logger.exception("Fehler beim Speichern von DIP-Aktivitaet %s", item.get("id"))
        db.rollback()
        return 0


def collect_aktivitaeten(db: Session, lookback_days: int = 3) -> int:
    """Sammelt AfD-Aktivitaeten der letzten N Tage aus dem Bundestag."""
    settings = get_settings()
    api_key  = settings.dip_api_key
    if not api_key:
        logger.info("DIP_API_KEY nicht konfiguriert -- Plenar-Collector inaktiv.")
        return 0

    cutoff = datetime.now(timezone.utc) - timedelta(days=lookback_days)
    total  = 0

    try:
        with httpx.Client(timeout=REQUEST_TIMEOUT) as client:
            cursor = None  # WICHTIG: ersten Request OHNE cursor -- cursor=0 gibt 400!
            while True:
                params: dict = {
                    "format":        "json",
                    "f.datum.start": cutoff.strftime("%Y-%m-%d"),
                    "f.wahlperiode": WAHLPERIODE,
                    "rows":          100,
                }
                if cursor:
                    params["cursor"] = cursor

                resp = client.get(
                    f"{DIP_BASE}/aktivitaet",
                    headers=_headers(api_key),
                    params=params,
                )
                resp.raise_for_status()
                data  = resp.json()
                items = data.get("documents", [])

                if not items:
                    break

                for item in items:
                    if _is_afd_relevant(item):
                        total += _save_item(db, item)

                # Naechster Cursor: opaker String aus API-Antwort (kein Integer!)
                next_cursor = data.get("cursor")
                if not next_cursor or len(items) < 100:
                    break
                cursor = next_cursor

    except Exception:
        logger.exception("Plenar-Collector Fehler")

    logger.info("Plenar-Collector: %d neue Aktivitaeten gespeichert", total)
    return total


def collect_drucksachen(db: Session, lookback_days: int = 7) -> int:
    """Sammelt AfD-Drucksachen (Antraege, Kleine Anfragen etc.)."""
    settings = get_settings()
    api_key  = settings.dip_api_key
    if not api_key:
        return 0

    cutoff = datetime.now(timezone.utc) - timedelta(days=lookback_days)
    total  = 0

    try:
        with httpx.Client(timeout=REQUEST_TIMEOUT) as client:
            resp = client.get(
                f"{DIP_BASE}/drucksache",
                headers=_headers(api_key),
                params={
                    "format":        "json",
                    "f.datum.start": cutoff.strftime("%Y-%m-%d"),
                    "f.zuordnung":   "BT",
                    "f.fraktion":    "AfD",
                    "rows":          100,
                },
            )
            resp.raise_for_status()
            data = resp.json()

            for item in data.get("documents", []):
                typ      = item.get("drucksachetyp", "Drucksache")
                titel    = item.get("titel", "")
                abstract = item.get("abstract") or ""
                datum    = item.get("datum", "")
                nr       = item.get("dokumentnummer", "")
                fs       = item.get("fundstelle") or {}
                if isinstance(fs, list):
                    fs = fs[0] if fs else {}
                url = fs.get("pdf_url") or fs.get("dokumentUrl")

                if not datum or not titel:
                    continue

                try:
                    published_at = datetime.fromisoformat(datum + "T08:00:00+00:00")
                except ValueError:
                    continue

                text = f"[{typ}] {titel}"
                if abstract:
                    text += f"\n\n{abstract}"
                if nr:
                    text += f"\n\nDrucksache: {nr}"

                content_hash = Post.make_content_hash("bundestag", typ, text)
                if db.scalars(select(Post).where(Post.content_hash == content_hash)).first():
                    continue

                db.add(Post(
                    source              = "bundestag",
                    source_id           = f"dip-drucksache-{item.get('id','')}",
                    channel_or_account  = typ,
                    bundesland          = None,
                    text                = text[:5000],
                    url                 = url,
                    published_at        = published_at,
                    content_hash        = content_hash,
                    matched_keywords    = f"bundestag,afd,drucksache,{typ.lower()[:20]}",
                    is_filtered_out     = False,
                ))
                total += 1

            if total:
                db.commit()

    except Exception:
        logger.exception("Drucksachen-Collector Fehler")

    logger.info("Drucksachen-Collector: %d neue Dokumente", total)
    return total


# Alias fuer run_plenar.py
collect_plenar_reden = collect_aktivitaeten
