"""Telegram-Kanaele ueber Telethon abrufen.

Telegram begrenzt das Aufloesen von Kanalnamen (ResolveUsernameRequest) streng: Wer zu viele Namen
in kurzer Zeit aufloest, wird fuer viele Stunden gesperrt (FloodWaitError, beobachtet: 15 Std.).
Deshalb:
  - Jeder Name wird nur EINMAL aufgeloest; Kanal-ID und access_hash landen in app_state
    (Schluessel tgpeer:<name>) und werden danach direkt benutzt -- auch wenn die Session neu ist.
  - Kommt doch eine Sperre, merkt sich der Sammler das Ende (telegram:resolve_blocked_until) und
    ruft bis dahin nur noch bereits bekannte Kanaele ab, statt die Sperre jede Stunde neu anzustossen.
  - Ungueltige Eintraege (URLs, "rss:..."-Namen) werden gar nicht erst an Telegram geschickt.
"""
import logging
import re
from datetime import datetime, timedelta, timezone

from telethon.sync import TelegramClient

from app.collectors.base import BaseCollector, RawItem
from app.config import get_settings
from app.regions import bundesland_for_telegram_channel, get_active_channels

logger = logging.getLogger(__name__)

PEER_PREFIX = "tgpeer:"
MISSING_PREFIX = "tgmissing:"          # Name existiert bei Telegram nicht -> eine Woche nicht erneut anfragen
MISSING_DAYS = 7
BLOCK_KEY = "telegram:resolve_blocked_until"
from app.telegram_handles import normalize_handle  # noqa: E402,F401  (hier re-exportiert)


# Fehler, die bedeuten: die gespeicherte Kanal-ID/access_hash passt nicht (mehr) zu diesem Konto.
# Typisch nach einer Anmeldung mit einem ANDEREN Telegram-Konto -- access_hash gilt je Konto.
STALE_PEER_ERRORS = ("ChannelInvalidError", "PeerIdInvalidError", "ChannelIdInvalidError")


def _is_stale_peer(exc) -> bool:
    name = type(exc).__name__
    return name in STALE_PEER_ERRORS or (isinstance(exc, ValueError) and "input entity" in str(exc).lower())


def _flood_seconds(exc):
    """Wartezeit aus einem telethon FloodWaitError (ohne harte Abhaengigkeit von telethon.errors)."""
    return getattr(exc, "seconds", None) if type(exc).__name__ in ("FloodWaitError", "FloodPremiumWaitError") else None


class TelegramCollector(BaseCollector):
    source_name = "telegram"

    def __init__(self, lookback_hours: int = 25):
        self.settings = get_settings()
        self.lookback_hours = lookback_hours
        self.forwards: dict = {}       # weitergeleiteter Kanal -> {beobachtete Kanaele}; fuer die Discovery

    @staticmethod
    def _forward_source(msg):
        """Benutzername des Kanals, aus dem weitergeleitet wurde -- nur wenn Telegram ihn mitliefert
        (keine Extra-Anfrage, also kein Risiko fuer die Drosselung)."""
        fwd = getattr(msg, "forward", None)
        chat = getattr(fwd, "chat", None) if fwd else None
        name = getattr(chat, "username", None) if chat else None
        return normalize_handle(name) if name else None

    # ── app_state-Helfer ───────────────────────────────────────────────────────
    @staticmethod
    def _state_get(db, key):
        from app.models import AppState
        try:
            row = db.get(AppState, key)
            return row.value if row else None
        except Exception:
            db.rollback()
            return None

    @staticmethod
    def _state_set(db, key, value):
        from app.models import AppState
        try:
            row = db.get(AppState, key)
            now = datetime.now(timezone.utc)
            if row:
                row.value, row.updated_at = value, now
            else:
                db.add(AppState(key=key, value=value, updated_at=now))
            db.commit()
        except Exception:
            db.rollback()
            logger.exception("app_state %s nicht gespeichert", key)

    @staticmethod
    def _state_delete(db, key):
        from app.models import AppState
        try:
            row = db.get(AppState, key)
            if row:
                db.delete(row)
                db.commit()
        except Exception:
            db.rollback()

    def _blocked_until(self, db):
        v = self._state_get(db, BLOCK_KEY)
        try:
            until = datetime.fromisoformat(v) if v else None
        except ValueError:
            return None
        return until if until and until > datetime.now(timezone.utc) else None

    # ── Aufloesen mit Zwischenspeicher ────────────────────────────────────────
    def _peer(self, client, db, name: str, may_resolve: bool):
        """InputPeerChannel aus app_state, sonst einmal aufloesen (nur wenn erlaubt) und merken."""
        cached = self._state_get(db, PEER_PREFIX + name.lower())
        if cached:
            from telethon.tl.types import InputPeerChannel
            cid, ahash = (int(x) for x in cached.split(":"))
            return InputPeerChannel(cid, ahash)
        if not may_resolve:
            return None
        missing = self._state_get(db, MISSING_PREFIX + name.lower())
        if missing:
            try:
                if datetime.now(timezone.utc) - datetime.fromisoformat(missing) < timedelta(days=MISSING_DAYS):
                    return "missing"
            except ValueError:
                pass
        try:
            peer = client.get_input_entity(name)      # hier faellt ggf. der FloodWaitError
        except ValueError as e:                       # telethon: 'No user has "x" as username' (UsernameNotOccupied)
            if "username" not in str(e).lower():
                raise
            self._state_set(db, MISSING_PREFIX + name.lower(), datetime.now(timezone.utc).isoformat())
            logger.warning("Telegram-Kanal %s existiert nicht (umbenannt oder geloescht?) -- %d Tage pausiert. "
                           "In /admin/channels korrigieren oder deaktivieren.", name, MISSING_DAYS)
            return "missing"
        cid, ahash = getattr(peer, "channel_id", None), getattr(peer, "access_hash", None)
        if cid is not None and ahash is not None:
            self._state_set(db, PEER_PREFIX + name.lower(), f"{cid}:{ahash}")
        return peer

    def collect(self) -> list:
        if not self.settings.telegram_api_id or not self.settings.telegram_api_hash:
            logger.warning("Telegram-Zugangsdaten fehlen.")
            return []
        cutoff = datetime.now(timezone.utc) - timedelta(hours=self.lookback_hours)
        items = []

        from app.db import SessionLocal
        db = SessionLocal()
        try:
            channel_rows = get_active_channels(db, "telegram")
            channels, invalid = [], []
            for ch in channel_rows:
                name = normalize_handle(ch.handle)
                (channels.append((ch.handle, name, ch.id)) if name else invalid.append(ch.handle))
            if invalid:
                logger.warning("Telegram: %d ungueltige Kanal-Eintraege uebersprungen (in /admin/channels korrigieren): %s",
                               len(invalid), "; ".join(invalid[:10]))

            client = TelegramClient(
                self.settings.telegram_session_name,
                self.settings.telegram_api_id,
                self.settings.telegram_api_hash,
            )
            # Nicht "with TelegramClient(...)": das ruft start() auf und fragt bei abgemeldeter Session
            # interaktiv nach der Telefonnummer -- im Timer ohne Terminal endet das in einem stummen EOFError.
            client.connect()
            try:
                if not client.is_user_authorized():
                    logger.error("Telegram-Session %s ist nicht (mehr) angemeldet. Neu anmelden: "
                                 "docker compose exec -it app python -m app.collectors.telegram_login",
                                 self.settings.telegram_session_name)
                    return []
                blocked = self._blocked_until(db)
                skipped = 0
                stale = 0
                missing_names = []
                for handle, name, channel_id in channels:
                    try:
                        peer = self._peer(client, db, name, may_resolve=blocked is None)
                        if peer == "missing":
                            missing_names.append(name)
                            continue
                        if peer is None:
                            skipped += 1
                            continue
                        try:
                            new_items, subscriber_count = self._collect_channel(client, peer, handle, cutoff)
                        except Exception as e:
                            if not _is_stale_peer(e):
                                raise
                            # Gespeicherte Kennung ungueltig -> vergessen und (wenn erlaubt) einmal neu aufloesen
                            self._state_delete(db, PEER_PREFIX + name.lower())
                            stale += 1
                            peer = self._peer(client, db, name, may_resolve=blocked is None)
                            if peer in (None, "missing"):
                                skipped += peer is None
                                if peer == "missing":
                                    missing_names.append(name)
                                continue
                            new_items, subscriber_count = self._collect_channel(client, peer, handle, cutoff)
                        items.extend(new_items)
                        if subscriber_count is not None:
                            self._record_stat(channel_id, subscriber_count)
                    except Exception as e:
                        secs = _flood_seconds(e)
                        if secs:
                            blocked = datetime.now(timezone.utc) + timedelta(seconds=secs)
                            self._state_set(db, BLOCK_KEY, blocked.isoformat())
                            logger.warning("Telegram drosselt das Aufloesen von Kanalnamen fuer %d Min. (bis %s UTC). "
                                           "Bis dahin nur bereits bekannte Kanaele.", secs // 60, f"{blocked:%d.%m. %H:%M}")
                            skipped += 1
                            continue
                        logger.exception("Fehler bei Kanal %s", handle)
                if stale:
                    logger.warning("Telegram: %d gespeicherte Kanal-Kennungen waren ungueltig (anderes Konto angemeldet?) "
                                   "und wurden neu aufgeloest bzw. fuer den naechsten Lauf vorgemerkt.", stale)
                if missing_names:
                    logger.warning("Telegram: %d Kanaele existieren nicht (mehr): %s", len(missing_names), ", ".join(missing_names))
                if skipped:
                    logger.warning("Telegram: %d noch unbekannte Kanaele wegen Drosselung uebersprungen%s",
                                   skipped, f" (bis {blocked:%d.%m. %H:%M} UTC)" if blocked else "")
            finally:
                client.disconnect()
            try:
                from app.discovery.sources import record_forwards
                record_forwards(db, self.forwards)
            except Exception:
                db.rollback()
                logger.exception("Weiterleitungen fuer die Discovery nicht gespeichert")
        finally:
            db.close()

        logger.info("Telegram: %d neue Items aus %d Kanaelen", len(items), len(channels))
        return items

    def _collect_channel(self, client, peer, channel: str, cutoff: datetime) -> tuple:
        collected = []
        subscriber_count = None
        try:
            entity = client.get_entity(peer)          # GetChannelsRequest, kein Namens-Aufloesen
            subscriber_count = getattr(entity, "participants_count", None)
        except Exception:
            pass

        for msg in client.iter_messages(peer, limit=200):
            if msg.date < cutoff:
                break
            src = self._forward_source(msg)
            if src and src.lower() != (normalize_handle(channel) or "").lower():
                self.forwards.setdefault(src, set()).add(normalize_handle(channel) or channel)
            if not msg.text:
                continue
            collected.append(RawItem(
                source=self.source_name,
                source_id=str(msg.id),
                channel_or_account=channel,
                author_display_name=None,
                text=msg.text,
                url=f"https://t.me/{normalize_handle(channel) or channel}/{msg.id}",
                published_at=msg.date,
                bundesland=bundesland_for_telegram_channel(channel),
            ))
        return collected, subscriber_count

    @staticmethod
    def _record_stat(channel_id, subscriber_count: int) -> None:
        from app.db import SessionLocal
        from app.models import ChannelStat
        db = SessionLocal()
        try:
            db.add(ChannelStat(channel_id=channel_id, subscriber_count=subscriber_count))
            db.commit()
        except Exception:
            logger.exception("Fehler beim Speichern der Abonnentenzahl")
            db.rollback()
        finally:
            db.close()
