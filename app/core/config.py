from functools import lru_cache

from pydantic import model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    environment: str = "development"
    api_base_url: str = "http://localhost:8000"
    database_url: str = (
        "postgresql+psycopg://afterstory:afterstory@localhost:5432/afterstory"
    )
    redis_url: str = "redis://localhost:6379/0"

    jwt_issuer: str = "afterstory-api"
    jwt_audience: str = "berat.secgin.After-Story"
    jwt_signing_key: str
    refresh_token_pepper: str = "dev-pepper-change-me"
    access_token_ttl_seconds: int = 900
    refresh_token_ttl_seconds: int = 60 * 60 * 24 * 30

    apple_bundle_id: str = "berat.secgin.After-Story"

    r2_account_id: str = ""
    r2_access_key_id: str = ""
    r2_secret_access_key: str = ""
    r2_bucket: str = "afterstory-private"
    r2_endpoint_url: str = ""
    r2_public_upload_origin: str = "http://localhost:5173"

    ai_provider: str = "anthropic"
    ai_api_key: str = ""
    ai_vision_model: str = "claude-sonnet-4-6"

    @model_validator(mode="after")
    def set_jwt_audience_from_bundle_id(self) -> "Settings":
        """JWT audience must equal the apple bundle id."""
        self.jwt_audience = self.apple_bundle_id
        return self


@lru_cache
def get_settings() -> Settings:
    return Settings()
