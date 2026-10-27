import os
import xml.etree.ElementTree as ET
from datetime import date, datetime, timezone

import pytest

os.environ.setdefault("DATABASE_URL", "sqlite://")
os.environ.setdefault("REDIS_URL", "redis://localhost:6379/0")

from app.seo import Entry, build_sitemap

NS = {"s": "http://www.sitemaps.org/schemas/sitemap/0.9"}


def parse(xml):
    root = ET.fromstring(xml.encode("utf-8"))   # wirft bei kaputtem XML
    return {u.find("s:loc", NS).text: (u.find("s:lastmod", NS).text if u.find("s:lastmod", NS) is not None else None)
            for u in root.findall("s:url", NS)}


def test_build_valid_xml_dedupe_escape():
    xml = build_sitemap([Entry("/", date(2026, 9, 30)), Entry("/", date(2020, 1, 1)),
                         Entry("/persons/a&b"), Entry("/x", None)], site="https://example.org")
    got = parse(xml)
    assert got == {"https://example.org/": "2026-09-30", "https://example.org/persons/a&b": None,
                   "https://example.org/x": None}
    assert "&amp;" in xml and xml.startswith('<?xml version="1.0" encoding="UTF-8"?>')


@pytest.fixture()
def db():
    from sqlalchemy import create_engine
    from sqlalchemy.orm import sessionmaker
    from app.db import Base
    from app import models as m
    eng = create_engine("sqlite://")
    Base.metadata.create_all(eng, tables=[m.DailySummary.__table__, m.Person.__table__,
                                          m.Demonstration.__table__, m.ChangelogEntry.__table__])
    s = sessionmaker(bind=eng)()
    yield s
    s.close()


def test_collect_entries(db):
    from app import models as m
    from app.seo import collect_entries
    d = datetime(2026, 9, 29, 12, tzinfo=timezone.utc)
    db.add_all([
        m.DailySummary(summary_date=date(2026, 9, 29), bundesland=None, post_count=1, summary_text="x", generated_at=d),
        m.DailySummary(summary_date=date(2026, 9, 29), bundesland="SN", post_count=1, summary_text="x", generated_at=d),  # Laenderauswertung: nicht in Sitemap
        m.Person(name="Max", slug="max", active=True, updated_at=d),
        m.Person(name="Inaktiv", slug="weg", active=False, updated_at=d),
        m.Demonstration(title="t", city="c", starts_at=d, status="approved", created_at=datetime(2026, 9, 28, tzinfo=timezone.utc)),
        m.Demonstration(title="t2", city="c", starts_at=d, status="pending", created_at=datetime(2026, 9, 30, tzinfo=timezone.utc)),
        m.ChangelogEntry(version="1", release_date=date(2026, 9, 1), title="t", description="d", category="neu"),
    ])
    db.commit()
    got = {e.path: e.lastmod for e in collect_entries(db)}   # Tabelle 'faktenchecks' fehlt bewusst
    assert got["/summaries/2026-09-29"] == date(2026, 9, 29)
    assert got["/persons/max"] == date(2026, 9, 29) and "/persons/weg" not in got
    assert got["/"] == date(2026, 9, 29) and got["/trends"] == date(2026, 9, 29)
    assert got["/widerstand"] == date(2026, 9, 28)        # nur freigegebene Termine zaehlen
    assert got["/changelog"] == date(2026, 9, 1)
    assert got["/faktenchecks"] is None                    # fehlende Tabelle kippt die Sitemap nicht
    assert got["/bundestag"] is None                       # keine erfundenen lastmod-Werte
    assert sum(1 for p in got if p.startswith("/summaries/")) == 1
    parse(build_sitemap(list(collect_entries(db))))        # Ergebnis ist valides XML


def test_empty_db(db):
    from app.seo import collect_entries
    got = {e.path for e in collect_entries(db)}
    assert "/" in got and "/widerstand" in got
