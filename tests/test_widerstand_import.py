import os
from datetime import date, datetime

import pytest

os.environ.setdefault("DATABASE_URL", "sqlite://")
os.environ.setdefault("REDIS_URL", "redis://localhost:6379/0")

from app.widerstand_import import parse_listing, parse_nominatim

HTML = """<html><head><title>Demo-Termine heute, 29. September 2026: Wann und wo</title></head><body>
<h1>Demo-Termine heute, 29. September 2026: Wann und wo gibt's Demos gegen AfD</h1>
<script>var x = "12.00 Uhr | Fake, Skript | nicht zaehlen";</script>
<h2>Dienstag, 29. September 2026</h2>
<p>18.00 Uhr | Achern, Illenauer Werkstätten |OMA-Treffen<br>
14.00 Uhr | Stuttgart, Rotebühlplatz |7. Trans-Pride</p>
<h2>Mittwoch, 30. September</h2>
<p>11.00 Uhr | Nürnberg, Kornmarkt | Solidarität statt Kahlschlag!<br>
19:30 Uhr | Bonn | Kundgebung ohne Treffpunkt<br>
ganztägig | Berlin, Mitte | kaputte Zeile | mit Uhr und Pipes<br>
25.99 Uhr | Quatsch | Uhrzeit ungueltig</p>
<h3>03.10.2026</h3>
<ul><li>12.00 Uhr | Frankfurt (Oder), Marktplatz | Tag der Einheit</li></ul>
</body></html>"""


def test_parse_listing():
    demos, skipped = parse_listing(HTML, today=date(2026, 9, 29))
    got = {(d.starts_at.strftime("%Y-%m-%d %H:%M"), d.city, d.meeting_point, d.title) for d in demos}
    assert got == {
        ("2026-09-29 18:00", "Achern", "Illenauer Werkstätten", "OMA-Treffen"),
        ("2026-09-29 14:00", "Stuttgart", "Rotebühlplatz", "7. Trans-Pride"),
        ("2026-09-30 11:00", "Nürnberg", "Kornmarkt", "Solidarität statt Kahlschlag!"),
        ("2026-09-30 19:30", "Bonn", None, "Kundgebung ohne Treffpunkt"),
        ("2026-10-03 12:00", "Frankfurt", "Marktplatz", "Tag der Einheit"),
    }
    assert skipped == 2   # "kaputte Zeile" und "25.99 Uhr" enthalten "Uhr" + "|", sind aber nicht lesbar
    assert all(d.starts_at.tzinfo is not None for d in demos)


def test_script_content_ignored():
    demos, _ = parse_listing(HTML, today=date(2026, 9, 29))
    assert not any(d.city == "Fake" for d in demos)


def test_no_match_returns_empty():
    demos, skipped = parse_listing("<html><body><p>Nichts hier</p></body></html>", today=date(2026, 9, 29))
    assert demos == [] and skipped == 0


def test_parse_nominatim():
    ok = [{"lat": "48.65", "lon": "8.03", "address": {"state": "Baden-Württemberg", "country_code": "de"}}]
    assert parse_nominatim(ok) == (48.65, 8.03, "BW")
    assert parse_nominatim([{"lat": "1", "lon": "2", "address": {"country_code": "at"}}]) is None
    assert parse_nominatim([]) is None


@pytest.fixture()
def db():
    from sqlalchemy import create_engine
    from sqlalchemy.orm import sessionmaker
    from app.db import Base
    from app.models import Demonstration
    eng = create_engine("sqlite://")
    Base.metadata.create_all(eng, tables=[Demonstration.__table__])
    s = sessionmaker(bind=eng)()
    yield s
    s.close()


def test_store_dedupe_and_status(db):
    from datetime import timedelta, timezone
    from app.models import Demonstration
    from app.widerstand_import import ParsedDemo, store
    t = (datetime.now(timezone.utc) + timedelta(days=3)).replace(second=0, microsecond=0)
    demos = [ParsedDemo(t, "Dresden", "Altmarkt", "A"), ParsedDemo(t, "Kleinstadt", None, "B"),
             ParsedDemo(t - timedelta(days=30), "Dresden", None, "alt")]
    geo = lambda c: (51.05, 13.74, "SN") if c == "Dresden" else None  # noqa: E731
    s1 = store(db, demos, "news.de", "https://news.de/x", geo)
    assert s1 == {"neu": 2, "bekannt": 0, "vergangen": 1, "ohne_koordinaten": 1}
    s2 = store(db, demos, "news.de", "https://news.de/x", geo)           # zweiter Lauf: nichts Neues
    assert s2["neu"] == 0 and s2["bekannt"] == 2
    rows = {d.city: d for d in db.query(Demonstration)}
    assert rows["Dresden"].status == "pending" and rows["Dresden"].url == "https://news.de/x"
    assert "news.de" in rows["Dresden"].description and rows["Kleinstadt"].lat is None


def test_store_approve_only_with_coordinates(db):
    from datetime import timedelta, timezone
    from app.models import Demonstration
    from app.widerstand_import import ParsedDemo, store
    t = (datetime.now(timezone.utc) + timedelta(days=2)).replace(second=0, microsecond=0)
    geo = lambda c: (1.0, 2.0, "SN") if c == "Mit" else None  # noqa: E731
    store(db, [ParsedDemo(t, "Mit", None, "x"), ParsedDemo(t, "Ohne", None, "y")], "q", "https://q", geo, approve=True)
    st = {d.city: d.status for d in db.query(Demonstration)}
    assert st == {"Mit": "approved", "Ohne": "pending"}


def test_store_dry_run(db):
    from datetime import timedelta
    from zoneinfo import ZoneInfo
    from app.models import Demonstration
    from app.widerstand_import import ParsedDemo, store
    t = datetime.now(ZoneInfo("Europe/Berlin")) + timedelta(days=2)
    store(db, [ParsedDemo(t, "X", None, "y")], "q", "https://q", lambda c: None, dry_run=True)
    assert db.query(Demonstration).count() == 0


def test_jsonld_events():
    from app.widerstand_import import parse_jsonld_events
    html = '''<html><script type="application/ld+json">{"@context":"https://schema.org","@graph":[
      {"@type":"Event","name":"Demo gegen Rechts","startDate":"2026-10-10T15:00:00+02:00",
       "location":{"@type":"Place","name":"Marktplatz","address":{"addressLocality":"Dresden"}},
       "url":"/aktionen/dresden/","organizer":{"@type":"Organization","name":"Bündnis X"}},
      {"@type":"WebPage","name":"x"},
      {"@type":"SocialEvent","name":"Ohne Ort","startDate":"2026-10-11"}]}</script>
      <script type="application/ld+json">kaputt{</script></html>'''
    ev = parse_jsonld_events(html, "https://q.org/aktionen/")
    assert len(ev) == 1
    d = ev[0]
    assert (d.city, d.meeting_point, d.title, d.organizer) == ("Dresden", "Marktplatz", "Demo gegen Rechts", "Bündnis X")
    assert d.url == "https://q.org/aktionen/dresden/" and d.starts_at.hour == 15
    assert parse_jsonld_events("", "") == []
