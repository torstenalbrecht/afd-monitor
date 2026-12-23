"""Jahresbilanz: Zaehlungen pro Jahr (ohne herausgefilterte Beitraege, ohne Presseschau-Entwuerfe), PNG in zwei Formaten."""
import os
from datetime import date, datetime, timezone

os.environ.setdefault("DATABASE_URL", "sqlite://")
os.environ.setdefault("REDIS_URL", "redis://localhost:6379/0")

import pytest


@pytest.fixture()
def db():
    from sqlalchemy import create_engine
    from sqlalchemy.orm import sessionmaker
    from sqlalchemy.pool import StaticPool
    from app import models  # noqa: F401
    from app.db import Base
    eng = create_engine("sqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False})
    Base.metadata.create_all(eng)
    s = sessionmaker(bind=eng)()
    yield s
    s.close()


def _post(m, i, ts, source="telegram", url=None, **kw):
    return m.Post(source=source, source_id=str(i), channel_or_account=f"kanal{i % 3}", text=f"t{i}", url=url,
                  published_at=ts, content_hash=f"h{i}", **kw)


def _seed(db):
    from app import models as m
    utc = timezone.utc
    db.add_all([
        _post(m, 1, datetime(2026, 1, 10, tzinfo=utc)),
        _post(m, 2, datetime(2026, 3, 5, tzinfo=utc), source="rss"),
        _post(m, 3, datetime(2026, 3, 6, tzinfo=utc), source="nitter", url="https://x.example/a/status/1"),
        _post(m, 4, datetime(2026, 12, 31, 23, 30, tzinfo=utc)),                  # in Berlin schon 2027
        _post(m, 5, datetime(2025, 12, 31, 23, 30, tzinfo=utc)),                  # in Berlin schon 2026 (Januar)
        _post(m, 6, datetime(2026, 5, 1, tzinfo=utc), is_filtered_out=True),     # herausgefiltert
        _post(m, 7, datetime(2026, 5, 2, tzinfo=utc), source="bundestag_dip", bundesland="SN"),
        _post(m, 8, datetime(2026, 5, 3, tzinfo=utc), category="umfeld"),
        m.DailySummary(summary_date=date(2026, 2, 1), summary_text="x"),
        m.DailySummary(summary_date=date(2026, 2, 2), summary_text="y", entwurf=True),   # Entwurf zaehlt nicht
        m.DailySummary(summary_date=date(2026, 2, 2), bundesland="SN", summary_text="z"),
        m.CoordinationCluster(content_hash="c", first_seen_at=datetime(2026, 4, 1, tzinfo=utc),
                              last_seen_at=datetime(2026, 4, 2, tzinfo=utc), post_count=5, source_count=3, is_alert=True),
    ])
    db.commit()


def test_collect_counts_one_year_in_berlin_time(db):
    from app import jahresbilanz as J
    _seed(db)
    f = J.collect(db, 2026, stand=date(2026, 12, 23))
    assert f["total"] == 6 and f["umfeld"] == 1                       # 1,2,3,5,7,8; ohne 4 (2027), 6 (gefiltert)
    assert f["monate"][0] == 2 and f["monate"][2] == 2 and f["monate"][4] == 2 and sum(f["monate"]) == 6
    q = dict(f["quellen"])
    assert q["Telegram"] == 3 and q["X"] == 1 and q["Websites"] == 1 and q["Parlamente"] == 1
    assert f["presseschauen"] == 1 and f["presse_laender"] == 1 and f["cluster"] == 1 and f["cluster_alarm"] == 1
    assert f["parlament"] == 1 and f["laender"] == 1 and f["kanaele"] == 3 and f["faktenchecks"] == 0
    labels = [t for _, t in J.kacheln(f)]
    assert "beobachtete Kanäle und Konten" in labels and not any("Faktenchecks" in t for t in labels)  # Null faellt weg
    assert "Umfeld-Medien" in J.untertitel(f) and "Stand 23.12.2026" in J.fussnote(f)
    alt = J.alt_text(f)
    assert alt.startswith("Jahresbilanz 2026 des AfD-Monitors: 6 ") and "Telegram 50 %" in alt


def test_render_both_formats(db):
    from PIL import Image
    import io
    from app import jahresbilanz as J
    _seed(db)
    f = J.collect(db, 2026, stand=date(2026, 12, 23))
    for name, size in J.FORMATE.items():
        png = J.render(f, name)
        assert png[:8] == b"\x89PNG\r\n\x1a\n" and Image.open(io.BytesIO(png)).size == size


def test_cli_writes_pngs_and_alt_text(db, tmp_path, monkeypatch):
    from app import jahresbilanz as J
    _seed(db)
    monkeypatch.setattr(J, "_session", lambda: db)
    monkeypatch.setattr(db, "close", lambda: None)
    assert J.main(["2026", "--out", str(tmp_path)]) == 0
    names = sorted(p.name for p in tmp_path.iterdir())
    assert names == ["afd-monitor-jahresbilanz-2026-alt.txt", "afd-monitor-jahresbilanz-2026-hoch.png",
                     "afd-monitor-jahresbilanz-2026-quer.png"]
