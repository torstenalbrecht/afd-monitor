"""OParl: Antraege und Anfragen von AfD-Fraktionen in Kommunalparlamenten.

    python -m app.collectors.oparl [--endpoint URL]

Fuer jede System-URL aus app/refdata/oparl_endpoints.txt: System -> Koerperschaften (Body) ->
Organisationen (AfD-Fraktionen erkennen) -> Vorlagen (Paper), seit dem letzten Lauf geaendert.
Eine Vorlage zaehlt, wenn eine AfD-Organisation sie eingebracht hat oder der Titel die AfD nennt.
"""
import argparse
import hashlib
import logging
import re
import time
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Optional

import httpx
from sqlalchemy.orm import Session

from app.config import get_settings

logger = logging.getLogger(__name__)

UA = "afd-monitor/1.0 (+https://afd-monitor.de)"
ENDPOINTS_FILE = Path(__file__).resolve().parent.parent / "refdata" / "oparl_endpoints.txt"
AFD_RE = re.compile(r"\bAfD\b|Alternative f(ü|ue)r Deutschland", re.I)
STATE_PREFIX = "oparl:"
MAX_PAGES = 60


def load_endpoints(path: Path = ENDPOINTS_FILE) -> list:
    out = []
    if path.exists():
        for line in path.read_text(encoding="utf-8").splitlines():
            line = line.split("#", 1)[0].strip()
            if not line.startswith("http"):
                continue
            url, _, bl = (x.strip() for x in line.partition("|"))
            out.append((url, bl or None))
    return out


class OParlClient:
    def __init__(self, pause: float = 1.0, client: Optional[httpx.Client] = None):
        self.pause, self._last = pause, 0.0
        self.http = client or httpx.Client(timeout=60, follow_redirects=True, headers={"User-Agent": UA})

    def get(self, url: str, **params) -> dict:
        wait = self.pause - (time.monotonic() - self._last)
        if wait > 0:
            time.sleep(wait)
        self._last = time.monotonic()
        r = self.http.get(url, params=params or None)
        r.raise_for_status()
        return r.json()

    def items(self, list_or_url, max_pages: int = MAX_PAGES, **params) -> list:
        """OParl-Liste: entweder schon eingebettet (Liste) oder URL mit data/links.next."""
        if isinstance(list_or_url, list):
            return list_or_url
        out, url, first = [], list_or_url, True
        for _ in range(max_pages):
            page = self.get(url, **(params if first else {}))
            first = False
            out += page.get("data") or []
            url = (page.get("links") or {}).get("next")
            if not url:
                break
        return out


def paper_id(url: str) -> str:
    return hashlib.sha256(url.encode()).hexdigest()


def afd_organizations(orgs: list) -> dict:
    """{org_url: name} aller Organisationen mit AfD im Namen (Fraktionen, Gruppen)."""
    return {o["id"]: o.get("name") or o.get("shortName") for o in orgs
            if o.get("id") and AFD_RE.search(f"{o.get('name', '')} {o.get('shortName', '')}")}


def match_paper(p: dict, afd_orgs: dict) -> Optional[tuple]:
    """(matched_by, originator) oder None."""
    if p.get("deleted"):
        return None
    for o in p.get("originatorOrganization") or []:
        url = o if isinstance(o, str) else (o or {}).get("id")
        if url in afd_orgs:
            return "organization", afd_orgs[url]
    text = f"{p.get('name', '')} {p.get('reference', '')}"
    m = AFD_RE.search(text)
    if m:
        return "text", m.group(0)
    return None


def paper_row(p: dict, body_name: str, bundesland: Optional[str], matched_by: str, originator: str) -> dict:
    d = p.get("date")
    main = p.get("mainFile") or {}
    return {
        "id": paper_id(p["id"]), "oparl_url": p["id"][:1024], "body_name": body_name[:256], "bundesland": bundesland,
        "name": (p.get("name") or "?")[:1024], "reference": (p.get("reference") or None) and p["reference"][:128],
        "paper_type": (p.get("paperType") or None) and p["paperType"][:128],
        "paper_date": date.fromisoformat(d[:10]) if d else None,
        "originator": (originator or "")[:256] or None, "matched_by": matched_by,
        "web_url": (p.get("web") or None) and p["web"][:1024],
        "file_url": (main.get("accessUrl") or main.get("downloadUrl") or None) and (main.get("accessUrl") or main.get("downloadUrl"))[:1024],
    }


def _state(db: Session, key: str):
    from app.models import AppState
    return db.get(AppState, key)


def _set_state(db: Session, key: str, value: str):
    from app.models import AppState
    now = datetime.now(timezone.utc)
    row = db.get(AppState, key)
    if row:
        row.value, row.updated_at = value, now
    else:
        db.add(AppState(key=key, value=value, updated_at=now))


def sync_body(db: Session, oc: OParlClient, body: dict, bundesland: Optional[str], lookback_days: int) -> int:
    from app.models import CouncilPaper
    name = body.get("name") or body.get("shortName") or body.get("id")
    key = STATE_PREFIX + hashlib.sha1(body["id"].encode()).hexdigest()[:24]
    row = _state(db, key)
    since = row.value if row and row.value else (datetime.now(timezone.utc) - timedelta(days=lookback_days)).isoformat(timespec="seconds")
    started = datetime.now(timezone.utc).isoformat(timespec="seconds")
    orgs = afd_organizations(oc.items(body.get("organization") or []))
    papers = oc.items(body.get("paper") or [], modified_since=since)
    new = 0
    now = datetime.now(timezone.utc)
    for p in papers:
        if not p.get("id"):
            continue
        hit = match_paper(p, orgs)
        if not hit:
            continue
        r = paper_row(p, name, bundesland, *hit)
        obj = db.get(CouncilPaper, r["id"])
        if obj is None:
            db.add(CouncilPaper(**r, first_seen=now))
            new += 1
        else:
            for k, v in r.items():
                setattr(obj, k, v)
    _set_state(db, key, started)
    db.commit()
    logger.info("OParl %s: %d AfD-Organisationen, %d geaenderte Vorlagen, %d neue AfD-Vorlagen",
                name, len(orgs), len(papers), new)
    return new


def run(db: Session, endpoints: Optional[list] = None, oc: Optional[OParlClient] = None) -> dict:
    endpoints = endpoints if endpoints is not None else load_endpoints()
    if not endpoints:
        return {"status": "aus", "hinweis": f"keine Endpunkte in {ENDPOINTS_FILE.name}"}
    oc = oc or OParlClient()
    lookback = get_settings().oparl_lookback_days
    total, errors = 0, []
    for url, bl in endpoints:
        try:
            system = oc.get(url)
            for body in oc.items(system.get("body") or []):
                if isinstance(body, str):
                    body = oc.get(body)
                total += sync_body(db, oc, body, bl, lookback)
        except Exception as e:
            db.rollback()
            errors.append(f"{url}: {e}")
            logger.warning("OParl %s fehlgeschlagen: %s", url, e)
    return {"neu": total, "fehler": errors}


def check(endpoints: list, oc: Optional[OParlClient] = None) -> list:
    """Jede System-URL einmal abrufen: (url, ok, hinweis). Fuer das Aufraeumen der Endpunkt-Liste."""
    oc = oc or OParlClient(pause=0.2, client=httpx.Client(timeout=15, follow_redirects=True, headers={"User-Agent": UA}))
    out = []
    for url, _ in endpoints:
        try:
            system = oc.get(url)
            typ = str(system.get("type", ""))
            if "System" not in typ:
                out.append((url, False, f"kein OParl-System (type={typ[:60] or 'fehlt'})"))
                continue
            ver = typ.rsplit("/", 2)[-2] if typ.count("/") >= 2 else "?"
            out.append((url, True, f"OParl {ver}, {system.get('name') or ''}".strip(", ")))
        except httpx.HTTPStatusError as e:
            out.append((url, False, f"HTTP {e.response.status_code}"))
        except Exception as e:
            out.append((url, False, f"{type(e).__name__}: {str(e)[:80]}"))
    return out


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    ap = argparse.ArgumentParser(description="OParl: AfD-Vorlagen aus Kommunalparlamenten")
    ap.add_argument("--endpoint", help="nur diese System-URL (zum Testen eines neuen Eintrags)")
    ap.add_argument("--check", action="store_true", help="alle Endpunkte nur auf Erreichbarkeit pruefen, nichts speichern")
    args = ap.parse_args()
    if args.check:
        res = check(load_endpoints())
        for url, ok, info in res:
            print(f"{'OK  ' if ok else 'TOT '} {url}  {info}")
        print(f"\n{sum(1 for r in res if r[1])} erreichbar, {sum(1 for r in res if not r[1])} nicht -- tote Zeilen in "
              f"{ENDPOINTS_FILE.name} mit # auskommentieren")
        raise SystemExit(0)
    from app.db import SessionLocal
    db = SessionLocal()
    try:
        print(run(db, endpoints=[(args.endpoint, None)] if args.endpoint else None))
    finally:
        db.close()
