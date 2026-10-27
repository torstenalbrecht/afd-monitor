import json
import os
from datetime import date, datetime, timedelta, timezone

import pytest

os.environ.setdefault("DATABASE_URL", "sqlite://")
os.environ.setdefault("REDIS_URL", "redis://localhost:6379/0")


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


# ── abgeordnetenwatch ───────────────────────────────────────────────────────

MANDATE = {
    "id": 101, "label": "Erika Muster (Bundestag 2025 - 2029)",
    "parliament_period": {"id": 161, "label": "Bundestag 2025 - 2029"},
    "politician": {"id": 9, "label": "Erika Muster", "abgeordnetenwatch_url": "https://www.abgeordnetenwatch.de/profile/erika-muster"},
    "fraction_membership": [{"label": "AfD seit 25.03.2025", "valid_until": None,
                             "fraction": {"id": 555, "label": "AfD (Bundestag 2025 - 2029)"}}],
}
MANDATE_LEFT = {**MANDATE, "id": 102, "politician": {"id": 10, "label": "Ex Fraktion"},
                "fraction_membership": [{"label": "fraktionslos", "valid_until": None, "fraction": {"id": 1, "label": "fraktionslos (Bundestag 2025 - 2029)"}}]}


class FakeAw:
    def __init__(self):
        self.calls, self.requests = [], 0

    def get(self, path, **params):
        self.calls.append((path, params))
        if path == "parties":
            return {"data": [{"id": 9, "label": "AfD"}]}
        return {"data": []}

    def all(self, path, **params):
        self.calls.append((path, params))
        if path == "candidacies-mandates":
            assert params["politician[entity.party]"] == 9 and params["type"] == "mandate"
            return [MANDATE, MANDATE_LEFT]
        if path == "polls":
            return [{"id": 7001, "label": "Gesetz X", "field_poll_date": date.today().isoformat(),
                     "field_accepted": True, "field_intro": "<p>Worum <b>es</b> geht</p>",
                     "field_legislature": {"id": 161}, "abgeordnetenwatch_url": "https://aw/7001"}]
        if path == "votes":
            assert params == {"poll": 7001, "fraction": 555}
            return [{"id": 1, "vote": "no", "mandate": {"id": 101, "label": "Erika Muster (Bundestag 2025 - 2029)"}},
                    {"id": 2, "vote": "yes", "mandate": {"id": 103, "label": "Max Muster (Bundestag 2025 - 2029)"}}]
        if path == "sidejobs":
            return [{"id": 77, "label": "Geschäftsführerin", "category": 29647, "income_level": "3", "interval": "1",
                     "sidejob_organization": {"label": "Muster GmbH"}, "data_change_date": "2026-10-01"}]
        return []


def test_parliament_of():
    from app.collectors.abgeordnetenwatch import parliament_of
    assert parliament_of("Bundestag 2025 - 2029") == "Bundestag"
    assert parliament_of("Sachsen-Anhalt 2026 - 2031") == "Sachsen-Anhalt"
    assert parliament_of("EU-Parlament 2024 - 2029") == "EU-Parlament"


def test_aw_run_stores_afd_mandates_votes_sidejobs(db):
    from app.collectors import abgeordnetenwatch as A
    from app.models import AwMandate, AwPoll, AwSidejob, AwVote
    res = A.run(db, aw=FakeAw())
    assert res["mandate"] == 1                                         # Fraktionsaustritt faellt raus
    m = db.get(AwMandate, 101)
    assert m.parliament == "Bundestag" and m.fraction_id == 555
    poll = db.get(AwPoll, 7001)
    assert poll.intro == "Worum es geht" and poll.accepted is True
    assert sorted((v.name, v.vote) for v in db.query(AwVote)) == [("Erika Muster", "no"), ("Max Muster", "yes")]
    job = db.get(AwSidejob, 77)
    assert job.income_level == 3 and job.organization == "Muster GmbH" and job.interval == "1"
    # zweiter Lauf: bekannte Abstimmung nicht erneut holen, Nebentaetigkeiten erst nach 7 Tagen wieder
    fake = FakeAw()
    res2 = A.run(db, aw=fake)
    assert res2["abstimmungen_neu"] == 0 and res2["nebentaetigkeiten"] is None
    assert not any(p == "votes" for p, _ in fake.calls)


def test_aw_respects_max_polls(db, monkeypatch):
    from app.collectors import abgeordnetenwatch as A
    from app.config import get_settings
    monkeypatch.setattr(get_settings(), "aw_max_polls_per_run", 0)
    assert A.run(db, aw=FakeAw())["abstimmungen_neu"] == 0


# ── Meta-Werbebibliothek ────────────────────────────────────────────────────

AD = {"id": "123", "page_id": "999", "page_name": "AfD Kreisverband Muster", "bylines": "AfD KV Muster",
      "ad_creative_bodies": ["Wählt uns!", "Wählt uns!"], "ad_creative_link_titles": ["Mehr"],
      "ad_delivery_start_time": "2026-10-01", "ad_delivery_stop_time": "2026-10-08",
      "currency": "EUR", "spend": {"lower_bound": "100", "upper_bound": "499"},
      "impressions": {"lower_bound": "5000", "upper_bound": "9999"}, "publisher_platforms": ["facebook", "instagram"],
      "delivery_by_region": [{"region": "Sachsen", "percentage": "0.2"}, {"region": "Thüringen", "percentage": "0.7"}],
      "ad_snapshot_url": "https://www.facebook.com/ads/archive/render_ad/?id=123&access_token=GEHEIM"}
OPPONENT = {**AD, "id": "456", "page_id": "1", "page_name": "Omas gegen Rechts", "bylines": "Omas e.V."}


class FakeMeta:
    def __init__(self):
        self.calls = []

    def search(self, **params):
        self.calls.append(params)
        return [AD, OPPONENT] if "search_terms" in params else [AD]


def test_meta_filters_opponents_and_never_stores_token(db, monkeypatch):
    from app.collectors import meta_ads as M
    from app.config import get_settings
    from app.models import MetaAd
    monkeypatch.setattr(get_settings(), "meta_ad_page_ids", "999")
    monkeypatch.setattr(get_settings(), "meta_ad_search_terms", "AfD")
    res = M.run(db, client=FakeMeta())
    assert res == {"anzeigen": 1, "neu": 1}                           # Gegenkampagne nicht uebernommen
    from app.models import AppState
    assert json.loads(db.get(AppState, "lastrun:meta_ads").value)["roh"] == 3
    ad = db.get(MetaAd, "123")
    assert ad.spend_min == 100 and ad.spend_max == 499 and ad.body == "Wählt uns!"
    assert json.loads(ad.regions)[0] == ["Thüringen", 0.7]
    assert ad.start_at.date() == date(2026, 10, 1)
    dump = json.dumps({c.name: str(getattr(ad, c.name)) for c in ad.__table__.columns})
    assert "GEHEIM" not in dump and "snapshot" not in dump
    assert M.library_url("123") == "https://www.facebook.com/ads/library/?id=123"


def test_meta_off_without_token(db, monkeypatch):
    from app.collectors import meta_ads as M
    from app.config import get_settings
    monkeypatch.setattr(get_settings(), "meta_ad_library_token", "")
    assert M.run(db)["status"] == "aus"


def test_meta_error_message_hides_token():
    import httpx
    from app.collectors.meta_ads import MetaClient

    def handler(request):
        return httpx.Response(400, json={"error": {"message": "Invalid token GEHEIM123"}})
    c = MetaClient("GEHEIM123", "v26.0", client=httpx.Client(transport=httpx.MockTransport(handler)))
    with pytest.raises(RuntimeError) as e:
        c.search(search_terms="AfD")
    assert "GEHEIM123" not in str(e.value) and "***" in str(e.value)


# ── OParl ───────────────────────────────────────────────────────────────────

ORG_AFD = "https://ris.example/oparl/organization/5"


class FakeOParl:
    def __init__(self):
        self.params = []

    def get(self, url, **params):
        assert url == "https://ris.example/oparl/system"
        return {"body": "https://ris.example/oparl/bodies"}

    def items(self, list_or_url, **params):
        self.params.append((list_or_url, params))
        if list_or_url == "https://ris.example/oparl/bodies":
            return [{"id": "https://ris.example/oparl/body/1", "name": "Stadt Musterstadt",
                     "organization": "https://ris.example/oparl/body/1/orgs", "paper": "https://ris.example/oparl/body/1/papers"}]
        if list_or_url.endswith("/orgs"):
            return [{"id": ORG_AFD, "name": "Fraktion AfD"}, {"id": "https://ris.example/oparl/organization/6", "name": "SPD-Fraktion"}]
        if list_or_url.endswith("/papers"):
            return [
                {"id": "https://ris.example/oparl/paper/1", "name": "Antrag: Gendersprache abschaffen", "reference": "A/2026/1",
                 "paperType": "Antrag", "date": "2026-10-10", "originatorOrganization": [ORG_AFD],
                 "web": "https://ris.example/vo/1", "mainFile": {"accessUrl": "https://ris.example/file/1.pdf"}},
                {"id": "https://ris.example/oparl/paper/2", "name": "Anfrage der AfD-Fraktion zu Asylkosten", "paperType": "Anfrage"},
                {"id": "https://ris.example/oparl/paper/3", "name": "Haushalt 2027", "originatorOrganization": []},
                {"id": "https://ris.example/oparl/paper/4", "name": "Antrag der AfD", "deleted": True},
            ]
        return []


def test_oparl_collects_afd_papers(db):
    from app.collectors import oparl as O
    from app.models import CouncilPaper
    oc = FakeOParl()
    res = O.run(db, endpoints=[("https://ris.example/oparl/system", "NW")], oc=oc)
    assert res == {"neu": 2, "fehler": []}
    papers = {p.name: p for p in db.query(CouncilPaper)}
    a = papers["Antrag: Gendersprache abschaffen"]
    assert a.matched_by == "organization" and a.originator == "Fraktion AfD" and a.bundesland == "NW"
    assert a.paper_date == date(2026, 10, 10) and a.file_url.endswith("1.pdf") and a.body_name == "Stadt Musterstadt"
    assert papers["Anfrage der AfD-Fraktion zu Asylkosten"].matched_by == "text"
    # Folgelauf fragt nur Aenderungen seit dem letzten Lauf ab
    oc2 = FakeOParl()
    O.run(db, endpoints=[("https://ris.example/oparl/system", "NW")], oc=oc2)
    since = next(p for u, p in oc2.params if u.endswith("/papers"))["modified_since"]
    assert datetime.fromisoformat(since) > datetime.now(timezone.utc) - timedelta(minutes=5)


def test_oparl_endpoints_file(tmp_path):
    from app.collectors.oparl import load_endpoints
    f = tmp_path / "e.txt"
    f.write_text("# Kommentar\nhttps://a.example/oparl/system | NW\nhttps://b.example/system\n\n")
    assert load_endpoints(f) == [("https://a.example/oparl/system", "NW"), ("https://b.example/system", None)]


def test_oparl_client_follows_next_links():
    import httpx
    from app.collectors.oparl import OParlClient
    pages = {"https://r.example/l": {"data": [1, 2], "links": {"next": "https://r.example/l?page=2"}},
             "https://r.example/l?page=2": {"data": [3], "links": {}}}

    def handler(request):
        key = str(request.url).replace("?modified_since=x", "")
        return httpx.Response(200, json=pages[key])
    oc = OParlClient(pause=0, client=httpx.Client(transport=httpx.MockTransport(handler)))
    assert oc.items("https://r.example/l", modified_since="x") == [1, 2, 3]


# ── Seiten ──────────────────────────────────────────────────────────────────

def _seed_pages(db):
    from app import models as m
    now = datetime.now(timezone.utc)
    db.add(m.AwPoll(id=1, period_id=161, parliament="Bundestag", title="Gesetz zur Stärkung der Demokratie",
                    poll_date=date(2026, 10, 9), accepted=True, intro="Kurz", aw_url="https://www.abgeordnetenwatch.de/x"))
    db.add_all([m.AwVote(id=i, poll_id=1, mandate_id=i, name=f"MdB {i}", vote="no") for i in range(1, 6)]
               + [m.AwVote(id=9, poll_id=1, mandate_id=9, name="Abweichlerin", vote="yes")])
    db.add(m.AwSidejob(id=1, mandate_id=1, name="MdB 1", label="Aufsichtsrat", organization="X AG", income_level=5, interval="2"))
    db.add(m.MetaAd(id="11", page_id="1", page_name="AfD Muster", body="<script>alert(1)</script> Wählt uns",
                    start_at=now - timedelta(days=3), spend_min=100, spend_max=499, currency="EUR",
                    regions=json.dumps([["Sachsen", 0.8], ["Bayern", 0.2]])))
    db.add(m.CouncilPaper(id="a", oparl_url="https://ris/p/1", body_name="Stadt Muster", name="Antrag: Fahnen weg",
                          paper_type="Antrag", matched_by="organization", originator="AfD-Fraktion",
                          web_url="javascript:alert(1)", paper_date=date(2026, 10, 1)))
    db.commit()


@pytest.fixture()
def client(db, monkeypatch):
    from fastapi.testclient import TestClient
    from app import main
    _seed_pages(db)
    monkeypatch.setattr(main, "get_db", lambda: db)
    monkeypatch.setattr(db, "close", lambda: None)
    return TestClient(main.app)


def test_abstimmungen_page(client):
    r = client.get("/abstimmungen")
    assert r.status_code == 200
    assert "Gesetz zur Stärkung der Demokratie" in r.text and "mehrheitlich: <strong>Nein</strong>" in r.text
    assert "Anders als die Fraktion: Abweichlerin" in r.text
    assert "30.000–50.000 €" in r.text and "jährlich" in r.text


def test_werbung_page_escapes_ad_text(client):
    r = client.get("/werbung")
    assert r.status_code == 200
    assert "<script>alert(1)</script>" not in r.text and "&lt;script&gt;" in r.text
    assert "100–499" in r.text and "Sachsen" in r.text
    assert "https://www.facebook.com/ads/library/?id=11" in r.text


def test_kommunen_page_drops_javascript_links(client):
    r = client.get("/kommunen")
    assert r.status_code == 200
    assert "Antrag: Fahnen weg" in r.text and "eingebracht von AfD-Fraktion" in r.text
    assert "javascript:alert" not in r.text


def test_new_pages_in_nav_and_sitemap(client):
    from app.seo import STATIC_PAGES
    html = client.get("/kommunen").text
    assert 'href="/abstimmungen"' in html and 'href="/werbung"' in html
    assert {"/abstimmungen", "/werbung", "/kommunen"} <= {p for p, _ in STATIC_PAGES}


def test_shipped_endpoint_list_parses():
    from app.collectors.oparl import load_endpoints
    eps = load_endpoints()
    assert len(eps) > 100 and all(u.startswith(("https://", "http://")) and " " not in u for u, _ in eps)
    assert len({u for u, _ in eps}) == len(eps)
    assert dict(eps)["https://buergerinfo.stadt-koeln.de/oparl/system"] == "NW"


def test_oparl_check():
    import httpx
    from app.collectors.oparl import OParlClient, check

    def handler(request):
        if "gut" in str(request.url):
            return httpx.Response(200, json={"type": "https://schema.oparl.org/1.1/System", "name": "Gut"})
        if "html" in str(request.url):
            return httpx.Response(200, json={"type": "irgendwas"})
        return httpx.Response(404)
    oc = OParlClient(pause=0, client=httpx.Client(transport=httpx.MockTransport(handler)))
    res = check([("https://gut.example/system", None), ("https://html.example/s", None), ("https://weg.example/s", None)], oc)
    assert res[0] == ("https://gut.example/system", True, "OParl 1.1, Gut")
    assert res[1][1] is False and "kein OParl-System" in res[1][2]
    assert res[2] == ("https://weg.example/s", False, "HTTP 404")


EU_AD = {"id": "789", "page_id": "999", "page_name": "AfD Kreisverband Muster",
         "ad_creative_bodies": ["Bürgerdialog am Freitag"], "ad_delivery_start_time": "2026-10-15",
         "eu_total_reach": 12345, "target_ages": ["25", "65+"], "target_gender": "All",
         "target_locations": [{"name": "Leipzig", "excluded": False}, {"name": "Dresden", "excluded": False},
                              {"name": "Berlin", "excluded": True}],
         "beneficiary_payers": [{"payer": "AfD KV Muster", "beneficiary": "AfD KV Muster"}]}


def test_meta_eu_ad_row():
    from app.collectors.meta_ads import ad_row
    r = ad_row(EU_AD)
    assert r["spend_min"] is None and r["impressions_min"] == 12345
    assert json.loads(r["regions"]) == [["Leipzig", 0.5], ["Dresden", 0.5]]          # ausgeschlossene Orte nicht
    assert r["bylines"] == "AfD KV Muster"
    assert json.loads(r["demographics"]) == {"alter": ["25", "65+"], "geschlecht": "All"}


def test_meta_client_asks_for_all_ads_not_political():
    import httpx
    from app.collectors.meta_ads import MetaClient
    seen = []

    def handler(request):
        seen.append(dict(request.url.params))
        return httpx.Response(200, json={"data": [EU_AD], "paging": {}})
    MetaClient("T", "v26.0", client=httpx.Client(transport=httpx.MockTransport(handler))).search(search_terms="AfD")
    assert seen[0]["ad_type"] == "ALL" and "eu_total_reach" in seen[0]["fields"] and "spend" not in seen[0]["fields"]


def test_werbung_page_without_spend(db, monkeypatch):
    from fastapi.testclient import TestClient
    from app import main, models as m
    from app.collectors.meta_ads import ad_row
    row = ad_row({**EU_AD, "ad_delivery_start_time": (date.today() - timedelta(days=2)).isoformat()})
    db.add(m.MetaAd(**row)); db.commit()
    monkeypatch.setattr(main, "get_db", lambda: db)
    monkeypatch.setattr(db, "close", lambda: None)
    html = TestClient(main.app).get("/werbung").text
    assert "Reichweite (EU)" in html and "12.345" in html and "Leipzig" in html and "Ausgaben (" not in html


def test_meta_paging_keeps_query_of_next_url():
    import httpx
    from app.collectors.meta_ads import MetaClient
    seen = []

    def handler(request):
        seen.append(str(request.url))
        if "after=X" in str(request.url):
            return httpx.Response(200, json={"data": [{**EU_AD, "id": "2"}], "paging": {}})
        nxt = "https://graph.facebook.com/v26.0/ads_archive?access_token=T&ad_reached_countries=%5B%22DE%22%5D&after=X"
        return httpx.Response(200, json={"data": [EU_AD], "paging": {"next": nxt}})
    out = MetaClient("T", "v26.0", client=httpx.Client(transport=httpx.MockTransport(handler))).search(search_terms="AfD")
    assert [a["id"] for a in out] == ["789", "2"]
    assert "ad_reached_countries" in seen[1] and "after=X" in seen[1]


def test_httpx_does_not_log_urls_with_tokens():
    import logging
    import app  # noqa: F401
    assert logging.getLogger("httpx").getEffectiveLevel() >= logging.WARNING


def test_is_afd_excludes_opponents():
    from app.collectors.meta_ads import is_afd
    assert is_afd({"page_name": "AfD Sachsen"}, set())
    assert is_afd({"page_name": "Alternative für Deutschland – Kreisverband Leipzig"}, set())
    assert is_afd({"page_name": "Max Muster", "beneficiary_payers": [{"payer": "AfD-Fraktion im Landtag"}]}, set())
    for opp in ("Omas gegen die AfD", "AfD-Verbot jetzt!", "Nie wieder AfD", "Keine Stimme für die AfD", "Stoppt die AfD"):
        assert not is_afd({"page_name": opp}, set()), opp
    assert is_afd({"page_name": "Omas gegen die AfD", "page_id": "5"}, {"5"})          # explizit eingetragen zaehlt


def test_find_pages_lists_afd_pages_with_ids():
    from app.collectors.meta_ads import find_pages

    class C:
        def search(self, **kw):
            return [{"page_id": "1", "page_name": "AfD Sachsen", "bylines": "AfD LV Sachsen"},
                    {"page_id": "1", "page_name": "AfD Sachsen", "bylines": "AfD LV Sachsen"},
                    {"page_id": "2", "page_name": "AfD-Fraktion Thüringen"},
                    {"page_id": "3", "page_name": "Omas gegen die AfD"},
                    {"page_id": "4", "page_name": "Verifizіеrtе Аррs"}]
    rows = find_pages(C(), ["AfD"], "2023-01-01")
    assert [(r[0], r[2]) for r in rows] == [("1", 2), ("2", 1)]
    assert rows[0][3] == "AfD LV Sachsen"


def test_reaktionen_page(db, monkeypatch):
    from fastapi.testclient import TestClient
    from app import main, models as m
    now = datetime.now(timezone.utc)
    for i, (likes, viral) in enumerate([(5, False), (900, True), (50, False)]):
        p = m.Post(source="rss", source_id=str(i), channel_or_account=f"Kanal{i}", text=f"Text {i}",
                   content_hash=f"r{i}", published_at=now - timedelta(hours=2), is_filtered_out=False,
                   url=f"https://x.example/{i}")
        db.add(p); db.flush()
        db.add(m.PostReaction(post_id=p.id, like_count=likes, retweet_count=1, reply_count=2,
                              is_viral_alert=viral, alert_reason="900 Likes" if viral else None))
    db.commit()
    monkeypatch.setattr(main, "get_db", lambda: db)
    monkeypatch.setattr(db, "close", lambda: None)
    html = TestClient(main.app).get("/reaktionen").text
    assert "Viral-Alarme" in html and "900 Likes" in html
    top = html.split("Meiste Resonanz")[1]
    assert top.index("Text 1") < top.index("Text 2") < top.index("Text 0")          # nach Resonanz sortiert
    assert 'href="/reaktionen"' in html
