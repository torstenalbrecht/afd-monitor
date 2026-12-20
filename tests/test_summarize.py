import os
from datetime import datetime, timedelta, timezone

import pytest

os.environ.setdefault("DATABASE_URL", "sqlite://")
os.environ.setdefault("REDIS_URL", "redis://localhost:6379/0")

NOW = datetime.now(timezone.utc)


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


def _post(k, ch, age_h, source="presse"):
    from app import models as m
    return m.Post(source=source, source_id=str(k), channel_or_account=ch, text=f"Text {k}",
                  published_at=NOW - timedelta(hours=age_h), content_hash=f"h{k}")


@pytest.fixture()
def fake_llm(monkeypatch):
    from app.pipeline import summarize as S
    calls = []

    def fake(reqs):
        calls.extend(reqs)
        return {r["custom_id"]: "Zusammenfassung" for r in reqs}
    monkeypatch.setattr(S, "submit_and_wait", fake)
    monkeypatch.setattr(S, "run_anthropic_direct", lambda reqs, **kw: {})   # Sofort-Aufruf liefert nichts -> Batch
    return calls


def test_only_recent_posts_in_todays_summary_and_missed_days_caught_up(db, fake_llm):
    from app.pipeline import summarize as S
    from app import models as m
    # Pipeline fiel aus: Beitraege der letzten 9 Tage ohne Zusammenfassung, dazu ein ganz alter
    db.add_all([_post(1, "a", 2), _post(2, "a", 5),            # heute
                _post(3, "a", 24 * 3 + 1), _post(4, "b", 24 * 5 + 1),   # verpasste Tage
                _post(5, "a", 24 * 30)])                        # zu alt -> ignoriert
    db.commit()
    created = S.generate_daily_summaries(db)
    by_date = {s.summary_date: s.post_count for s in created}
    today = NOW.date()
    assert by_date[today] == 2
    assert len(created) == 3                                    # heute + 2 verpasste Tage
    assert all((today - d).days <= S.CATCHUP_DAYS for d in by_date)
    ids = {i.post_id for i in db.query(m.SummaryItem)}
    old = db.query(m.Post).filter_by(source_id="5").one().id
    assert old not in ids                                       # 30 Tage alt: nie zusammengefasst
    # Prompt: heutige Presseschau nennt "24 Stunden", verpasste Tage ihr Datum
    texts = [r["messages"][0]["content"] for r in fake_llm]
    assert sum("letzten 24 Stunden" in t for t in texts) == 1
    assert sum("Beitraege vom" in t for t in texts) == 2


def test_no_second_summary_for_a_past_day_that_already_exists(db, fake_llm):
    from app.pipeline import summarize as S
    from app import models as m
    day = (NOW - timedelta(hours=40)).date()
    db.add(m.DailySummary(summary_date=day, bundesland=None, post_count=1, summary_text="vorhanden"))
    db.add(_post(1, "a", 40))
    db.commit()
    assert S.generate_daily_summaries(db) == []
    assert fake_llm == []


def test_select_posts_keeps_newest_and_does_not_let_one_channel_crowd_out(db):
    from app.pipeline import summarize as S
    flood = [_post(i, "drucksachen", 1, source="bundestag") for i in range(30)]
    news = [_post(100 + i, "taz", 2 + i) for i in range(5)]
    chosen = S.select_posts(flood + news, limit=10)
    chans = [p.channel_or_account for p in chosen]
    assert len(chosen) == 10 and chans.count("taz") == 5 and chans.count("drucksachen") == 5
    # Bei Ueberschuss je Kanal gewinnen die neuesten
    many = [_post(200 + i, "x", 100 - i) for i in range(20)]
    newest = S.select_posts(many, limit=5)
    assert {p.source_id for p in newest} == {str(200 + i) for i in range(15, 20)}
    # Ausgabe chronologisch
    times = [p.published_at for p in chosen]
    assert times == sorted(times)


def test_repair_deletes_summary_and_releases_posts(db, fake_llm):
    from app.pipeline import summarize as S
    from app import models as m
    from app.summary_repair import delete_summary
    db.add_all([_post(1, "a", 2), _post(2, "a", 3)])
    db.commit()
    s1 = S.generate_daily_summaries(db)[0]
    assert db.query(m.SummaryItem).count() == 2
    assert delete_summary(db, s1.summary_date) == 1
    assert db.query(m.SummaryItem).count() == 0 and db.query(m.DailySummary).count() == 0
    assert db.query(m.Post).count() == 2                       # Beitraege bleiben
    assert len(S.generate_daily_summaries(db)) == 1             # und werden neu zusammengefasst


def test_repair_all_scopes_includes_laender(db, fake_llm):
    from app.pipeline import summarize as S
    from app import models as m
    from app.summary_repair import delete_summary, scopes_for
    p1, p2 = _post(1, "a", 2), _post(2, "b", 3)
    p2.bundesland = "BY"
    db.add_all([p1, p2])
    db.commit()
    S.generate_daily_summaries(db, bundeslaender=[None, "BY"])
    day = NOW.date()
    assert scopes_for(db, day) == [None, "BY"]
    assert delete_summary(db, day) == 1 and scopes_for(db, day) == ["BY"]       # nur Bund
    assert delete_summary(db, day, all_scopes=True) == 1 and scopes_for(db, day) == []
    assert db.query(m.SummaryItem).count() >= 0


def test_list_summaries_shows_post_range(db, fake_llm):
    from app.pipeline import summarize as S
    from app.summary_repair import list_summaries
    db.add_all([_post(1, "a", 2), _post(2, "a", 5)])
    db.commit()
    S.generate_daily_summaries(db)
    rows = list_summaries(db, 3)
    assert len(rows) == 1 and rows[0][1] is None and rows[0][2] == 2 and rows[0][4] is not None


def test_repair_date_range_only_bund(db, fake_llm):
    from datetime import timedelta as td
    from app import models as m
    from app.summary_repair import delete_summary, scopes_for
    d = NOW.date()
    for k in range(4):
        db.add(m.DailySummary(summary_date=d - td(days=k), bundesland=None, post_count=1, summary_text="x"))
    db.add(m.DailySummary(summary_date=d - td(days=1), bundesland="BY", post_count=1, summary_text="y"))
    db.commit()
    assert delete_summary(db, d - td(days=1), from_day=d - td(days=3)) == 3            # nur Bund, 3 Tage
    assert db.query(m.DailySummary).filter_by(bundesland=None).count() == 1           # heute bleibt
    assert db.query(m.DailySummary).filter_by(bundesland="BY").count() == 1           # Land bleibt
    assert scopes_for(db, d, d - td(days=3)) == [None, "BY"]


def test_priority_campaigns_overview_and_total(db, fake_llm, monkeypatch):
    from app.pipeline import summarize as S
    from app import models as m
    monkeypatch.setattr(S, "MAX_POSTS_IN_PROMPT", 20)
    camp = "Die Regierung verschweigt die wahren Zahlen zur Migration. Teilen, bevor es gelöscht wird!"
    posts = [_post(i, f"kanal{i % 7}", 1 + i * 0.01) for i in range(200)]               # Masse
    for k in range(12):                                                                  # Kampagne auf 12 Kanaelen
        p = _post(1000 + k, f"camp{k}", 3, source="telegram"); p.text = camp; posts.append(p)
    hot = _post(2000, "kanal0", 20); hot.agent_relevant = True; hot.text = "Aufruf zur Gewalt gegen Journalisten"
    hot.matched_keywords = "gewalt, presse"
    posts.append(hot)
    db.add_all(posts)
    db.commit()
    s = S.generate_daily_summaries(db)[0]
    prompt = fake_llm[0]["messages"][0]["content"]
    assert "## Ueberblick (alle 213 Beitraege)" in prompt and "gewalt (1)" in prompt
    assert "Wortgleiche Kampagnen (auf mehreren Kanaelen): 1, groesste: 12 Kanaele" in prompt
    assert prompt.count(camp[:60]) == 2                    # einmal im Ueberblick, einmal im Wortlaut (nicht 12x)
    assert "[wortgleich auf 12 Kanaelen]" in prompt
    assert "Aufruf zur Gewalt" in prompt                   # auffaelliger Beitrag trotz Alter dabei
    assert s.total_count == 213
    assert s.post_count == 20 - 1 + 12                     # 20 Texte, die Kampagne deckt 12 Beitraege ab
    assert db.query(m.SummaryItem).count() == s.post_count
    assert "Wortgleich" in S.SYSTEM_PROMPT or "wortgleich" in S.SYSTEM_PROMPT


def test_limits_smaller_with_ollama(monkeypatch):
    from app.pipeline import summarize as S
    from app.config import get_settings
    monkeypatch.setattr(get_settings(), "llm_provider", "ollama")
    assert S.limits() == (S.OLLAMA_MAX_POSTS, min(S.MAX_CHARS_PER_POST, S.OLLAMA_MAX_CHARS))
    monkeypatch.setattr(get_settings(), "llm_provider", "anthropic")
    assert S.limits() == (S.MAX_POSTS_IN_PROMPT, S.MAX_CHARS_PER_POST)


def test_summary_page_shows_total(db, monkeypatch):
    from fastapi.testclient import TestClient
    from sqlalchemy.orm import sessionmaker
    from app import main, models as m
    db.add(m.DailySummary(summary_date=NOW.date(), bundesland=None, post_count=310, total_count=1512, summary_text="x"))
    db.commit()
    monkeypatch.setattr(main, "SessionLocal", sessionmaker(bind=db.get_bind()))
    r = TestClient(main.app).get(f"/summaries/{NOW.date().isoformat()}")
    assert "1.512 Beiträge" in r.text and "davon 310 im Wortlaut" in r.text and "#presseschau" in r.text
    meth = TestClient(main.app).get("/methodik").text
    assert 'id="presseschau"' in meth and "bis zu 300 Texte" in meth.replace("\n", " ").replace("  ", " ")


def test_direct_first_then_batch_and_incomplete_raises(db, monkeypatch):
    from app.pipeline import summarize as S
    from app.config import get_settings
    monkeypatch.setattr(get_settings(), "llm_provider", "anthropic")
    direct_calls, batch_calls = [], []

    def direct(reqs, **kw):
        direct_calls.extend(reqs)
        return {r["custom_id"]: "Direkt" for r in reqs[:1]}          # nur die erste klappt sofort

    def batch(reqs):
        batch_calls.extend(reqs)
        return {}                                                     # Batch: Timeout
    monkeypatch.setattr(S, "run_anthropic_direct", direct)
    monkeypatch.setattr(S, "submit_and_wait", batch)
    p1, p2 = _post(1, "a", 2), _post(2, "b", 3)
    p2.bundesland = "BY"
    db.add_all([p1, p2])
    db.commit()
    import pytest
    with pytest.raises(S.SummaryIncomplete):
        S.generate_daily_summaries(db, bundeslaender=[None, "BY"])
    assert len(direct_calls) == 2 and len(batch_calls) == 1          # nur der Rest geht in den Batch
    from app import models as m
    assert db.query(m.DailySummary).execution_options(entwuerfe=True).count() == 1   # was klappte, ist gespeichert (als Entwurf)


def test_ollama_still_uses_submit_and_wait(db, fake_llm, monkeypatch):
    from app.pipeline import summarize as S
    from app.config import get_settings
    monkeypatch.setattr(get_settings(), "llm_provider", "ollama")
    monkeypatch.setattr(S, "run_anthropic_direct", lambda *a, **k: (_ for _ in ()).throw(AssertionError("nicht direkt")))
    db.add(_post(1, "a", 2))
    db.commit()
    assert len(S.generate_daily_summaries(db)) == 1 and len(fake_llm) == 1
