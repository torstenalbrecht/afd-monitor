import os
import random
import time
from datetime import datetime, timedelta, timezone

import pytest

os.environ.setdefault("DATABASE_URL", "sqlite://")
os.environ.setdefault("REDIS_URL", "redis://localhost:6379/0")

from app.pipeline import narratives as N

T0 = datetime(2026, 9, 30, 8, 0, tzinfo=timezone.utc)


def it(i, text, ch, mins=0, source="telegram"):
    return N.Item(id=str(i), text=text, channel=f"{source}:{ch}", published_at=T0 + timedelta(minutes=mins),
                  url=f"https://t.me/{ch}/{i}", source=source)


ENERGIE = [
    "Die Bundesregierung vernichtet mit dem Heizungsgesetz die Ersparnisse der Hausbesitzer, Wärmepumpen kosten Zehntausende Euro",
    "Heizungsgesetz: Hausbesitzer werden enteignet, die teuren Wärmepumpen ruinieren die Ersparnisse ganzer Familien",
    "Wärmepumpen Pflicht ruiniert Hausbesitzer - das Heizungsgesetz der Regierung vernichtet Ersparnisse und Altersvorsorge",
    "Skandal um das Heizungsgesetz: Hausbesitzer sollen Zehntausende Euro für Wärmepumpen zahlen, Ersparnisse weg",
]
GRENZE = [
    "Die Zahl der Grenzübertritte steigt weiter, Bundespolizei fordert Zurückweisungen an den deutschen Außengrenzen endlich umzusetzen",
    "Bundespolizei meldet mehr illegale Grenzübertritte: Zurückweisungen an den Außengrenzen müssen sofort umgesetzt werden",
    "Illegale Grenzübertritte nehmen zu - Grenzschutz und Zurückweisungen an der Außengrenze sind überfällig, sagt die Bundespolizei",
]


def test_tokenize_drops_stopwords_urls_and_folds():
    t = N.tokenize("Die Bundesregierung ÜBER https://x.de/abc Wärmepumpen und Heizungen")
    assert "die" not in t and not any("http" in x for x in t)
    assert any(x.startswith("waerme") for x in t)
    assert N.tokenize("") == []


def test_clusters_similar_posts_across_channels_and_separates_topics():
    items = []
    for k, t in enumerate(ENERGIE):
        items.append(it(k, t, f"kanal{k}", mins=k * 30))
    for k, t in enumerate(GRENZE):
        items.append(it(10 + k, t, f"grenze{k}", mins=k * 20))
    res = N.select_narratives(N.cluster_items(items))
    assert len(res) == 2
    by = {len(r.items): r for r in res}
    assert set(by) == {4, 3}
    assert any(t.startswith("heizung") or t.startswith("waerme") for t in by[4].terms[:5])
    assert any("grenz" in t or "bundespolizei" in t for t in by[3].terms[:5])


def test_same_channel_only_is_not_a_narrative():
    items = [it(k, t, "einzelkanal", mins=k) for k, t in enumerate(ENERGIE)]
    assert N.select_narratives(N.cluster_items(items)) == []


def test_unrelated_posts_do_not_merge():
    texts = ["Wetterbericht für das Wochenende: Sonne und Regen wechseln sich in Sachsen ab, Temperaturen bis zwanzig Grad",
             "Einladung zum Bürgerdialog im Kulturhaus, Beginn um neunzehn Uhr, Eintritt frei für alle Interessierten Gäste",
             "Fußballverein gewinnt Heimspiel gegen den Tabellenführer, Trainer lobt die geschlossene Mannschaftsleistung sehr"]
    cl = N.cluster_items([it(k, t, f"c{k}", k) for k, t in enumerate(texts)])
    assert len(cl) == 3


def test_trend_and_samples():
    now = T0 + timedelta(hours=5)
    items = [it(k, t, f"kanal{k}", mins=240 + k) for k, t in enumerate(ENERGIE)]
    nv = N.select_narratives(N.cluster_items(items))[0]
    d = N.to_dict(nv, now)
    assert d["rising"] and d["last_24h"] == 4 and d["channel_count"] == 4
    assert len(d["samples"]) == 4 and d["first_channel"] == "telegram:kanal0"
    assert all(len(s["text"]) <= 280 for s in d["samples"])


def test_samples_one_per_channel():
    items = [it(k, ENERGIE[k % 4], "a" if k < 3 else "b", k) for k in range(6)]
    nv = N.select_narratives(N.cluster_items(items), min_posts=3)[0]
    assert sorted(s.channel for s in N._samples(nv)) == ["telegram:a", "telegram:b"]


def test_match_checks():
    items = [it(k, t, f"kanal{k}", k) for k, t in enumerate(ENERGIE)]
    nv = N.select_narratives(N.cluster_items(items))[0]
    checks = [dict(titel="Faktencheck: Das Heizungsgesetz enteignet keine Hausbesitzer", summary="Wärmepumpen kosten weniger, Ersparnisse bleiben",
                   url="https://x/1", quelle="correctiv", bewertung="falsch", published_at=None),
              dict(titel="Fußball-WM: Fake-Video", summary="Stadion", url="https://x/2", quelle="mimikama",
                   bewertung=None, published_at=None)]
    got = N.match_checks(nv, checks)
    assert [c["url"] for c in got] == ["https://x/1"]


def test_performance_5000_posts():
    rnd = random.Random(1)
    vocab = [f"thema{w}wort" for w in range(3000)]
    items = []
    for k in range(5000):
        words = rnd.sample(vocab, 14) + ["irgendwas", "meldet", "schreibt"]
        items.append(it(k, " ".join(words) + " und noch mehr Text zum Füllen", f"c{k % 60}", k))
    for k, t in enumerate(ENERGIE * 3):                      # ein echtes Narrativ im Rauschen
        items.append(it(9000 + k, t, f"n{k}", 6000 + k))
    t0 = time.time()
    res = N.select_narratives(N.cluster_items(items))
    assert time.time() - t0 < 15
    assert any(any(t.startswith(("heizung", "waerme")) for t in r.terms[:5]) for r in res)


# ── DB-Anbindung ─────────────────────────────────────────────────────────────

@pytest.fixture()
def db():
    from sqlalchemy import create_engine, text
    from sqlalchemy.orm import sessionmaker
    from sqlalchemy.pool import StaticPool
    from app import models as m
    from app.db import Base
    eng = create_engine("sqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False})
    Base.metadata.create_all(eng, tables=[m.Post.__table__])
    s = sessionmaker(bind=eng)()
    yield s
    s.close()


def _post(m, k, text, source="telegram", ch="c", age_h=1, filtered=False):
    now = datetime.now(timezone.utc)
    return m.Post(source=source, source_id=str(k), channel_or_account=ch, text=text, published_at=now - timedelta(hours=age_h),
                  content_hash=f"h{k}", is_filtered_out=filtered, url=f"https://t.me/{ch}/{k}")


def test_compute_from_db_filters_sources_and_age(db):
    from app import models as m
    rows = [_post(m, k, t, ch=f"k{k}") for k, t in enumerate(ENERGIE)]
    rows += [_post(m, 50 + k, t, source="presse", ch=f"p{k}") for k, t in enumerate(ENERGIE)]      # Presse: ausgeschlossen
    rows += [_post(m, 60 + k, t, ch=f"alt{k}", age_h=24 * 20) for k, t in enumerate(ENERGIE)]       # zu alt
    rows += [_post(m, 70 + k, t, ch=f"f{k}", filtered=True) for k, t in enumerate(ENERGIE)]         # gefiltert
    rows += [_post(m, 80, "kurz", ch="x")]
    db.add_all(rows); db.commit()
    res = N.compute(db, days=7)
    assert res["analysed_posts"] == 4
    assert len(res["narratives"]) == 1 and res["narratives"][0]["post_count"] == 4
    assert res["narratives"][0]["checks"] == []            # Tabelle faktenchecks fehlt -> kein Absturz


def test_compute_empty(db):
    assert N.compute(db, 7)["narratives"] == []


def test_refresh_throttled(db, monkeypatch):
    N._cache.clear()
    calls = []
    monkeypatch.setattr(N, "compute", lambda d, days: calls.append(1) or {"days": days})
    N.get_cached(db, 7); N.get_cached(db, 7, refresh=True); N.get_cached(db, 7)
    assert len(calls) == 1


def test_routes_render(monkeypatch):
    from fastapi.testclient import TestClient
    from sqlalchemy import create_engine
    from sqlalchemy.orm import sessionmaker
    from sqlalchemy.pool import StaticPool
    from app import main, models as m
    from app.db import Base
    eng = create_engine("sqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False})
    Base.metadata.create_all(eng, tables=[m.Post.__table__])
    Session = sessionmaker(bind=eng)
    monkeypatch.setattr(main, "SessionLocal", Session)
    N._cache.clear()
    s = Session()
    s.add_all([_post(m, k, t, ch=f"k{k}") for k, t in enumerate(ENERGIE)])
    s.add(_post(m, 99, "<script>alert(1)</script> Heizungsgesetz Hausbesitzer Wärmepumpen Ersparnisse Zehntausend", ch="xss"))
    s.commit(); s.close()
    c = TestClient(main.app)
    r = c.get("/narrative?tage=7")
    assert r.status_code == 200 and "Heizungsgesetz" in r.text or "heizungsgesetz" in r.text
    assert "<script>alert(1)" not in r.text                     # Jinja-Autoescape
    j = c.get("/api/v1/narrative?tage=7").json()
    assert j["narratives"] and j["narratives"][0]["channel_count"] >= 4
    assert c.get("/narrative?tage=999").status_code == 200       # ungueltiger Wert faellt auf 7 zurueck
