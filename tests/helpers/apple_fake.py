"""
Test helper for Apple identity token verification.

Generates a local RSA keypair and provides:
- make_apple_token: sign test JWTs with the local private key.
- patch_jwks: pytest fixture that monkeypatches the JWKS loader in
  app.services.apple so no real Apple network call is made.
"""

from __future__ import annotations

import base64
import time

import jwt
import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from jwt import PyJWK

# ---------------------------------------------------------------------------
# Generate a single RSA keypair once for the test session.
# ---------------------------------------------------------------------------
_PRIVATE_KEY = rsa.generate_private_key(
    public_exponent=65537,
    key_size=2048,
)
_PUBLIC_KEY = _PRIVATE_KEY.public_key()

_KID = "test"

# ---------------------------------------------------------------------------
# Build the PEM bytes once so make_apple_token can sign quickly.
# ---------------------------------------------------------------------------
_PRIVATE_KEY_PEM = _PRIVATE_KEY.private_bytes(
    encoding=serialization.Encoding.PEM,
    format=serialization.PrivateFormat.TraditionalOpenSSL,
    encryption_algorithm=serialization.NoEncryption(),
)


def _int_to_base64url(n: int) -> str:
    """Encode a big integer as a base64url string (no padding), per RFC 7518."""
    byte_len = (n.bit_length() + 7) // 8
    return base64.urlsafe_b64encode(n.to_bytes(byte_len, "big")).rstrip(b"=").decode()


def _build_fake_pyjwk() -> PyJWK:
    """Build a PyJWK from the test RSA public key using JWK dict format."""
    pub_nums = _PUBLIC_KEY.public_numbers()
    jwk_dict = {
        "kty": "RSA",
        "kid": _KID,
        "alg": "RS256",
        "use": "sig",
        "n": _int_to_base64url(pub_nums.n),
        "e": _int_to_base64url(pub_nums.e),
    }
    pyjwk = PyJWK(jwk_dict)
    return pyjwk


def make_apple_token(
    sub: str | None,
    aud: str,
    expired: bool = False,
) -> str:
    """Return a signed RS256 JWT that looks like an Apple identity token.

    Args:
        sub: The subject claim. Pass None to omit the claim entirely (tests
             the missing-sub rejection path).
        aud: Audience claim (e.g. "berat.secgin.After-Story").
        expired: When True, set exp in the past so the token is already
                 expired.
    """
    now = int(time.time())
    payload: dict = {
        "iss": "https://appleid.apple.com",
        "aud": aud,
        "iat": now - 60,
    }

    if expired:
        payload["exp"] = now - 3600  # 1 hour ago
    else:
        payload["exp"] = now + 3600  # valid for 1 hour

    if sub is not None:
        payload["sub"] = sub

    token = jwt.encode(
        payload,
        _PRIVATE_KEY_PEM,
        algorithm="RS256",
        headers={"kid": _KID},
    )
    return token


# ---------------------------------------------------------------------------
# Pytest fixture: patch the JWKS loader in app.services.apple
# ---------------------------------------------------------------------------


@pytest.fixture
def patch_jwks(monkeypatch):
    """Monkeypatch `app.services.apple._load_apple_jwks` to return a fake
    JWKS built from the test public key, and reset the in-process cache."""
    import app.services.apple as apple_module

    # Build a PyJWK from the test public key via JWK dict (kid already embedded).
    fake_pyjwk = _build_fake_pyjwk()

    async def _fake_load_apple_jwks(force_refresh: bool = False):
        """Return a dict mapping kid -> PyJWK for the test key."""
        return {_KID: fake_pyjwk}

    # Reset cache so a prior test's real-network result (if any) doesn't bleed.
    apple_module._jwks_cache.clear()

    monkeypatch.setattr(apple_module, "_load_apple_jwks", _fake_load_apple_jwks)
    yield
