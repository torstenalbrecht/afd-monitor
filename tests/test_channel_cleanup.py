"""Kanal-Aufraeumen: Fristen und Vormerkungen (ohne Datenbank)."""
from datetime import datetime, timedelta, timezone

from app.channel_cleanup import due_date, update_flags

NOW = datetime(2026, 11, 11, 3, 35, tzinfo=timezone.utc)


def test_erster_lauf_loescht_nie():
    flagged, due = update_flags({}, {"telegram:a": "verstummt", "rss:b": "deaktiviert"}, NOW)
    assert due == [] and set(flagged) == {"telegram:a", "rss:b"}


def test_nach_14_tagen_faellig_aelteste_zuerst():
    old = {"telegram:a": {"since": (NOW - timedelta(days=15)).isoformat(), "reason": "still"},
           "telegram:b": {"since": (NOW - timedelta(days=20)).isoformat(), "reason": "verstummt"},
           "telegram:c": {"since": (NOW - timedelta(days=13)).isoformat(), "reason": "still"}}
    bad = {"telegram:a": "verstummt", "telegram:b": "verstummt", "telegram:c": "still"}
    flagged, due = update_flags(old, bad, NOW)
    assert due == ["telegram:b", "telegram:a"]
    assert flagged["telegram:a"]["since"] == old["telegram:a"]["since"]   # Frist laeuft weiter
    assert flagged["telegram:a"]["reason"] == "verstummt"                  # Grund aktualisiert


def test_erholter_kanal_faellt_raus():
    old = {"telegram:a": {"since": (NOW - timedelta(days=30)).isoformat(), "reason": "still"}}
    flagged, due = update_flags(old, {}, NOW)
    assert flagged == {} and due == []


def test_loeschdatum():
    assert due_date({"since": NOW.isoformat()}) == NOW + timedelta(days=14)
