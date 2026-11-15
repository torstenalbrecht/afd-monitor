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
