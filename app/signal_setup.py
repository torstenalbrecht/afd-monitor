"""Signal-Bot fuer Alarme einrichten (spricht mit dem Compose-Dienst "signal", signal-cli-rest-api).

    python -m app.signal_setup register +49151... [--captcha signalcaptcha://...] [--voice]
    python -m app.signal_setup verify   +49151... 123456 [--pin 1234]
    python -m app.signal_setup profile  +49151... "AfD-Monitor Alarme"
    python -m app.signal_setup groups   +49151...
    python -m app.signal_setup join     +49151... group.xxxx      # Gruppeneinladung annehmen
    python -m app.signal_setup contacts +49151...                 # wer hat dem Bot geschrieben (UUIDs)
    python -m app.signal_setup about

Adresse des Dienstes: SIGNAL_API_URL (Standard http://signal:8080).
"""
import argparse
import os
import re
import sys

import httpx

E164 = re.compile(r"^\+\d{6,15}$")


def api() -> str:
    return os.environ.get("SIGNAL_API_URL", "http://signal:8080").rstrip("/")


def _check_number(n: str) -> str:
    n = n.replace(" ", "")
    if not E164.match(n):
        sys.exit(f"Nummer bitte im internationalen Format, z. B. +4915112345678 (nicht: {n})")
    return n


def _show(r: httpx.Response, ok_text: str) -> int:
    if r.status_code < 300:
        print(ok_text)
        return 0
    try:
        err = r.json().get("error") or r.text
    except Exception:
        err = r.text
    print(f"Fehler {r.status_code}: {err}")
    low = str(err).lower()
    if "captcha" in low:
        print("-> Signal verlangt ein Captcha: https://signalcaptchas.org/registration/generate.html loesen,\n"
              "   Link 'Open Signal' kopieren (signalcaptcha://...) und SOFORT mit --captcha erneut registrieren.")
    elif "rate" in low or r.status_code == 429:
        print("-> Zu viele Versuche. Einige Stunden warten, dann erneut.")
    elif "voice" in low:
        print("-> Fuer Sprachanruf erst eine SMS-Registrierung versuchen, 60 s warten, dann mit --voice.")
    return 1


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("register"); r.add_argument("number"); r.add_argument("--captcha"); r.add_argument("--voice", action="store_true")
    v = sub.add_parser("verify"); v.add_argument("number"); v.add_argument("code"); v.add_argument("--pin")
    p = sub.add_parser("profile"); p.add_argument("number"); p.add_argument("name")
    g = sub.add_parser("groups"); g.add_argument("number")
    j = sub.add_parser("join"); j.add_argument("number"); j.add_argument("group")
    k = sub.add_parser("contacts"); k.add_argument("number")
    sub.add_parser("about")
    a = ap.parse_args(argv)
    base = api()
    with httpx.Client(timeout=90) as c:
        if a.cmd == "about":
            return _show(c.get(f"{base}/v1/about"), "Signal-Dienst erreichbar.")
        n = _check_number(a.number)
        if a.cmd == "register":
            body = {"use_voice": bool(a.voice)}
            if a.captcha:
                body["captcha"] = a.captcha.strip()
            return _show(c.post(f"{base}/v1/register/{n}", json=body),
                         "Registrierung angestossen. Der Code kommt per " + ("Anruf" if a.voice else "SMS") +
                         f".\nWeiter mit: python -m app.signal_setup verify {n} <code>")
        if a.cmd == "verify":
            body = {"pin": a.pin} if a.pin else None
            code = re.sub(r"\D", "", a.code)
            return _show(c.post(f"{base}/v1/register/{n}/verify/{code}", json=body),
                         f"Nummer {n} ist registriert.\nWeiter mit: python -m app.signal_setup profile {n} \"AfD-Monitor Alarme\"")
        if a.cmd == "profile":
            return _show(c.put(f"{base}/v1/profiles/{n}", json={"name": a.name}), f"Profilname gesetzt: {a.name}")
        if a.cmd == "join":
            from urllib.parse import quote
            gid = a.group.strip()
            if not gid.startswith("group."):
                sys.exit("Gruppen-ID bitte so, wie 'groups' sie anzeigt (beginnt mit group.)")
            return _show(c.post(f"{base}/v1/groups/{n}/{quote(gid, safe='')}/join"),
                         "Einladung angenommen. Jetzt testen: python -m app.notify --test")
        if a.cmd == "contacts":
            resp = c.get(f"{base}/v1/contacts/{n}")
            if resp.status_code >= 300:
                return _show(resp, "")
            rows = resp.json() or []
            if not rows:
                print("Keine Kontakte. Vom eigenen Handy eine Nachricht an die Bot-Nummer schicken, 1 Minute warten, erneut.")
            for k in rows:
                print(f"{k.get('uuid') or '-'}   {k.get('number') or '(Nummer verborgen)'}   {k.get('profile_name') or k.get('name') or ''}")
            if rows:
                print("\nDie UUID als SIGNAL_RECIPIENTS eintragen, wenn der Versand an die Nummer mit UNREGISTERED scheitert.")
            return 0
        if a.cmd == "groups":
            resp = c.get(f"{base}/v1/groups/{n}")
            if resp.status_code >= 300:
                return _show(resp, "")
            groups = resp.json() or []
            if not groups:
                print("Keine Gruppen. Bot-Nummer in der Signal-App zu einer Gruppe hinzufuegen, 1-2 Minuten warten, erneut.")
            for grp in groups:
                pending = grp.get("pending_invites") or grp.get("pendingInvites") or []
                member = n in (grp.get("members") or [])
                state = "Mitglied" if member else ("EINGELADEN -> mit 'join' annehmen" if n in pending else "?")
                print(f"{grp.get('id')}   {grp.get('name')}   [{state}]")
            if groups:
                print("\nDie Zeile mit 'group.' als SIGNAL_RECIPIENTS in die .env eintragen.")
            return 0
    return 2


if __name__ == "__main__":
    sys.exit(main())
