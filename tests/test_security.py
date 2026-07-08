import pytest
from app.core.security import (
    create_access_token,
    decode_access_token,
    hash_token,
    new_opaque_token,
)
from app.core.errors import ApiError


def test_roundtrip():
    t = create_access_token("user-123")
    assert decode_access_token(t)["sub"] == "user-123"


def test_tampered_rejected():
    with pytest.raises(ApiError):
        decode_access_token(create_access_token("u") + "x")


def test_hash_is_stable_and_opaque_is_unique():
    assert hash_token("abc") == hash_token("abc")
    assert new_opaque_token() != new_opaque_token()
