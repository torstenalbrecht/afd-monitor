"""Cloudflare-Access-Token pruefen.

Cloudflare Access setzt nach dem Login den Header `Cf-Access-Jwt-Assertion` (ein signiertes JWT).
Den Header darf die App NUR akzeptieren, wenn Signatur, Zielgruppe (AUD) und Aussteller stimmen --
sonst kann jeder den Header selbst setzen. Ohne Konfiguration wird er nie akzeptiert.

.env:
    CF_ACCESS_TEAM_DOMAIN=meinteam.cloudflareaccess.com
    CF_ACCESS_AUD=<Application Audience (AUD) Tag der Access-Anwendung>
"""
import logging
import os
from typing import Callable, Optional

import jwt
from jwt import PyJWKClient

logger = logging.getLogger(__name__)
_jwks_client: Optional[PyJWKClient] = None
_jwks_url: Optional[str] = None


def _config() -> tuple:
    team = os.environ.get("CF_ACCESS_TEAM_DOMAIN", "").strip().removeprefix("https://").rstrip("/")
    return team, os.environ.get("CF_ACCESS_AUD", "").strip()


def enabled() -> bool:
    team, aud = _config()
    return bool(team and aud)


def _signing_key(token: str):
    global _jwks_client, _jwks_url
    team, _ = _config()
    url = f"https://{team}/cdn-cgi/access/certs"
    if _jwks_client is None or _jwks_url != url:
        _jwks_client, _jwks_url = PyJWKClient(url, cache_keys=True, lifespan=3600), url
    return _jwks_client.get_signing_key_from_jwt(token)


def verify(token: str, key_getter: Optional[Callable] = None) -> Optional[dict]:
    """Gibt die Claims zurueck, wenn das Token gueltig ist, sonst None (nie eine Ausnahme)."""
    if not token or not enabled():
        return None
    team, aud = _config()
    try:
        key = (key_getter or _signing_key)(token)
        return jwt.decode(token, key.key if hasattr(key, "key") else key, algorithms=["RS256"],
                          audience=aud, issuer=f"https://{team}", options={"require": ["exp", "iss", "aud"]})
    except Exception as e:
        logger.warning("Cloudflare-Access-Token abgelehnt: %s", type(e).__name__)
        return None
