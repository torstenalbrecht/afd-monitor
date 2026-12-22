"""Podcast zum Wochenbericht: Sprechfassung ohne KI, Upload nur MP3 (Metadaten weg), Freigabe von Hand, Feed, Byte-Ranges."""
import io
import os
import xml.etree.ElementTree as ET
from datetime import date
from types import SimpleNamespace

import pytest

os.environ.setdefault("DATABASE_URL", "sqlite://")
os.environ.setdefault("REDIS_URL", "redis://localhost:6379/0")
os.environ.setdefault("ADMIN_ALLOW_OPEN", "1")

MONTAG = date(2026, 11, 16)
SLUG = "kw47-2026"


def _fakten():
    return {"monday": MONTAG, "sunday": date(2026, 11, 22), "iso": MONTAG.isocalendar(), "total": 1234, "prev": 1100,
            "groups": [("Telegram", 700), ("X", 300), ("TikTok/YouTube", 150), ("Websites", 84)],
            "keywords": [("migration", 210, 150), ("afd-verbot", 90, 0), ("energie", 40, 50)],
            "channels": [("kanal_a", 120), ("kanal_b", 80)], "regions": [("Sachsen", 300), ("Thüringen", 200)],
            "clusters": [SimpleNamespace(source_count=6, post_count=14, sample_text="Hetzerischer Satz, der nicht vorgelesen wird")],
            "cluster_total": 9, "alerts": 3, "viral": 4, "council": 12, "parl": 33,
            "faktenchecks": [("Falsche Zahl zu Bürgergeld", "https://example.org/fc", "Correctiv")], "fc_total": 2}


def _mp3(sekunden: float = 10.0, tags: bool = True) -> bytes:
    """Gueltiges MPEG-1 Layer III (128 kbit/s, 44,1 kHz, Stille) ohne Encoder; optional mit privaten ID3-Tags."""
    frame = b"\xff\xfb\x90\x64" + b"\x00" * 413                      # 417 Bytes je Frame, 1152 Samples
    data = frame * int(sekunden * 44100 / 1152)
    if not tags:
        return data
    from mutagen import id3
    buf = io.BytesIO(data)
    t = id3.ID3()
    t.add(id3.TPE1(encoding=3, text="Max Mustermann"))
    t.add(id3.COMM(encoding=3, lang="deu", desc="", text="aufgenommen in der Kuechenstr. 5"))
    t.add(id3.TSSE(encoding=3, text="iPhone Sprachmemos"))
    t.save(buf, v2_version=3)
    return buf.getvalue()


@pytest.fixture()
def env(monkeypatch, tmp_path):
    from fastapi.testclient import TestClient
    from sqlalchemy import create_engine
    from sqlalchemy.orm import sessionmaker
    from sqlalchemy.pool import StaticPool
    from app import main, models  # noqa: F401
    from app import podcast as P
    from app import redaktion as R
    from app.blog import weekly
    from app.config import get_settings
    from app.db import Base
    eng = create_engine("sqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False})
    Base.metadata.create_all(eng)
    S = sessionmaker(bind=eng)
    monkeypatch.setattr(main, "SessionLocal", S)
    monkeypatch.setattr(R, "_session", S)
    monkeypatch.setattr(P, "_session", S)
    monkeypatch.setattr(get_settings(), "podcast_dir", str(tmp_path / "podcast"))
    monkeypatch.setattr(get_settings(), "podcast_owner_email", "podcast@afd-monitor.de")
    monkeypatch.setattr(weekly, "collect", lambda db, monday: {**_fakten(), "monday": monday})
    return TestClient(main.app), S, tmp_path / "podcast"


def test_sprechfassung_is_spoken_text_without_quotes_or_links():
    from app import podcast as P
    t = P.sprechfassung(_fakten())
    s = t["script"]
    assert t["title"] == "KW 47/2026: 1.234 Beiträge, Thema „Migration“ vorn"
    assert "1.234 öffentliche Beiträge" in s and "12 Prozent mehr als in der Vorwoche" in s
    assert "Telegram, nämlich 700" in s and "TikTok und YouTube mit 150" in s and "AfD-Verbot mit 90" in s
    assert "Migration mit 210 Beiträgen, 40 Prozent mehr als in der Vorwoche" in s
    assert "6 Kanälen in 14 Beiträgen" in s and "Hetzerischer Satz" not in s           # AfD-Text wird nicht vorgelesen
    assert "http" not in s and "**" not in s and "afd-monitor Punkt de" in s
    assert P.REGIE.search(s)                                                          # Regieanweisungen fuer die Redaktion
    assert P.minuten(s) > 1


def test_create_edit_upload_publish_and_feed(env):
    c, S, ordner = env
    from app import podcast as P
    r = c.post("/admin/redaktion/podcast/neu", data={"datum": "2026-11-19"}, follow_redirects=False)   # Donnerstag
    assert r.status_code == 303 and r.headers["location"] == f"/admin/redaktion/podcast/{SLUG}"
    assert c.post("/admin/redaktion/podcast/neu", data={"datum": "2026-11-16"},
                  follow_redirects=False).headers["location"].endswith(SLUG)                 # gleiche Woche: dieselbe Folge
    seite = c.get(f"/admin/redaktion/podcast/{SLUG}").text
    assert "Sprechfassung" in seite and "noch keine Audiodatei" in seite and "Regieanweisungen" in seite
    assert f"/admin/redaktion/podcast/{SLUG}" in c.get("/admin/redaktion").text

    # Freigabe scheitert ohne Audio und mit Regieanweisungen; oeffentlich nichts
    r = c.post(f"/admin/redaktion/podcast/{SLUG}", data={"aktion": "veroeffentlichen"}, follow_redirects=False)
    assert r.headers["location"].endswith("msg=pruefen")
    assert c.get(f"/podcast/{SLUG}").status_code == 404 and "<item>" not in c.get("/podcast/feed.xml").text

    # Upload: nur MP3, kaputte Dateien abgelehnt
    r = c.post(f"/admin/redaktion/podcast/{SLUG}/audio", files={"audio": ("a.wav", b"RIFF....", "audio/wav")},
               follow_redirects=False)
    assert "audiofehler" in r.headers["location"]
    r = c.post(f"/admin/redaktion/podcast/{SLUG}/audio", files={"audio": ("a.mp3", b"kein mp3" * 100, "audio/mpeg")},
               follow_redirects=False)
    assert "audiofehler" in r.headers["location"] and not list(ordner.glob("*.mp3"))
    r = c.post(f"/admin/redaktion/podcast/{SLUG}/audio", files={"audio": ("Aufnahme.mp3", _mp3(), "audio/mpeg")},
               follow_redirects=False)
    assert r.headers["location"].endswith("msg=audio")
    dateien = list(ordner.glob("*.mp3"))
    assert len(dateien) == 1 and dateien[0].name.startswith(SLUG + "-")
    from mutagen import id3
    tags = id3.ID3(str(dateien[0]))
    assert str(tags["TPE1"]) == "AfD-Monitor" and not tags.getall("COMM") and not tags.getall("TSSE")  # private Tags weg
    name = dateien[0].name
    assert c.get(f"/podcast/audio/{name}").status_code == 404                     # Entwurf: Audio nicht oeffentlich
    assert c.get(f"/admin/redaktion/podcast/{SLUG}/audio.mp3").status_code == 200

    # Text ohne Regieanweisungen speichern, dann veroeffentlichen
    with S() as db:
        ep = db.query(__import__("app.models", fromlist=["PodcastEpisode"]).PodcastEpisode).one()
        sauber = P.REGIE.sub("", ep.script)
        assert 9 <= ep.duration_s <= 11 and ep.audio_bytes == dateien[0].stat().st_size
    c.post(f"/admin/redaktion/podcast/{SLUG}", data={"aktion": "speichern", "title": "KW 47: Migration vorn",
                                                     "description": "Die Woche in Zahlen.", "script": sauber})
    r = c.post(f"/admin/redaktion/podcast/{SLUG}", data={"aktion": "veroeffentlichen"}, follow_redirects=False)
    assert r.headers["location"].endswith("msg=veroeffentlichen")

    liste = c.get("/podcast").text
    assert "KW 47: Migration vorn" in liste and f"/podcast/audio/{name}" in liste and 'application/rss+xml' in liste
    folge = c.get(f"/podcast/{SLUG}").text
    assert "Transkript" in folge and "1.234 öffentliche Beiträge" in folge and "[" not in folge.split("Transkript", 1)[1]
    assert c.get(f"/podcast/{SLUG}/transkript.txt").text.startswith("KW 47: Migration vorn")

    feed = c.get("/podcast/feed.xml")
    assert feed.headers["content-type"].startswith("application/rss+xml")
    ns = {"itunes": "http://www.itunes.com/dtds/podcast-1.0.dtd", "podcast": "https://podcastindex.org/namespace/1.0"}
    root = ET.fromstring(feed.content)
    ch = root.find("channel")
    assert ch.find("itunes:owner/itunes:email", ns).text == "podcast@afd-monitor.de"
    assert ch.find("itunes:image", ns).get("href") == "https://afd-monitor.de/static/podcast/cover.jpg"
    assert ch.find("itunes:category", ns).get("text") == "News" and ch.find("podcast:guid", ns).text
    item = ch.find("item")
    enc = item.find("enclosure")
    assert enc.get("url") == f"https://afd-monitor.de/podcast/audio/{name}"
    assert int(enc.get("length")) == dateien[0].stat().st_size and enc.get("type") == "audio/mpeg"
    assert 9 <= int(item.find("itunes:duration", ns).text) <= 11
    assert item.find("podcast:transcript", ns).get("url").endswith(f"/podcast/{SLUG}/transkript.txt")

    # Byte-Ranges (Apple verlangt sie), HEAD, ungueltige Bereiche
    size = dateien[0].stat().st_size
    r = c.get(f"/podcast/audio/{name}", headers={"Range": "bytes=0-99"})
    assert r.status_code == 206 and len(r.content) == 100 and r.headers["content-range"] == f"bytes 0-99/{size}"
    r = c.get(f"/podcast/audio/{name}", headers={"Range": "bytes=-50"})
    assert r.status_code == 206 and r.content == dateien[0].read_bytes()[-50:]
    assert c.get(f"/podcast/audio/{name}", headers={"Range": f"bytes={size + 5}-"}).status_code == 416
    r = c.head(f"/podcast/audio/{name}")
    assert r.status_code == 200 and r.headers["content-length"] == str(size) and r.headers["accept-ranges"] == "bytes"
    assert c.get(f"/podcast/audio/{name}").content == dateien[0].read_bytes()
    assert c.get("/podcast/audio/..%2F..%2Fetc%2Fpasswd").status_code == 404

    # Neue Aufnahme ersetzt die alte Datei
    c.post(f"/admin/redaktion/podcast/{SLUG}/audio", files={"audio": ("neu.mp3", _mp3(12, tags=False), "audio/mpeg")})
    neu = list(ordner.glob("*.mp3"))
    assert len(neu) == 1 and neu[0].name != name and c.get(f"/podcast/audio/{name}").status_code == 404

    # Zurueckziehen und Loeschen
    c.post(f"/admin/redaktion/podcast/{SLUG}", data={"aktion": "zurueckziehen"})
    assert c.get(f"/podcast/{SLUG}").status_code == 404 and "<item>" not in c.get("/podcast/feed.xml").text
    c.post(f"/admin/redaktion/podcast/{SLUG}", data={"aktion": "loeschen"})
    assert not list(ordner.glob("*.mp3")) and c.get(f"/admin/redaktion/podcast/{SLUG}").status_code == 404


def test_upload_limit_and_menu_switch(env, monkeypatch):
    c, S, ordner = env
    from app.config import get_settings
    c.post("/admin/redaktion/podcast/neu", data={"datum": MONTAG.isoformat()})
    monkeypatch.setattr(get_settings(), "podcast_max_mb", 0)
    r = c.post(f"/admin/redaktion/podcast/{SLUG}/audio", files={"audio": ("a.mp3", _mp3(), "audio/mpeg")},
               follow_redirects=False)
    assert "audiofehler" in r.headers["location"] and not list(ordner.glob("*"))
    assert 'href="/podcast"' not in c.get("/admin/redaktion").text.split("<main", 1)[0]
    monkeypatch.setattr(get_settings(), "podcast_enabled", True)
    assert 'href="/podcast"' in c.get("/admin/redaktion").text.split("<main", 1)[0]
