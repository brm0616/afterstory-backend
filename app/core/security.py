import base64
import hashlib
import hmac
import secrets
import time
import jwt
from app.core.config import get_settings
from app.core.errors import ApiError


def create_access_token(user_id: str) -> str:
    s = get_settings()
    now = int(time.time())
    payload = {
        "sub": user_id,
        "iat": now,
        "exp": now + s.access_token_ttl_seconds,
        "iss": s.jwt_issuer,
        "aud": s.jwt_audience,
    }
    return jwt.encode(payload, s.jwt_signing_key, algorithm="HS256")


def decode_access_token(token: str) -> dict:
    s = get_settings()
    try:
        return jwt.decode(
            token,
            s.jwt_signing_key,
            algorithms=["HS256"],
            audience=s.jwt_audience,
            issuer=s.jwt_issuer,
        )
    except jwt.PyJWTError:
        raise ApiError(401, "invalid_token", "Authentication failed.")


def hash_token(raw: str) -> str:
    s = get_settings()
    return hmac.new(
        s.refresh_token_pepper.encode(), raw.encode(), hashlib.sha256
    ).hexdigest()


def new_opaque_token() -> str:
    return base64.urlsafe_b64encode(secrets.token_bytes(32)).rstrip(b"=").decode()
