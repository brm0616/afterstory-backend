"""Apple identity token verification service."""

from __future__ import annotations

from dataclasses import dataclass

import httpx
import jwt
from jwt import PyJWK

from app.core.config import get_settings
from app.core.errors import ApiError

# ---------------------------------------------------------------------------
# In-process JWKS cache: maps kid -> PyJWK
# Tests reset and monkeypatch _load_apple_jwks to avoid network calls.
# ---------------------------------------------------------------------------
_jwks_cache: dict[str, PyJWK] = {}

_APPLE_JWKS_URL = "https://appleid.apple.com/auth/keys"
_APPLE_ISSUER = "https://appleid.apple.com"


async def _load_apple_jwks(force_refresh: bool = False) -> dict[str, PyJWK]:
    """Fetch Apple's JWKS and return a dict mapping kid -> PyJWK.

    Results are cached in _jwks_cache for the process lifetime so we
    don't hit Apple's endpoint on every request.  Tests monkeypatch
    this function to avoid any real network traffic.

    Args:
        force_refresh: When True, bypass the cache and re-fetch from Apple
            even if _jwks_cache is populated (e.g. after a key rotation).
    """
    if _jwks_cache and not force_refresh:
        return _jwks_cache

    async with httpx.AsyncClient(timeout=10) as client:
        response = await client.get(_APPLE_JWKS_URL)
        response.raise_for_status()
        jwks_data = response.json()

    _jwks_cache.clear()
    for key_data in jwks_data.get("keys", []):
        kid = key_data.get("kid")
        if kid:
            pyjwk = PyJWK(key_data)
            _jwks_cache[kid] = pyjwk

    return _jwks_cache


# ---------------------------------------------------------------------------
# Public interface
# ---------------------------------------------------------------------------


@dataclass
class AppleClaims:
    sub: str
    email: str | None


async def verify_apple_identity_token(identity_token: str) -> AppleClaims:
    """Verify an Apple Sign-In identity token and return its claims.

    Raises:
        ApiError(401, "invalid_apple_token", ...): on ANY failure —
            bad kid, network error, invalid signature, wrong audience/issuer,
            expired token, or missing sub.  The raw exception is never leaked.
    """
    try:
        header = jwt.get_unverified_header(identity_token)
    except Exception as exc:
        raise ApiError(401, "invalid_apple_token", "Malformed identity token.") from exc

    kid = header.get("kid")
    if not kid:
        raise ApiError(401, "invalid_apple_token", "Token header missing kid.")

    try:
        jwks = await _load_apple_jwks()
        pyjwk = jwks.get(kid)
        if pyjwk is None:
            jwks = await _load_apple_jwks(force_refresh=True)  # possible key rotation
            pyjwk = jwks.get(kid)
    except Exception as exc:
        raise ApiError(
            401, "invalid_apple_token", "Unable to fetch Apple public keys."
        ) from exc

    if pyjwk is None:
        raise ApiError(
            401,
            "invalid_apple_token",
            f"No Apple public key found for kid={kid!r}.",
        )

    settings = get_settings()

    try:
        claims = jwt.decode(
            identity_token,
            pyjwk.key,
            algorithms=["RS256"],
            audience=settings.apple_bundle_id,
            issuer=_APPLE_ISSUER,
        )
    except Exception as exc:
        raise ApiError(
            401, "invalid_apple_token", "Apple token validation failed."
        ) from exc

    sub = claims.get("sub")
    if not sub:
        raise ApiError(
            401, "invalid_apple_token", "Apple token missing required sub claim."
        )

    return AppleClaims(sub=sub, email=claims.get("email"))
