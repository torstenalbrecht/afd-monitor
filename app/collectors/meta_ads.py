"""Meta-Werbebibliothek (Ad Library API): Anzeigen von AfD-Seiten auf Facebook und Instagram.

Seit 6. Oktober 2025 laesst Meta in der EU keine politischen Anzeigen mehr zu (EU-Verordnung TTPA), und die
API verweigert fuer EU-Laender die Suche mit ad_type=POLITICAL_AND_ISSUE_ADS. Fuer Deutschland fragt der
Sammler deshalb alle Anzeigen ab (ad_type=ALL, Transparenzpflicht nach dem Digital Services Act). Dort gibt es
keine Ausgaben, dafuer die EU-Reichweite, Zielregionen, Zielgruppe und den Zahler. Anzeigen von AfD-Seiten,
die trotz des Verbots laufen, sind damit selbst ein Befund.

    python -m app.collectors.meta_ads

Zugang: Meta-Entwickler-App + Identitaetspruefung fuer politische Werbung, dann ein Nutzer-Token
mit Zugriff auf die Ad Library API (META_AD_LIBRARY_TOKEN). Ohne Token tut der Sammler nichts.

Gesucht wird (1) nach den konfigurierten Seiten-IDs und (2) nach Suchbegriffen wie "AfD". Treffer der
Suchbegriff-Abfrage werden nur uebernommen, wenn die Seite oder der Finanzierer selbst zur AfD gehoert --
sonst landeten auch Anzeigen von Gegenkampagnen in der Liste.
"""
import json
import logging
import re
from datetime import date, datetime, timedelta, timezone
from typing import Optional

import httpx
from sqlalchemy.orm import Session

from app.config import get_settings

logger = logging.getLogger(__name__)

FIELDS_POLITICAL = ",".join([
    "id", "page_id", "page_name", "bylines", "ad_creative_bodies", "ad_creative_link_titles",
    "ad_delivery_start_time", "ad_delivery_stop_time", "currency", "spend", "impressions",
    "publisher_platforms", "delivery_by_region", "demographic_distribution",
])
# EU-Felder (ad_type=ALL): keine Ausgaben, aber Reichweite, Ziel-Orte/-Alter/-Geschlecht und Zahler
FIELDS_EU = ",".join([
    "id", "page_id", "page_name", "ad_creative_bodies", "ad_creative_link_titles",
    "ad_delivery_start_time", "ad_delivery_stop_time", "publisher_platforms", "languages",
    "eu_total_reach", "target_ages", "target_gender", "target_locations", "beneficiary_payers",
])
FIELDS = FIELDS_EU
AFD_RE = re.compile(r"\bAfD\b|Alternative f(ü|ue)r Deutschland|Junge Alternative", re.I)


def library_url(ad_id: str) -> str:
    """Oeffentlicher Link. ad_snapshot_url aus der API enthaelt das Zugangs-Token und wird deshalb nie gespeichert."""
    return f"https://www.facebook.com/ads/library/?id={ad_id}"


def _range(v) -> tuple:
    if not isinstance(v, dict):
        return None, None
    lo, hi = v.get("lower_bound"), v.get("upper_bound")
    return (int(lo) if lo not in (None, "") else None), (int(hi) if hi not in (None, "") else None)


def _ts(v) -> Optional[datetime]:
    if not v:
        return None
    try:
        return datetime.fromisoformat(v.replace("+0000", "+00:00")) if "T" in v else \
            datetime.combine(date.fromisoformat(v), datetime.min.time(), tzinfo=timezone.utc)
    except ValueError:
        return None


# Seiten, die die AfD nur im Namen tragen, weil sie gegen sie sind ("Omas gegen die AfD", "AfD-Verbot jetzt")
AGAINST_RE = re.compile(r"\b(gegen|wider|kontra|anti|stopp?t?|verbot|verbieten|nie wieder|keine?n? (stimme )?(f(ü|ue)r )?(die )?afd)\b", re.I)


def is_afd(ad: dict, page_ids: set) -> bool:
    if str(ad.get("page_id")) in page_ids:
        return True
    text = f"{ad.get('page_name', '')} {_payers(ad) or ''}"
    return bool(AFD_RE.search(text)) and not AGAINST_RE.search(text)


def find_pages(client, terms: list, since: str, max_pages: int = 40) -> list:
    """Seiten mit AfD im Namen oder als Zahler, die in der Werbebibliothek seit `since` aufgetaucht sind.
    [(page_id, page_name, anzahl_anzeigen, zahler)] -- zum Pruefen und Eintragen in META_AD_PAGE_IDS."""
    seen = {}
    for term in terms:
        for ad in client.search(max_pages=max_pages, search_terms=term, ad_delivery_date_min=since):
            if not is_afd(ad, set()):
                continue
            pid = str(ad.get("page_id") or "")
            if not pid:
                continue
            e = seen.setdefault(pid, {"name": ad.get("page_name") or "?", "n": 0, "zahler": set()})
            e["n"] += 1
            if _payers(ad):
                e["zahler"].add(_payers(ad))
    return sorted(((pid, e["name"], e["n"], ", ".join(sorted(e["zahler"]))[:120]) for pid, e in seen.items()),
                  key=lambda r: -r[2])


def _payers(ad: dict) -> Optional[str]:
    """bylines (politische Anzeigen) oder beneficiary_payers (EU): wer bezahlt / wem nuetzt die Anzeige."""
    if ad.get("bylines"):
        return ad["bylines"][:512]
    names = []
    for bp in ad.get("beneficiary_payers") or []:
        for k in ("payer", "beneficiary"):
            v = (bp or {}).get(k)
            if v and v not in names:
                names.append(v)
    return ", ".join(names)[:512] or None


def _target_regions(ad: dict) -> list:
    """target_locations (EU): eingeschlossene Orte, gleich gewichtet."""
    locs = [l for l in ad.get("target_locations") or [] if not l.get("excluded") and l.get("name")]
    return [(l["name"], round(1 / len(locs), 3)) for l in locs] if locs else []


def ad_row(ad: dict) -> dict:
    smin, smax = _range(ad.get("spend"))
    imin, imax = _range(ad.get("impressions"))
    if imin is None and ad.get("eu_total_reach") is not None:      # EU: Reichweite statt Impressionen-Spanne
        imin = imax = int(ad["eu_total_reach"])
    regions = sorted(((r.get("region"), float(r.get("percentage") or 0)) for r in ad.get("delivery_by_region") or []),
                     key=lambda x: -x[1]) or _target_regions(ad)
    demo = ad.get("demographic_distribution") or (
        {"alter": ad.get("target_ages"), "geschlecht": ad.get("target_gender")}
        if ad.get("target_ages") or ad.get("target_gender") else None)
    bodies = [b for b in (ad.get("ad_creative_bodies") or []) if b]
    titles = [t for t in (ad.get("ad_creative_link_titles") or []) if t]
    return {
        "id": str(ad["id"]), "page_id": str(ad.get("page_id") or ""), "page_name": (ad.get("page_name") or "?")[:256],
        "bylines": _payers(ad),
        "body": "\n\n---\n\n".join(dict.fromkeys(bodies)) or None,
        "link_title": titles[0][:512] if titles else None,
        "start_at": _ts(ad.get("ad_delivery_start_time")), "stop_at": _ts(ad.get("ad_delivery_stop_time")),
        "currency": ad.get("currency"), "spend_min": smin, "spend_max": smax,
        "impressions_min": imin, "impressions_max": imax,
        "platforms": ",".join(ad.get("publisher_platforms") or []) or None,
        "regions": json.dumps(regions[:16], ensure_ascii=False) if regions else None,
        "demographics": json.dumps(demo, ensure_ascii=False) if demo else None,
    }


class MetaClient:
    def __init__(self, token: str, version: str, client: Optional[httpx.Client] = None):
        self.token, self.version = token, version
        self.http = client or httpx.Client(timeout=60)

    def search(self, max_pages: int = 20, **params) -> list:
        url = f"https://graph.facebook.com/{self.version}/ads_archive"
        params = {"access_token": self.token, "ad_reached_countries": '["DE"]', "ad_type": "ALL",
                  "ad_active_status": "ALL", "fields": FIELDS, "limit": 250, **params}
        out = []
        for _ in range(max_pages):
            # params=None beim Folgen von paging.next: ein leeres dict wuerde die Query der next-URL loeschen
            r = self.http.get(url, params=params or None)
            if r.status_code >= 400:
                # Fehlermeldung ohne Token weitergeben
                try:
                    msg = r.json().get("error", {}).get("message", "")
                except Exception:
                    msg = r.text[:200]
                raise RuntimeError(f"Meta Ad Library {r.status_code}: {msg.replace(self.token, '***')}")
            data = r.json()
            out += data.get("data") or []
            nxt = (data.get("paging") or {}).get("next")
            if not nxt or not data.get("data"):
                break
            url, params = nxt, None                 # next enthaelt alle Parameter (inkl. Token)
        return out


def run(db: Session, client: Optional[MetaClient] = None) -> dict:
    from app.models import MetaAd
    s = get_settings()
    if not s.meta_ad_library_token and client is None:
        return {"status": "aus", "hinweis": "META_AD_LIBRARY_TOKEN fehlt"}
    client = client or MetaClient(s.meta_ad_library_token, s.meta_graph_version)
    since = (date.today() - timedelta(days=s.meta_ad_lookback_days)).isoformat()
    page_ids = {p.strip() for p in s.meta_ad_page_ids.split(",") if p.strip()}
    raw = []
    ids = sorted(page_ids)
    for i in range(0, len(ids), 10):                  # API: hoechstens 10 Seiten je Abfrage
        raw += client.search(search_page_ids=json.dumps(ids[i:i + 10]), ad_delivery_date_min=since)
    hits = len(raw)
    for term in (t.strip() for t in s.meta_ad_search_terms.split(",") if t.strip()):
        found = client.search(search_terms=term, ad_delivery_date_min=since)
        hits += len(found)
        raw += [a for a in found if is_afd(a, page_ids)]
    now = datetime.now(timezone.utc)
    new = 0
    seen = set()
    for ad in raw:
        row = ad_row(ad)
        if row["id"] in seen:
            continue
        seen.add(row["id"])
        obj = db.get(MetaAd, row["id"])
        if obj is None:
            db.add(MetaAd(**row, first_seen=now, updated_at=now))
            new += 1
        else:
            for k, v in row.items():
                setattr(obj, k, v)
            obj.updated_at = now
    # Erfolgreicher Lauf auch ohne Treffer (seit dem EU-Verbot der Normalfall) -> fuer /admin/health
    from app.models import AppState
    st = db.get(AppState, "lastrun:meta_ads")
    val = json.dumps({"anzeigen": len(seen), "neu": new, "roh": hits})
    if st:
        st.value, st.updated_at = val, now
    else:
        db.add(AppState(key="lastrun:meta_ads", value=val, updated_at=now))
    db.commit()
    logger.info("Meta-Werbebibliothek: %d Anzeigen von AfD-Seiten (%d Treffer insgesamt), davon %d neu", len(seen), hits, new)
    return {"anzeigen": len(seen), "neu": new}


if __name__ == "__main__":
    import argparse
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    ap = argparse.ArgumentParser(description="Meta-Werbebibliothek: Anzeigen von AfD-Seiten")
    ap.add_argument("--find-pages", action="store_true",
                    help="AfD-Seiten mit ID auflisten, die seit --since Anzeigen geschaltet haben (nichts speichern)")
    ap.add_argument("--since", default="2023-01-01")
    args = ap.parse_args()
    if args.find_pages:
        s = get_settings()
        if not s.meta_ad_library_token:
            raise SystemExit("META_AD_LIBRARY_TOKEN fehlt")
        terms = [t.strip() for t in s.meta_ad_search_terms.split(",") if t.strip()]
        rows = find_pages(MetaClient(s.meta_ad_library_token, s.meta_graph_version), terms, args.since)
        if not rows:
            print("Keine Seiten gefunden. Meta liefert fuer die EU womoeglich keine aelteren politischen Anzeigen mehr;"
                  " dann die IDs von Hand ermitteln (Werbebibliothek -> Seite waehlen -> view_all_page_id).")
        for pid, name, n, payer in rows:
            print(f"{pid:>18}  {n:>4} Anz.  {name}" + (f"   [Zahler: {payer}]" if payer else ""))
        if rows:
            print("\nPruefen (Haekchen, echte Seite?) und die passenden IDs kommagetrennt als META_AD_PAGE_IDS eintragen.")
            print("Vorschlag: META_AD_PAGE_IDS=" + ",".join(pid for pid, *_ in rows[:30]))
        raise SystemExit(0)
    from app.db import SessionLocal
    db = SessionLocal()
    try:
        print(run(db))
    finally:
        db.close()
