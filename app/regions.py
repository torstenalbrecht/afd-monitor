"""Kanal-Zuordnungen: liest aktive Kanaele aus der DB statt aus einer statischen Datei.

Die statischen Dicts (TELEGRAM_CHANNEL_BUNDESLAND etc.) sind als Fallback
und Seed-Daten erhalten -- sie werden beim ersten Start in die DB geschrieben
wenn die Tabelle leer ist (siehe seed_initial_channels()).
"""
from typing import Optional

# Seed-Daten -- werden einmalig in die DB geschrieben
TELEGRAM_CHANNEL_SEED = {
    "afdfraktionBB": "BB",
    "afd_thl": "TH",
    "AfDLandtagBayern": "BY",
    "afdfraktionnrw": "NW",
    "afdsaxlt": "SN",
    "afdsachsen": "SN",
    "AfDNiedersachsen": "NI",
    "BjoernHoeckeAfD": "TH",
    "afdfraktionimbundestag": None,
    "afdkompakt": None,
    "AlternativeFuerDE": None,
    "afdbuvo": None,
    "JADeutschland": None,
    "BestOfAFD": None,
}

RSS_FEED_SEED = {}
TIKTOK_ACCOUNT_SEED = {}


def seed_initial_channels(db) -> None:
    """Schreibt Seed-Daten in die DB -- nur wenn die Tabelle noch leer ist."""
    from app.models import MonitoredChannel
    from sqlalchemy import select

    if db.scalars(select(MonitoredChannel).limit(1)).first():
        return  # bereits befuellt

    for handle, bundesland in TELEGRAM_CHANNEL_SEED.items():
        db.add(MonitoredChannel(kind="telegram", handle=handle, bundesland=bundesland, note="Seed-Daten"))
    for url, bundesland in RSS_FEED_SEED.items():
        db.add(MonitoredChannel(kind="rss", handle=url, bundesland=bundesland, note="Seed-Daten"))
    db.commit()


def get_active_channels(db, kind: str) -> list:
    """Gibt aktive Kanaele eines Typs aus der DB zurueck."""
    from app.models import MonitoredChannel
    from sqlalchemy import select
    return list(db.scalars(select(MonitoredChannel).where(MonitoredChannel.kind == kind).where(MonitoredChannel.active.is_(True))))


def bundesland_for_telegram_channel(channel: str, db=None) -> Optional[str]:
    if db is None:
        return TELEGRAM_CHANNEL_SEED.get(channel)
    from app.models import MonitoredChannel
    from sqlalchemy import select
    row = db.scalars(select(MonitoredChannel).where(MonitoredChannel.kind == "telegram").where(MonitoredChannel.handle == channel)).first()
    return row.bundesland if row else None


def bundesland_for_rss_feed(feed_url: str, db=None) -> Optional[str]:
    if db is None:
        return RSS_FEED_SEED.get(feed_url)
    from app.models import MonitoredChannel
    from sqlalchemy import select
    row = db.scalars(select(MonitoredChannel).where(MonitoredChannel.kind == "rss").where(MonitoredChannel.handle == feed_url)).first()
    return row.bundesland if row else None


def bundesland_for_tiktok_account(account: str, db=None) -> Optional[str]:
    if db is None:
        return TIKTOK_ACCOUNT_SEED.get(account)
    from app.models import MonitoredChannel
    from sqlalchemy import select
    row = db.scalars(select(MonitoredChannel).where(MonitoredChannel.kind == "tiktok").where(MonitoredChannel.handle == account)).first()
    return row.bundesland if row else None
