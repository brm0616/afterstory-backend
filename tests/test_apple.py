"""Tests for Apple identity token verification (Task 5)."""

import pytest

from app.core.errors import ApiError
from app.services.apple import verify_apple_identity_token
from tests.helpers.apple_fake import (  # noqa: F401
    _build_fake_pyjwk,
    make_apple_token,
    patch_jwks,
)


@pytest.mark.asyncio
async def test_valid_token(patch_jwks):
    tok = make_apple_token(sub="apple-sub-1", aud="berat.secgin.After-Story")
    claims = await verify_apple_identity_token(tok)
    assert claims.sub == "apple-sub-1"


@pytest.mark.asyncio
async def test_wrong_audience_rejected(patch_jwks):
    tok = make_apple_token(sub="x", aud="com.someone.else")
    with pytest.raises(ApiError):
        await verify_apple_identity_token(tok)


@pytest.mark.asyncio
async def test_expired_rejected(patch_jwks):
    tok = make_apple_token(sub="x", aud="berat.secgin.After-Story", expired=True)
    with pytest.raises(ApiError):
        await verify_apple_identity_token(tok)


@pytest.mark.asyncio
async def test_missing_sub_rejected(patch_jwks):
    tok = make_apple_token(sub=None, aud="berat.secgin.After-Story")
    with pytest.raises(ApiError):
        await verify_apple_identity_token(tok)


@pytest.mark.asyncio
async def test_refetches_jwks_on_unknown_kid_after_rotation():
    """After a key rotation, verify_apple_identity_token refetches JWKS once
    when the initial lookup returns None, then succeeds with the new key."""
    import app.services.apple as apple_module

    fake_pyjwk = _build_fake_pyjwk()
    call_count = 0

    async def stateful_loader(force_refresh: bool = False):
        nonlocal call_count
        call_count += 1
        if call_count == 1:
            # First call: stale cache — kid "test" is absent (simulates rotation)
            return {}
        # Second call (forced refresh): new key is present
        return {"test": fake_pyjwk}

    apple_module._jwks_cache.clear()

    tok = make_apple_token(sub="rotated-sub", aud="berat.secgin.After-Story")

    original_loader = apple_module._load_apple_jwks
    apple_module._load_apple_jwks = stateful_loader
    try:
        claims = await verify_apple_identity_token(tok)
    finally:
        apple_module._load_apple_jwks = original_loader

    assert claims.sub == "rotated-sub"
    assert call_count == 2, f"Expected loader called twice, got {call_count}"
