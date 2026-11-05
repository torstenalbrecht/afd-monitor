import os
import sys
import types
from collections import namedtuple
from datetime import datetime, timedelta, timezone

import pytest

os.environ.setdefault("DATABASE_URL", "sqlite://")
os.environ.setdefault("REDIS_URL", "redis://localhost:6379/0")

# telethon ist in der Testumgebung nicht installiert -> schlanke Attrappen
_tl = sys.modules.setdefault("telethon", types.ModuleType("telethon"))
_sync = sys.modules.setdefault("telethon.sync", types.ModuleType("telethon.sync"))
_sync.TelegramClient = getattr(_sync, "TelegramClient", object)
_types = sys.modules.setdefault("telethon.tl.types", types.ModuleType("telethon.tl.types"))
sys.modules.setdefault("telethon.tl", types.ModuleType("telethon.tl"))
Peer = namedtuple("InputPeerChannel", "channel_id access_hash")
_types.InputPeerChannel = Peer

from app.collectors import telegram_collector as T  # noqa: E402

NOW = datetime.now(timezone.utc)
Msg = namedtuple("Msg", "id date text")
Chan = namedtuple("Chan", "id handle")


class FloodWaitError(Exception):
    def __init__(self, seconds):
        self.seconds = seconds


class FakeClient:
    authorized = True
    flood_after = None          # nach so vielen Aufloesungen kommt FloodWaitError
    instances = []

    def __init__(self, *a):
        self.resolved, self.started, self.disconnected = [], False, False
        FakeClient.instances.append(self)

    def connect(self): pass
    def is_user_authorized(self): return FakeClient.authorized
    def disconnect(self): self.disconnected = True
    def start(self): self.started = True

    def get_input_entity(self, name):
        if name == "Gibt_es_nicht":
            raise ValueError(f'No user has "{name.lower()}" as username')
        if FakeClient.flood_after is not None and len(self.resolved) >= FakeClient.flood_after:
            raise FloodWaitError(7200)
        self.resolved.append(name)
        return Peer(abs(hash(name)) % 10**9, 42)

    def get_entity(self, peer):
        return types.SimpleNamespace(participants_count=100)

    def iter_messages(self, peer, limit=200):
        assert isinstance(peer, Peer)                 # nie mehr ein Name -> kein zweites Aufloesen
        return [Msg(2, NOW - timedelta(hours=1), "Neuer Beitrag"), Msg(1, NOW - timedelta(days=3), "alt")]


@pytest.fixture()
def env(monkeypatch):
    from sqlalchemy import create_engine
    from sqlalchemy.orm import sessionmaker
    from sqlalchemy.pool import StaticPool
    from app import models  # noqa: F401
    from app.db import Base
    eng = create_engine("sqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False})
    Base.metadata.create_all(eng)
    Session = sessionmaker(bind=eng)
    import app.db
    monkeypatch.setattr(app.db, "SessionLocal", Session)
    FakeClient.authorized, FakeClient.flood_after, FakeClient.instances = True, None, []
    monkeypatch.setattr(T, "TelegramClient", FakeClient)
    monkeypatch.setattr(T.TelegramCollector, "_record_stat", staticmethod(lambda *a: None))
    chans = [Chan(1, "AfD_Bund"), Chan(2, "@AfD_Sachsen"), Chan(3, "https://t.me/s/AfDNRW"),
             Chan(4, "rss:AfD Hannover / @AfdHannover"), Chan(5, "https://redirect-production-3388.up.railway.app/r/x")]
    monkeypatch.setattr(T, "get_active_channels", lambda db, kind: chans)
    c = T.TelegramCollector()
    monkeypatch.setattr(c.settings, "telegram_api_id", 1)
    monkeypatch.setattr(c.settings, "telegram_api_hash", "x")
    return c, Session


def test_normalize_handle():
    assert T.normalize_handle("@AfD_Bund") == "AfD_Bund"
    assert T.normalize_handle("https://t.me/s/AfDNRW") == "AfDNRW"
    assert T.normalize_handle("t.me/AfDNRW/") == "AfDNRW"
    for bad in ("rss:AfD Hannover / @AfdHannover", "https://redirect.example/r/x", "http://[::1", "ab", ""):
        assert T.normalize_handle(bad) is None


def test_logged_out_session_logs_error_instead_of_prompting(env, caplog):
    c, _ = env
    FakeClient.authorized = False
    assert c.collect() == []
    cl = FakeClient.instances[0]
    assert not cl.started and cl.disconnected
    assert "nicht (mehr) angemeldet" in caplog.text and "telegram_login" in caplog.text


def test_names_resolved_once_then_cached(env, caplog):
    c, _ = env
    items = c.collect()
    assert len(items) == 3 and all(i.text == "Neuer Beitrag" for i in items)        # nur die letzten 25 Std.
    assert sorted(FakeClient.instances[0].resolved) == ["AfDNRW", "AfD_Bund", "AfD_Sachsen"]
    assert "2 ungueltige Kanal-Eintraege" in caplog.text                              # URLs/rss: nie an Telegram
    assert items[0].channel_or_account == "AfD_Bund"                                  # Hash/Dedupe bleibt stabil
    c.collect()
    assert FakeClient.instances[1].resolved == []                                     # zweiter Lauf: nichts aufgeloest


def test_flood_wait_is_remembered_and_known_channels_still_run(env, caplog):
    c, Session = env
    FakeClient.flood_after = 1
    items = c.collect()
    assert len(items) == 1 and "drosselt" in caplog.text
    from app.models import AppState
    assert Session().get(AppState, T.BLOCK_KEY) is not None
    FakeClient.flood_after = None                                                    # Sperre auf Telegram-Seite ist vorbei,
    items = c.collect()                                                              # aber unser Merker gilt noch:
    assert len(items) == 1 and FakeClient.instances[1].resolved == []                # bekannte ja, unbekannte nicht anfragen


def test_missing_username_paused_for_a_week(env, caplog, monkeypatch):
    c, _ = env
    chans = [Chan(1, "AfD_Bund"), Chan(2, "Gibt_es_nicht")]
    monkeypatch.setattr(T, "get_active_channels", lambda db, kind: chans)
    items = c.collect()
    assert len(items) == 1 and "existiert nicht" in caplog.text and "Traceback" not in caplog.text
    caplog.clear()
    c.collect()
    assert FakeClient.instances[1].resolved == []                 # weder AfD_Bund (gemerkt) noch der fehlende erneut
    assert "Gibt_es_nicht" in caplog.text                         # aber weiter in der Sammelwarnung


class ChannelInvalidError(Exception):
    pass


def test_stale_cached_peer_is_forgotten_and_resolved_again(env, caplog, monkeypatch):
    c, Session = env
    chans = [Chan(1, "AfD_Bund")]
    monkeypatch.setattr(T, "get_active_channels", lambda db, kind: chans)
    from app.models import AppState
    db = Session(); db.add(AppState(key=T.PEER_PREFIX + "afd_bund", value="1:999")); db.commit(); db.close()
    real_iter = FakeClient.iter_messages

    def iter_messages(self, peer, limit=200):
        if peer.access_hash == 999:                    # alte Kennung vom frueheren Konto
            raise ChannelInvalidError("Invalid channel object")
        return real_iter(self, peer, limit)
    monkeypatch.setattr(FakeClient, "iter_messages", iter_messages)
    items = c.collect()
    assert len(items) == 1 and FakeClient.instances[0].resolved == ["AfD_Bund"]
    assert "ungueltig" in caplog.text and "Traceback" not in caplog.text
    assert Session().get(AppState, T.PEER_PREFIX + "afd_bund").value.endswith(":42")   # neue Kennung gespeichert
