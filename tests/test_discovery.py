from app.discovery.links import classify_url, extract_found, subpage_links
from app.discovery.sources import parse_wikidata

HTML = """<html><head>
<link rel="alternate" type="application/rss+xml" href="/feed.xml">
</head><body>
<a href="https://t.me/afd_kv_musterstadt">Telegram</a>
<a href="https://t.me/joinchat/AAAA">Invite</a>
<a href="https://twitter.com/intent/tweet?text=x">share</a>
<a href="https://www.facebook.com/sharer/sharer.php?u=1">share</a>
<a href="https://www.facebook.com/afdmuster">FB</a>
<a href="https://www.youtube.com/@AfDMuster">YT</a>
<a href="/impressum">Impressum</a><a href="/blog">Blog</a>
<script type="application/ld+json">{"sameAs":["https://x.com/afdmuster"]}</script>
</body></html>"""


def test_classify():
    assert classify_url("https://t.me/foobar_x?utm=1") == ("telegram", "https://t.me/foobar_x", "telegram")
    assert classify_url("https://t.me/s/foobar") is None
    assert classify_url("https://t.me/+abcdef") is None
    assert classify_url("https://twitter.com/Alice")[1] == "https://x.com/Alice"
    assert classify_url("https://x.com/intent/follow") is None
    assert classify_url("https://www.youtube.com/watch?v=abc") is None
    assert classify_url("https://youtube.com/@Kanal")[1] == "https://www.youtube.com/@Kanal"
    assert classify_url("https://facebook.com/profile.php?id=1") is None
    assert classify_url("https://example.org/foo") is None


def test_extract_found():
    got = {f.url: f.kind for f in extract_found(HTML, "https://kv.example/", "Webseite kv")}
    assert got == {
        "https://t.me/afd_kv_musterstadt": "telegram",
        "https://www.facebook.com/afdmuster": "other",
        "https://www.youtube.com/@AfDMuster": "youtube",
        "https://x.com/afdmuster": "other",
        "https://kv.example/feed.xml": "rss",
    }


def test_subpages():
    assert subpage_links(HTML, "https://kv.example/") == ["https://kv.example/impressum"]


def test_parse_wikidata():
    rows = [{"pLabel": {"value": "Erika Muster"}, "tg": {"value": "erika_muster"},
             "yt": {"value": "UC" + "a" * 22}, "site": {"value": "https://erika.example/"}}]
    found, sites = parse_wikidata(rows)
    assert {(f.kind, f.url) for f in found} == {
        ("telegram", "https://t.me/erika_muster"),
        ("youtube", "https://www.youtube.com/channel/UC" + "a" * 22)}
    assert sites == [("https://erika.example/", "Wikidata: Erika Muster (AfD-Amtstraeger)")]


# ── DB-Teil (SQLite in-memory, nur die benoetigten Tabellen) ─────────────────
import os
from datetime import datetime, timezone

import pytest

os.environ.setdefault("DATABASE_URL", "sqlite://")
os.environ.setdefault("REDIS_URL", "redis://localhost:6379/0")


@pytest.fixture()
def db():
    from sqlalchemy import create_engine
    from sqlalchemy.orm import sessionmaker
    from app.db import Base
    from app import models as m
    eng = create_engine("sqlite://")
    Base.metadata.create_all(eng, tables=[
        m.CandidateSource.__table__, m.MonitoredChannel.__table__,
        m.YoutubeChannel.__table__, m.Post.__table__, m.Person.__table__])
    s = sessionmaker(bind=eng)()
    yield s
    s.close()


def test_propose_dedupes(db):
    from app.discovery.links import Found
    from app.discovery.store import propose
    from app.models import CandidateSource, MonitoredChannel, YoutubeChannel
    db.add(MonitoredChannel(kind="telegram", handle="Schon_Da"))
    db.add(YoutubeChannel(channel_id="@Bekannt", channel_name="Bekannt"))
    db.add(CandidateSource(url="https://x.com/abgelehnt", kind="other", reason="r", status="rejected"))
    db.commit()
    items = [
        Found("https://t.me/schon_da", "telegram", "r"),         # bereits ueberwacht (case-insens.)
        Found("https://t.me/neu_kanal", "telegram", "r"),
        Found("https://t.me/neu_kanal", "telegram", "r"),        # Duplikat im Batch
        Found("https://www.youtube.com/@bekannt", "youtube", "r"),
        Found("https://x.com/abgelehnt", "other", "r"),          # abgelehnt -> nicht erneut
        Found("https://www.youtube.com/@Neu", "youtube", "r"),
    ]
    stats = propose(db, items)
    assert stats["telegram:neu"] == 1 and stats["telegram:bekannt"] == 2  # schon_da + Batch-Duplikat
    assert stats["youtube:neu"] == 1 and stats["youtube:bekannt"] == 1
    assert stats["other:bekannt"] == 1
    urls = {c.url for c in db.query(CandidateSource)}
    assert urls == {"https://x.com/abgelehnt", "https://t.me/neu_kanal", "https://www.youtube.com/@Neu"}


def test_dry_run_writes_nothing(db):
    from app.discovery.links import Found
    from app.discovery.store import propose
    from app.models import CandidateSource
    propose(db, [Found("https://t.me/nur_test", "telegram", "r")], dry_run=True)
    assert db.query(CandidateSource).count() == 0


def test_mentions(db):
    from app.discovery.sources import from_mentions
    from app.models import Post
    now = datetime.now(timezone.utc)
    for i, txt in enumerate(["siehe t.me/kanal_a und t.me/kanal_b", "auch https://t.me/kanal_a/123",
                             "https://t.me/kanal_a", "t.me/s/kanal_b"]):
        db.add(Post(source="telegram", source_id=str(i), channel_or_account="c", text=txt,
                    content_hash=str(i), published_at=now, is_filtered_out=False))
    db.commit()
    got = from_mentions(db, min_mentions=3)
    assert [f.url for f in got] == ["https://t.me/kanal_a"]


# ── Ausbau 18.10.: X via Nitter, Weiterleitungen, Verbandsseiten ─────────────

def test_x_found_becomes_nitter_rss_candidate(db, monkeypatch):
    from app.config import get_settings
    from app.discovery.links import Found
    from app.discovery.store import propose
    from app.models import CandidateSource, MonitoredChannel
    monkeypatch.setattr(get_settings(), "nitter_base_url", "http://nitter:8080")
    db.add(MonitoredChannel(kind="rss", handle="http://nitter:8080/Schon_da/rss"))
    db.add(CandidateSource(url="https://x.com/abgelehnt", kind="other", reason="r", status="rejected"))
    db.commit()
    stats = propose(db, [Found("https://x.com/AfDMuster", "other", "Webseite", "x"),
                         Found("https://x.com/schon_da", "other", "Webseite", "x"),
                         Found("https://x.com/abgelehnt", "other", "Webseite", "x")])
    new = db.query(CandidateSource).filter(CandidateSource.status == "pending").all()
    assert [(c.url, c.kind) for c in new] == [("http://nitter:8080/AfDMuster/rss", "rss")]
    assert "via Nitter" in new[0].reason
    assert stats["x:neu"] == 1 and stats["x:bekannt"] == 2


def test_x_stays_other_without_nitter(db, monkeypatch):
    from app.config import get_settings
    from app.discovery.links import Found
    from app.discovery.store import propose
    from app.models import CandidateSource
    monkeypatch.setattr(get_settings(), "nitter_base_url", "")
    propose(db, [Found("https://x.com/AfDMuster", "other", "r", "x")])
    assert db.query(CandidateSource).one().kind == "other"


def test_mentions_include_x(db):
    from app.discovery.sources import from_mentions
    from app.models import Post
    now = datetime.now(timezone.utc)
    for i in range(3):
        db.add(Post(source="telegram", source_id=str(i), channel_or_account="c",
                    text=f"Folgt https://x.com/afd_muster/status/{i} und t.me/kanal_x",
                    content_hash=f"x{i}", published_at=now, is_filtered_out=False))
    db.commit()
    got = {(f.url, f.platform) for f in from_mentions(db, min_mentions=3)}
    assert ("https://x.com/afd_muster", "x") in got and ("https://t.me/kanal_x", "telegram") in got


@pytest.fixture()
def statedb():
    from sqlalchemy import create_engine
    from sqlalchemy.orm import sessionmaker
    from app.db import Base
    from app import models as m
    eng = create_engine("sqlite://")
    Base.metadata.create_all(eng, tables=[m.AppState.__table__])
    s = sessionmaker(bind=eng)()
    yield s
    s.close()


def test_forwards_accumulate_and_propose(statedb):
    from app.discovery.sources import from_forwards, record_forwards
    record_forwards(statedb, {"Quelle_Eins": {"AfD_Bund"}, "Einzelfall": {"AfD_Bund"}})
    record_forwards(statedb, {"Quelle_Eins": {"AfD_Sachsen", "AfD_Bund"}, "Einzelfall": {"AfD_Bund"}})
    got = from_forwards(statedb, min_sources=2, min_count=3)
    assert [f.url for f in got] == ["https://t.me/Quelle_Eins"]        # Einzelfall: nur von einem Kanal
    assert "AfD_Sachsen" in got[0].reason and got[0].kind == "telegram"


def test_forward_source_uses_only_delivered_entity():
    import sys
    import types
    sys.modules.setdefault("telethon", types.ModuleType("telethon"))
    sync = sys.modules.setdefault("telethon.sync", types.ModuleType("telethon.sync"))
    sync.TelegramClient = getattr(sync, "TelegramClient", object)
    from app.collectors.telegram_collector import TelegramCollector as T
    fwd = types.SimpleNamespace(chat=types.SimpleNamespace(username="Quelle_Eins"))
    assert T._forward_source(types.SimpleNamespace(forward=fwd)) == "Quelle_Eins"
    assert T._forward_source(types.SimpleNamespace(forward=types.SimpleNamespace(chat=None))) is None
    assert T._forward_source(types.SimpleNamespace(forward=None)) is None


def test_related_sites_finds_other_afd_domains():
    from app.discovery.sources import related_sites
    html = """<a href="https://www.afd-niedersachsen.de/">LV</a><a href="https://afd-kreis-harburg.de/x">KV</a>
              <a href="https://www.afd.de/partei/">eigene</a><a href="https://www.spiegel.de/">Presse</a>
              <a href="https://afdkompakt.de/">Kompakt</a><a href="mailto:a@afd.de">Mail</a>"""
    got = related_sites(html, "https://www.afd.de/")
    assert got == ["https://www.afd-niedersachsen.de/", "https://afd-kreis-harburg.de/", "https://afdkompakt.de/"]


def test_from_websites_expands_one_level(monkeypatch):
    from app.discovery import sources as S
    pages = {
        "https://www.afd.de/": '<a href="https://www.afd-niedersachsen.de/">LV</a>',
        "https://www.afd-niedersachsen.de/": '<a href="https://t.me/AfD_NDS">TG</a><a href="https://afd-tief.de/">tiefer</a>',
    }
    monkeypatch.setattr(S, "_allowed", lambda cache, url: True)
    monkeypatch.setattr(S, "_get_html", lambda url: pages.get(url))
    got = S.from_websites([("https://www.afd.de/", "Webseite www.afd.de")], delay=0)
    assert [f.url for f in got] == ["https://t.me/AfD_NDS"]
    assert "Verbandsseite www.afd-niedersachsen.de" in got[0].reason
