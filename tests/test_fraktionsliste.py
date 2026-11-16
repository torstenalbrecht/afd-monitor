"""Fraktionsliste: Namensabgleich, Bundesland, Wikidata-Kennungen."""
import importlib.util
from pathlib import Path

spec = importlib.util.spec_from_file_location(
    "fraktionsliste", Path(__file__).resolve().parent.parent / "scripts" / "fraktionsliste.py")
B = importlib.util.module_from_spec(spec); spec.loader.exec_module(B)


def test_name_und_rolle():
    assert B.norm_name("Dr. Alice Weidel") == "Alice Weidel"
    assert B.ROLES[B.norm_name("Dr. Bernd Baumann")] == "Erster Parlamentarischer Geschäftsführer"


def test_bundesland():
    assert B.land_from("Landesliste Sachsen-Anhalt (Bundestag 2025 - 2029)") == "Sachsen-Anhalt"
    assert B.land_from("Landesliste Sachsen") == "Sachsen"
    m = {"electoral_data": {"electoral_list": {"label": "Landesliste Bayern"}, "mandate_won": "list"}}
    assert B.electoral_info(m) == ("Bayern", "Landesliste")
    assert B.electoral_info({}) == ("", "")


def test_wikidata_kennungen():
    snak = lambda v, rank="normal": {"rank": rank, "mainsnak": {"datavalue": {"value": v}}}
    e = {"claims": {"P3789": [snak("alt", "deprecated"), snak("kanal")], "P2002": [snak("a"), snak("b", "preferred")],
                    "P2397": [snak("UC123")]},
         "sitelinks": {"dewiki": {"title": "Max Muster"}}}
    s = B.social_from_entity(e)
    assert s["telegram"] == "https://t.me/kanal"
    assert s["x"] == "https://x.com/b | https://x.com/a"
    assert s["youtube"] == "https://www.youtube.com/channel/UC123"
    assert s["wikipedia"] == "https://de.wikipedia.org/wiki/Max_Muster" and s["tiktok"] == ""
    assert B.in_monitor(e, {("telegram", "kanal")}, {"UC123"}) == "telegram, youtube"


def test_parlamente_auswahl():
    assert B.parliament_wanted("Bundestag", "alle") and B.parliament_wanted("Sachsen", "alle")
    assert not B.parliament_wanted("EU-Parlament", "alle")
    assert B.parliament_wanted("Thüringen", "landtage") and not B.parliament_wanted("Bundestag", "landtage")
    assert B.parliament_wanted("Thüringen", "sachsen,thueringen")
    assert not B.parliament_wanted("Sachsen-Anhalt", "bundestag")


def test_nur_neueste_wahlperiode():
    rows = [{"parliament": "Sachsen", "period_label": "Sachsen 2019 - 2024"},
            {"parliament": "Sachsen", "period_label": "Sachsen 2024 - 2029"},
            {"parliament": "Bundestag", "period_label": "Bundestag 2025 - 2029"}]
    assert [r["period_label"] for r in B.current_only(rows)] == ["Sachsen 2024 - 2029", "Bundestag 2025 - 2029"]


def test_namen_und_rollen_landtag(monkeypatch):
    assert B.parlament_name("Hamburg") == "Bürgerschaft Hamburg"
    assert B.parlament_name("Sachsen-Anhalt") == "Landtag Sachsen-Anhalt"
    monkeypatch.setitem(B.LANDTAG_ROLES, "Sachsen", {"Max Muster": "Fraktionsvorsitzender"})
    assert B.role_for("Sachsen", "Dr. Max Muster") == "Fraktionsvorsitzender"
    assert B.role_for("Bayern", "Max Muster") == "Abgeordnete/r"


def test_wiederholung_bei_verbindungsabbruch():
    import httpx
    calls = []

    def flaky():
        calls.append(1)
        if len(calls) < 3:
            raise httpx.RemoteProtocolError("Server disconnected")
        return {"ok": True}
    assert B.with_retry(flaky, "x", waits=(0, 0, 0), sleep=lambda s: None) == {"ok": True} and len(calls) == 3

    def dead():
        raise httpx.ConnectError("weg")
    assert B.with_retry(dead, "x", waits=(0, 0), sleep=lambda s: None) is None


def test_zwischenspeicher(tmp_path):
    class Aw:
        n = 0
        def get(self, path):
            Aw.n += 1
            return {"data": {"qid_wikidata": "Q" + path.split("/")[1]}}
    cache = tmp_path / "c.json"
    assert B.wikidata_ids(Aw(), [1, 2], cache) == {1: "Q1", 2: "Q2"} and Aw.n == 2
    assert B.wikidata_ids(Aw(), [1, 2, 3], cache) == {1: "Q1", 2: "Q2", 3: "Q3"} and Aw.n == 3


def test_namenssuche_wikidata():
    assert B.name_keys("Dr. Hans-Peter Max Müller") == ["hans-peter max muller", "hans-peter muller"]
    members = {"max muster": {"Q1"}, "erika beispiel": {"Q2", "Q3"}}
    assert B.match_by_name("Max Muster", members)[0] == "Q1"
    q, hint = B.match_by_name("Erika Beispiel", members)
    assert q == "" and "mehrere" in hint
    assert B.match_by_name("Niemand Da", members) == ("", "")
    ent = {"claims": {"P102": [{"mainsnak": {"datavalue": {"value": {"id": "Q42"}}}}]}}
    assert B.party_qid({"a": ent, "b": ent}) == "Q42"


INDEX = """<?xml version='1.0' encoding='UTF-8'?><mdbUebersicht><mdbs>
<mdb fraktion="SPD"><mdbID status="Aktiv">1</mdbID><mdbName status="Aktiv">Abdi, Sanae</mdbName></mdb>
<mdb fraktion="AfD"><mdbID status="Aktiv">2</mdbID><mdbName status="Aktiv">Muster, Max</mdbName>
<mdbBioURL>https://www.bundestag.de/abgeordnete/biografien/M/muster_max-1</mdbBioURL>
<mdbInfoXMLURL>https://www.bundestag.de/xml/v2/mdb/biografien/2.xml</mdbInfoXMLURL>
<mdbLand>Sachsen</mdbLand><mdbGewaehlt>direkt</mdbGewaehlt></mdb></mdbs></mdbUebersicht>"""


def test_bundestag_index_und_links():
    e = B.bundestag_index(INDEX)
    assert len(e) == 1 and e[0]["name"] == "Max Muster" and e[0]["land"] == "Sachsen"
    page = ('<a href="https://t.me/MaxMuster">T</a> <a href="https://twitter.com/max_muster?ref=x">X</a> '
            '<a href="https://www.instagram.com/bundestag/">Bundestag</a> <a href="https://x.com/intent/tweet">teilen</a> '
            '<a href="https://www.youtube.com/@MaxMusterAfD">YT</a> <a href="https://www.tiktok.com/@max.muster">TT</a>')
    s = B.social_urls(page)
    assert s == {"telegram": ["https://t.me/MaxMuster"], "x": ["https://x.com/max_muster"],
                 "youtube": ["https://www.youtube.com/@MaxMusterAfD"], "tiktok": ["https://www.tiktok.com/@max.muster"]}
    assert B.merge_links("https://x.com/Max_Muster", ["https://x.com/max_muster", "https://x.com/neu"]) == \
        "https://x.com/Max_Muster | https://x.com/neu"
