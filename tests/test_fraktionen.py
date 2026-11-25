"""Fraktionen aus den Personen bilden."""
from types import SimpleNamespace as P

from app import fraktionen as F


def person(name, level, role="Abgeordnete/r", land="", tg=None, active=True):
    return P(name=name, party_level=level, role=role, bundesland=land, telegram_handle=tg, twitter_handle=None,
             tiktok_handle=None, active=active, slug=name.lower().replace(" ", "-"))


def test_gruppieren_und_sortieren():
    ps = [person("Anna Bt", "Bundestag", land="Bayern"),
          person("Max Vorsitz", "Landtag Sachsen", "Fraktionsvorsitzender", "Sachsen", tg="mv"),
          person("Eva Stellv", "Landtag Sachsen", "Stellv. Fraktionsvorsitzende", "Sachsen"),
          person("Otto Zett", "Landtag Sachsen", land="Sachsen"),
          person("Ida Berlin", "Abgeordnetenhaus Berlin", land="Berlin"),
          person("Ohne Mandat", None), person("Weg", "Landtag Sachsen", active=False)]
    fr = F.group(ps)
    assert [f["name"] for f in fr] == ["Bundestag", "Landtag Sachsen", "Abgeordnetenhaus Berlin"]
    sn = fr[1]
    assert sn["slug"] == "landtag-sachsen" and sn["n"] == 3 and sn["bundesland"] == "Sachsen"
    assert [p.name for p in sn["mitglieder"]] == ["Max Vorsitz", "Eva Stellv", "Otto Zett"]
    assert [p.name for p in sn["vorsitz"]] == ["Max Vorsitz"] and sn["n_telegram"] == 1


def test_slug_und_beitraege():
    assert F.slugify("Bürgerschaft Hamburg") == "buergerschaft-hamburg"
    fr = F._with_posts(F.group([person("Max", "Landtag Thüringen", tg="@Max_TG")]), {"max_tg": 12})
    assert fr[0]["posts_30t"] == 12 and fr[0]["slug"] == "landtag-thueringen"


def test_kanaele_der_fraktion():
    fr = F.group([person("Max", "Landtag Bayern", land="Bayern")])
    state = {"Landtag Bayern": {"webseite": ["https://www.afd-landtag.bayern/"],
                                "telegram": ["https://t.me/AfDLandtagBayern"], "x": ["https://x.com/AfD_Bayern_LT"]}}
    F.attach_channels(fr, state, {("telegram", "afdlandtagbayern")})
    ks = {k["plattform"]: k for k in fr[0]["kanaele"]}
    assert [k["plattform"] for k in fr[0]["kanaele"]] == ["webseite", "telegram", "x"]
    assert ks["telegram"]["beobachtet"] and not ks["x"]["beobachtet"] and not ks["webseite"]["beobachtet"]
    assert fr[0]["n_eigene"] == 2 and fr[0]["n_ungesehen"] == 1


def test_feed_user():
    assert F.feed_user("http://rss-bridge/?action=display&bridge=Twitter&u=AfD_Bayern_LT&format=Atom") == "afd_bayern_lt"
    assert F.feed_user("https://nitter.example.org/AfD_FraktionBB/rss") == "afd_fraktionbb"
    assert F.feed_user("https://www.tagesschau.de/index~rss2.xml") == ""
