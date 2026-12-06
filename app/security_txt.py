"""security.txt nach RFC 9116 unter /.well-known/security.txt (und Weiterleitung von /security.txt).

Sagt Sicherheitsforschenden, wohin sie Luecken melden sollen. "Expires" ist Pflicht und darf hoechstens ein
Jahr in der Zukunft liegen; die Datei wird deshalb bei jedem Abruf erzeugt (Ablauf: heute + SECURITY_TXT_DAYS),
damit sie nie veraltet.

Einstellungen (.env, optional):
    SECURITY_CONTACT=mailto:kontakt@afd-monitor.de      mehrere mit Komma; mailto:, https: oder tel:
    SECURITY_TXT_DAYS=180
    SECURITY_POLICY=                                     URL einer Seite mit Meldehinweisen, leer = weglassen
"""
import os
from datetime import datetime, timedelta, timezone

from fastapi import APIRouter
from fastapi.responses import PlainTextResponse, RedirectResponse

router = APIRouter()

PATH = "/.well-known/security.txt"


def _site() -> str:
    return os.environ.get("SITE_URL", "https://afd-monitor.de").rstrip("/")


def build(site: str = None, now: datetime = None) -> str:
    site = (site or _site()).rstrip("/")
    now = now or datetime.now(timezone.utc)
    try:
        days = max(1, min(364, int(os.environ.get("SECURITY_TXT_DAYS", "180"))))
    except ValueError:
        days = 180
    contacts = [c.strip() for c in os.environ.get("SECURITY_CONTACT", "mailto:kontakt@afd-monitor.de").split(",")
                if c.strip()]
    expires = (now + timedelta(days=days)).replace(hour=0, minute=0, second=0, microsecond=0)
    lines = [f"Contact: {c}" for c in contacts]
    lines += [f"Contact: {site}/kontakt",
              f"Expires: {expires.strftime('%Y-%m-%dT%H:%M:%SZ')}",
              f"Encryption: {site}/pgp.asc"]
    policy = os.environ.get("SECURITY_POLICY", "").strip()
    if policy:
        lines.append(f"Policy: {policy}")
    lines += ["Preferred-Languages: de, en", f"Canonical: {site}{PATH}"]
    return ("# Sicherheitsluecke gefunden? Bitte zuerst uns melden, verschluesselt mit dem PGP-Schluessel unten.\n"
            "# Found a vulnerability? Please report it to us first, encrypted with the PGP key below.\n"
            + "\n".join(lines) + "\n")


@router.get(PATH, include_in_schema=False)
def security_txt():
    return PlainTextResponse(build(), media_type="text/plain; charset=utf-8",
                             headers={"Cache-Control": "public, max-age=86400"})


@router.get("/security.txt", include_in_schema=False)
def security_txt_legacy():
    return RedirectResponse(PATH, status_code=301)
