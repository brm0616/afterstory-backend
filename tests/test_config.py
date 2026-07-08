from app.core.config import get_settings


def test_settings_loads_from_env(monkeypatch):
    monkeypatch.setenv("JWT_SIGNING_KEY", "x" * 40)
    monkeypatch.setenv("APPLE_BUNDLE_ID", "berat.secgin.After-Story")
    get_settings.cache_clear()
    s = get_settings()
    assert s.jwt_audience == "berat.secgin.After-Story"
    assert s.access_token_ttl_seconds == 900


def test_jwt_audience_follows_apple_bundle_id(monkeypatch):
    """JWT audience must equal the bundle id when bundle id is overridden."""
    monkeypatch.setenv("JWT_SIGNING_KEY", "x" * 40)
    monkeypatch.setenv("APPLE_BUNDLE_ID", "com.other.App")
    get_settings.cache_clear()
    s = get_settings()
    assert s.jwt_audience == "com.other.App"
