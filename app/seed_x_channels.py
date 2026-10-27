"""X-Konten der Personen als Nitter-RSS-Kanaele anlegen (Voraussetzung fuer die Reaktions-Messung).

    python -m app.seed_x_channels                      # Trockenlauf: zeigt, was angelegt wuerde
    python -m app.seed_x_channels --apply              # anlegen
    python -m app.seed_x_channels --instance https://xitter.example.com --apply

Quelle: Personen mit gepflegtem twitter_handle (Admin -> Personen). Das sind Amts- und Mandatstraeger bzw. oeffentliche Funktionen.
Es wird nichts doppelt angelegt: existiert fuer das Konto schon ein RSS-Kanal (egal bei welcher Instanz), wird es uebersprungen.
Der Feed-Link hat die Form <instanz>/<handle>/rss (siehe rss_collector).
"""
import logging
import re
from typing import Optional

from sqlalchemy import select

logger = logging.getLogger(__name__)

HANDLE_RE = re.compile(r"^[A-Za-z0-9_]{1,15}$")


def clean_handle(raw: Optional[str]) -> Optional[str]:
    h = (raw or "").strip()
    h = re.sub(r"^https?://(www\.)?(x|twitter)\.com/", "", h, flags=re.I).split("?")[0].strip("/ ")
    h = h.lstrip("@")
    return h if HANDLE_RE.match(h) else None


def feed_url(instance: str, handle: str) -> str:
    return f"{instance.rstrip('/')}/{handle}/rss"


def seed(db, instance: str, apply: bool = False, limit: int = 0) -> list:
    from app.models import MonitoredChannel, Person
    from app.pipeline.reactions import valid_instance

    if not valid_instance(instance):
        from app.pipeline.reactions import safe_preview
        return [f"ABBRUCH: Instanz-Adresse ungueltig: {safe_preview(instance)} (erwartet z. B. https://nitter.example.com)"]

    existing = {h.lower() for (h,) in db.execute(
        select(MonitoredChannel.handle).where(MonitoredChannel.kind == "rss")).all()}
    existing_handles = {m.group(1) for h in existing if (m := re.search(r"/([^/]+)/rss$", h))}

    report, created = [], 0
    persons = db.scalars(select(Person).where(Person.active.is_(True)).where(Person.twitter_handle.isnot(None))
                         .order_by(Person.name)).all()
    for p in persons:
        h = clean_handle(p.twitter_handle)
        if not h:
            report.append(f"UEBERSPRUNGEN {p.name}: Handle ungueltig ({(p.twitter_handle or '')[:30]!r})")
            continue
        if h.lower() in existing_handles:
            report.append(f"VORHANDEN     {p.name}: @{h}")
            continue
        if limit and created >= limit:
            report.append(f"LIMIT erreicht ({limit}), Rest nicht angelegt")
            break
        url = feed_url(instance, h)
        report.append(f"NEU           {p.name}: {url}")
        if apply:
            db.add(MonitoredChannel(kind="rss", handle=url, bundesland=p.bundesland, category="partei",
                                    note=f"X-Konto von {p.name} (Nitter-RSS)"))
        existing_handles.add(h.lower())
        created += 1
    if apply:
        db.commit()
    report.append(f"{created} Kanaele {'angelegt' if apply else 'wuerden angelegt'}; {len(persons)} Personen mit X-Handle.")
    return report


if __name__ == "__main__":
    import argparse
    from app.config import get_settings
    from app.db import SessionLocal
    ap = argparse.ArgumentParser(description="X-Konten der Personen als Nitter-RSS-Kanaele anlegen")
    ap.add_argument("--apply", action="store_true", help="wirklich anlegen (ohne: Trockenlauf)")
    ap.add_argument("--instance", help="Nitter-Instanz (Standard: erste gueltige aus NITTER_BASE_URL)")
    ap.add_argument("--limit", type=int, default=0, help="hoechstens so viele neue Kanaele (0 = alle)")
    a = ap.parse_args()
    logging.basicConfig(level=logging.INFO)
    inst = a.instance or next((i for i in get_settings().nitter_instance_list if re.match(r"^https?://[A-Za-z0-9.-]+(:\d+)?/?$", i)), "")
    with SessionLocal() as db:
        print("\n".join(seed(db, inst, apply=a.apply, limit=a.limit)))
    if not a.apply:
        print("\nTrockenlauf. Mit --apply anlegen.")
