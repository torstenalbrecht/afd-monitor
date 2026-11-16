"""Personen-Import aus der Fraktionsliste: Handles, Slugs, nur leere Felder ergaenzen."""
import importlib.util
from pathlib import Path
from types import SimpleNamespace

spec = importlib.util.spec_from_file_location(
    "personen_import", Path(__file__).resolve().parent.parent / "scripts" / "personen_import.py")
P = importlib.util.module_from_spec(spec); spec.loader.exec_module(P)


def test_slug_und_name():
    assert P.plain_name("Dr. Alice Weidel") == "Alice Weidel"
    assert P.slugify("Dr. Götz Frömming") == "goetz-froemming"
    assert P.slugify("Beatrix von Storch") == "beatrix-von-storch"


def test_handles_aus_urls():
    assert P.handle("https://t.me/kanal | https://t.me/alt", "telegram") == "kanal"
    assert P.handle("https://x.com/Name", "x") == "Name"
    assert P.handle("https://www.tiktok.com/@name", "tiktok") == "name"
    assert P.handle("https://www.youtube.com/channel/UC123", "youtube") == "UC123"
    assert P.handle("", "x") == ""
    assert P.handle("https://www.youtube.com/@MaxMusterAfD", "youtube") == ""


def test_nur_leere_felder_ausser_amt():
    person = SimpleNamespace(role="Abgeordneter", bundesland="Sachsen", party_level="Bundestag",
                             telegram_handle="eigener", twitter_handle=None, tiktok_handle=None,
                             youtube_channel_id=None, wikipedia_url=None)
    fields = P.row_to_fields({"name": "Max Muster", "rolle": "Stellv. Fraktionsvorsitzender",
                              "bundesland": "Sachsen", "parlament": "Bundestag",
                              "telegram": "https://t.me/anderer", "x": "https://x.com/mm"})
    ch = P.changes_for(person, fields, aktualisieren=False)
    assert ch == {"twitter_handle": (None, "mm")}                     # Telegram bleibt, Rolle bleibt
    ch = P.changes_for(person, fields, aktualisieren=True)
    assert ch["role"] == ("Abgeordneter", "Stellv. Fraktionsvorsitzender") and "telegram_handle" not in ch
