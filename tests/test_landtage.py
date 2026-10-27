import os
from datetime import datetime, timezone

os.environ.setdefault("DATABASE_URL", "sqlite://")
os.environ.setdefault("REDIS_URL", "redis://localhost:6379/0")
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool


def _client(monkeypatch):
    from fastapi.testclient import TestClient
    from app import main, models  # noqa: F401
    from app.db import Base
    eng = create_engine("sqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False})
    Base.metadata.create_all(eng)
    S = sessionmaker(bind=eng)
    monkeypatch.setattr(main, "SessionLocal", S)
    return TestClient(main.app), S()


def test_feeds_sane():
    from app.collectors.landtag_collector import LANDTAG_FEEDS
    from app.refdata.cities import BUNDESLAENDER
    codes = set(BUNDESLAENDER.values())
    covered = {f["bundesland"] for f in LANDTAG_FEEDS}
    assert covered == codes - {"BE"} | {"BE"} and len(covered) == 16          # alle 16 Laender aufgefuehrt
    assert all(f["source"] == "landtag_" + f["bundesland"].lower() for f in LANDTAG_FEEDS)
    with_url = {f["bundesland"] for f in LANDTAG_FEEDS if f["url"]}
    assert {"BY", "BE", "BB", "BW", "NI", "SH", "ST"} <= with_url


def test_landtage_page_and_menu(monkeypatch):
    from app import models as m
    c, db = _client(monkeypatch)
    db.add(m.Post(source="landtag_ni", source_id="1", channel_or_account="Niedersächsischer Landtag (Drucksachen)",
                  bundesland="NI", text="Antrag der AfD-Fraktion", url="https://x/1", published_at=datetime.now(timezone.utc),
                  content_hash="a", is_filtered_out=False))
    db.add(m.Post(source="telegram", source_id="2", channel_or_account="x", bundesland="NI", text="nein",
                  published_at=datetime.now(timezone.utc), content_hash="b", is_filtered_out=False))
    db.commit()
    r = c.get("/landtage")
    assert r.status_code == 200 and "Antrag der AfD-Fraktion" in r.text and "nein" not in r.text.split("<h1>")[1]
    assert 'href="/landtage"' in r.text                                      # Menue
    assert "Niedersachsen (1)" in r.text.replace("\n", " ").replace("  ", " ") or "Niedersachsen" in r.text
    assert "Antrag der AfD" in c.get("/landtage?land=ni").text
    r = c.get("/landtage?land=BY")
    assert r.status_code == 200 and "Antrag der AfD" not in r.text
    assert c.get("/landtage?land=%27x").status_code == 200                    # ungueltiger Wert -> Alle
    assert c.get("/landtage?land=HH").text.count("kein RSS-Feed angebunden") >= 1
    assert "Allow: /landtage" in c.get("/robots.txt").text


def test_discover_feed_urls():
    from app.collectors.landtag_collector import discover_feed_urls
    html = ('<head><link rel="alternate" type="application/rss+xml" href="/feeds/a.xml?x=1&amp;y=2">'
            '<link rel="stylesheet" href="/s.css"></head><body><a href="/rss/presse">RSS</a>'
            '<a href="/doc.pdf">x</a><a href="/impressum">i</a></body>')
    got = discover_feed_urls(html, "https://l.de/seite")
    assert got == ["https://l.de/feeds/a.xml?x=1&y=2", "https://l.de/rss/presse"]
    assert discover_feed_urls("", "https://l.de/") == []


def test_html_page_falls_back_to_discovered_feed(monkeypatch):
    from types import SimpleNamespace
    from app.collectors import landtag_collector as L
    empty = {"entries": []}
    good = {"entries": [{"title": "AfD Antrag"}]}
    monkeypatch.setattr(L.feedparser, "parse", lambda u, **k: good if u.endswith("real.xml") else empty)
    page = '<html><link rel="alternate" type="application/rss+xml" href="/real.xml"></html>'
    monkeypatch.setattr(L, "_fetch", lambda u: SimpleNamespace(headers={"content-type": "text/html"}, text=page, url=u))
    assert L._parse_with_discovery({"name": "T", "url": "https://l.de/seite"}) is good
    monkeypatch.setattr(L, "_fetch", lambda u: (_ for _ in ()).throw(RuntimeError("netz")))
    assert L._parse_with_discovery({"name": "T", "url": "https://l.de/seite"}) == empty     # kein Absturz


RAW = ('[Brandenburgischer Landtag (Drucksachen)] Extremismus - Mutmaßlicher IS-Anhänger <br /> Kleine Anfrage 1316 '
       'Fabian Jank (AfD) Drucksache 8/3478 30.09.2026 (7 S.) <a href="https://x.de/3478.pdf?a=1&amp;b=2" '
       'target="_blank" title="Gesamtdokument">PDF</a>')


def test_textclean():
    from app.textclean import html_to_text, links
    t = html_to_text(RAW)
    assert "<" not in t and "href" not in t and "target" not in t and "\n" in t and t.endswith("PDF")
    assert "Mutmaßlicher IS-Anhänger" in t and "Kleine Anfrage 1316" in t
    assert links(RAW) == [("PDF", "https://x.de/3478.pdf?a=1&b=2")]
    assert html_to_text("Normal & gut, 3 < 5") == "Normal & gut, 3 < 5"              # kein HTML -> unveraendert
    assert html_to_text("a &amp; b") == "a & b" and html_to_text(None) == ""


def test_landtage_page_renders_html_feed_text(monkeypatch):
    from app import models as m
    c, db = _client(monkeypatch)
    db.add(m.Post(source="landtag_bb", source_id="1", channel_or_account="X", bundesland="BB", text=RAW,
                  url="https://x.de/eintrag", published_at=datetime.now(timezone.utc), content_hash="z",
                  is_filtered_out=False))
    db.commit()
    body = c.get("/landtage").text
    assert "&lt;br" not in body and "&lt;a href" not in body and "target=&quot;" not in body
    assert 'href="https://x.de/3478.pdf?a=1&amp;b=2"' in body and "Mutmaßlicher IS-Anhänger" in body


def test_safe_headline_blocks_foreign_html():
    from app.textclean import safe_headline
    h = safe_headline('Antrag <b>AfD</b> <script>alert(1)</script> <img src=x onerror=alert(2)> a &amp; b <br />Ende')
    out = str(h)
    assert "<b>AfD</b>" in out and "<script" not in out and "<img" not in out and "onerror" not in out.replace("alert(2)", "") or "<" not in out.replace("<b>", "").replace("</b>", "")
    assert "<script" not in out and "<img" not in out and "<br" not in out
    assert "a &amp; b" in out and "<b>AfD</b>" in out


def test_sanitize_xml_and_error_excerpt():
    import feedparser
    from app.collectors.landtag_collector import error_excerpt, sanitize_xml
    broken = ('<?xml version="1.0" encoding="UTF-8"?><rss version="2.0"><channel><title>x</title>'
              '<item><title>Haushalt &amp; Co & Mehr&nbsp;Text \x0b</title><link>https://a.de/1</link>'
              '<description>Preis & Leistung &ouml;ffentlich</description></item></channel></rss>')
    fixed = sanitize_xml(broken)
    assert "\x0b" not in fixed and "& Leistung" not in fixed          # Steuerzeichen weg, nacktes & maskiert
    entries = feedparser.parse(fixed).entries
    assert len(entries) == 1 and "öffentlich" in entries[0].summary
    text = "zeile1\nzeile2 mit <kaputt & stelle> hier"
    assert "kaputt" in error_excerpt(text, "<unknown>:2:15: not well-formed (invalid token)")
    assert error_excerpt(text, "irgendwas") == "" and error_excerpt(text, "<unknown>:9:1: x") == ""
