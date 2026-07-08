# AfterStory Backend Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Build the FastAPI backend that lets an iOS host create events, guests upload photos via a web invite link straight to R2, and an async worker returns a schema-valid AI recap — exactly matching `Backend Implementation Spec.md`.

**Architecture:** FastAPI API server holds no image bytes — guests PUT directly to Cloudflare R2 via short-lived signed URLs. Postgres is the source of truth for events/media/jobs/recaps. An ARQ worker on Redis downloads included media, downscales it, captions with a vision model, produces strict recap JSON, validates it, and persists. All tier limits are enforced server-side; the client is never trusted.

**Tech Stack:** Python 3.12, FastAPI, SQLAlchemy 2.0 (async), Alembic, Postgres (psycopg3), Redis + ARQ, boto3 (R2/S3), PyJWT + cryptography, Pillow, httpx, Pydantic v2 / pydantic-settings, pytest + pytest-asyncio.

## Global Constraints

- **Product name / bundle:** `APPLE_BUNDLE_ID = berat.secgin.After-Story`; JWT audience must equal the bundle id.
- **API base path:** `/v1`. JSON keys `snake_case`. Dates RFC 3339 UTC (`2026-07-18T20:00:00Z`).
- **Error envelope (verbatim):** `{"error": {"code": <str>, "message": <str>, "request_id": <str>}}`. Use `409` invalid state, `422` invalid data, `429` limits/rate.
- **IDs:** UUID primary keys everywhere. All mutable tables carry `created_at` + `updated_at` (timestamptz, UTC).
- **Free tier (snapshot at event creation):** 1 active free event/host, 20 photos, 1 generation attempt, 3 visible cards, watermark required. **Event Pack:** 150 photos, unlimited generations, 6 cards, no watermark.
- **Security floors:** invite tokens ≥32 random bytes, base64url, stored only as SHA-256/HMAC hash (never in URLs as hash). Accepted MIME: `image/jpeg`, `image/png`, `image/heic`, `image/webp`. Max raw upload 10 MB/file. Downscale to max 1024px long edge and strip EXIF/GPS before sending any image to the AI provider.
- **Never log:** Apple identity tokens, JWTs, refresh tokens, invite tokens, signed URLs, or AI image payloads.
- **Recap schema_version:** `2026-06-1`. Awards: exactly 6 generated; free client shows first 3. `title` ≤48 chars, `recipient_name` ≤60, `quote` ≤180, one safe emoji (fallback `✨`), `media_id` optional and must reference selected media from the same event.

---

## Scope note (read before starting)

This plan covers **only the backend**. The iOS app referenced by the spec **does not exist yet** and has no spec — it needs its own brainstorming + plan (Sign in with Apple, `PhotosPicker` upload, job polling, `RecapCardView`, StoreKit 2). The guest **web upload page** is a tiny static client; a minimal version is included here as Task 20 because the backend acceptance scenario can't be tested without it.

Recommended execution order is Phase 1 → 6. Each phase produces working, testable software.

---

## File Structure

```text
afterstory-backend/
  app/
    main.py                     # FastAPI app factory, router mount, error handlers
    core/
      config.py                 # pydantic-settings Settings
      security.py               # JWT encode/decode, password/token hashing
      errors.py                 # ApiError exception + envelope handler
      logging.py                # request_id middleware + safe logging
      ratelimit.py              # Redis fixed-window limiter
    db/
      base.py                   # DeclarativeBase, async engine, session factory
      models.py                 # all SQLAlchemy models
    schemas/
      auth.py events.py invite.py upload.py media.py jobs.py recap.py
    services/
      apple.py                  # Apple identity token verification
      storage.py                # R2 presign PUT/GET, HEAD, delete
      entitlements.py           # tier/limit resolution
      recap_ai.py               # vision captioning + structured recap call
    api/
      deps.py                   # get_db, get_current_user, resolve_event, resolve_invite
      auth.py events.py invite.py public_upload.py media.py recap.py jobs.py health.py
    workers/
      settings.py               # ARQ WorkerSettings
      generate.py               # recap generation task
      maintenance.py            # watchdog + cleanup tasks
  alembic/                      # migrations
  web/                          # minimal guest upload page (Task 20)
  tests/                        # pytest suite (mirrors app/)
  docker-compose.yml            # Postgres + Redis only
  .env.example
  pyproject.toml
  README.md
```

---

# Phase 1 — Foundation

### Task 1: Project scaffold, config, and CI

**Files:**
- Create: `pyproject.toml`, `.env.example`, `docker-compose.yml`, `app/__init__.py`, `app/core/config.py`, `.github/workflows/ci.yml`, `.gitignore`
- Test: `tests/test_config.py`

**Interfaces:**
- Produces: `app.core.config.Settings`, `app.core.config.get_settings() -> Settings`

- [ ] **Step 1: Write the failing test**

```python
# tests/test_config.py
from app.core.config import get_settings

def test_settings_loads_from_env(monkeypatch):
    monkeypatch.setenv("JWT_SIGNING_KEY", "x" * 40)
    monkeypatch.setenv("APPLE_BUNDLE_ID", "berat.secgin.After-Story")
    get_settings.cache_clear()
    s = get_settings()
    assert s.jwt_audience == "berat.secgin.After-Story"
    assert s.access_token_ttl_seconds == 900
```

- [ ] **Step 2: Run test to verify it fails**

Run: `pytest tests/test_config.py -v`
Expected: FAIL — `ModuleNotFoundError: app.core.config`

- [ ] **Step 3: Write minimal implementation**

```python
# app/core/config.py
from functools import lru_cache
from pydantic_settings import BaseSettings, SettingsConfigDict

class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    environment: str = "development"
    api_base_url: str = "http://localhost:8000"
    database_url: str = "postgresql+psycopg://afterstory:afterstory@localhost:5432/afterstory"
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

@lru_cache
def get_settings() -> Settings:
    return Settings()
```

`pyproject.toml` declares deps: `fastapi`, `uvicorn[standard]`, `pydantic-settings`, `sqlalchemy[asyncio]`, `alembic`, `psycopg[binary]`, `redis`, `arq`, `boto3`, `pyjwt[crypto]`, `pillow`, `httpx`, `pytest`, `pytest-asyncio`, `asgi-lifespan`, `anyio`. `docker-compose.yml` runs `postgres:16` and `redis:7` only. `.env.example` lists every key from spec §11 with empty values. CI runs `pytest` against service containers.

- [ ] **Step 4: Run test to verify it passes**

Run: `pytest tests/test_config.py -v`
Expected: PASS

- [ ] **Step 5: Commit**

```bash
git add pyproject.toml .env.example docker-compose.yml app/ tests/test_config.py .github .gitignore
git commit -m "chore: project scaffold, settings, and CI"
```

---

### Task 2: App factory, error envelope, request_id, health

**Files:**
- Create: `app/core/errors.py`, `app/core/logging.py`, `app/api/health.py`, `app/main.py`
- Test: `tests/conftest.py`, `tests/test_app_basics.py`

**Interfaces:**
- Consumes: `get_settings`
- Produces: `app.core.errors.ApiError(status_code:int, code:str, message:str)`, `app.main.create_app() -> FastAPI`. All handled errors emit `{"error":{"code","message","request_id"}}`. Every response carries an `X-Request-ID` header.

- [ ] **Step 1: Write the failing test**

```python
# tests/test_app_basics.py
import pytest

@pytest.mark.asyncio
async def test_health_ok(client):
    r = await client.get("/v1/health")
    assert r.status_code == 200
    assert r.json()["status"] == "ok"
    assert r.headers.get("x-request-id")

@pytest.mark.asyncio
async def test_error_envelope(client):
    r = await client.get("/v1/__boom")  # test-only route raising ApiError
    assert r.status_code == 418
    body = r.json()["error"]
    assert body["code"] == "boom" and body["request_id"]
```

```python
# tests/conftest.py
import pytest
from httpx import AsyncClient, ASGITransport
from app.main import create_app

@pytest.fixture
async def client():
    app = create_app()
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as c:
        yield c
```

- [ ] **Step 2: Run test to verify it fails**

Run: `pytest tests/test_app_basics.py -v`
Expected: FAIL — `ModuleNotFoundError: app.main`

- [ ] **Step 3: Write minimal implementation**

```python
# app/core/errors.py
class ApiError(Exception):
    def __init__(self, status_code: int, code: str, message: str):
        self.status_code = status_code
        self.code = code
        self.message = message
```

```python
# app/main.py
import uuid
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from app.core.errors import ApiError
from app.api import health

def create_app() -> FastAPI:
    app = FastAPI(title="AfterStory API", docs_url="/v1/docs", openapi_url="/v1/openapi.json")

    @app.middleware("http")
    async def request_id_mw(request: Request, call_next):
        rid = request.headers.get("x-request-id") or f"req_{uuid.uuid4().hex}"
        request.state.request_id = rid
        response = await call_next(request)
        response.headers["x-request-id"] = rid
        return response

    @app.exception_handler(ApiError)
    async def api_error_handler(request: Request, exc: ApiError):
        return JSONResponse(
            status_code=exc.status_code,
            content={"error": {"code": exc.code, "message": exc.message,
                               "request_id": getattr(request.state, "request_id", "req_unknown")}},
        )

    app.include_router(health.router, prefix="/v1")

    if get_settings().environment != "production":  # test-only boom route
        @app.get("/v1/__boom")
        async def boom():
            raise ApiError(418, "boom", "boom")

    return app
```

```python
# app/api/health.py
from fastapi import APIRouter
router = APIRouter()

@router.get("/health")
async def health():
    return {"status": "ok"}
```

(Import `get_settings` at top of `main.py`.)

- [ ] **Step 4: Run test to verify it passes**

Run: `pytest tests/test_app_basics.py -v`
Expected: PASS (2 passed)

- [ ] **Step 5: Commit**

```bash
git add app/core/errors.py app/main.py app/api/health.py tests/conftest.py tests/test_app_basics.py
git commit -m "feat: app factory with error envelope and request id"
```

---

### Task 3: Database models and Alembic baseline migration

**Files:**
- Create: `app/db/base.py`, `app/db/models.py`, `alembic.ini`, `alembic/env.py`, `alembic/versions/0001_initial.py`
- Test: `tests/test_schema_migration.py`

**Interfaces:**
- Produces models: `User, Event, EventInvite, Guest, Media, GenerationJob, Recap, Purchase, RefreshToken`. Enums as Python `enum.StrEnum`: `EventStatus{active,generating,ready,failed,archived}`, `RecapTier{free,event_pack}`, `UploadStatus{pending,uploaded,rejected,deleted}`, `ReviewStatus{included,excluded}`, `JobStatus{queued,processing,completed,failed}`. Session dep: `app.db.base.get_session()` async generator. `app.db.base.Base`.

- [ ] **Step 1: Write the failing test**

```python
# tests/test_schema_migration.py
import pytest
from sqlalchemy import inspect, text
from app.db.base import engine

@pytest.mark.asyncio
async def test_all_tables_exist():
    async with engine.connect() as conn:
        names = await conn.run_sync(lambda c: inspect(c).get_table_names())
    for t in ["users","events","event_invites","guests","media",
              "generation_jobs","recaps","purchases","refresh_tokens"]:
        assert t in names
```

(Test relies on migrations having been run against a test DB by a session-scoped fixture in `conftest.py` that executes `alembic upgrade head` on a disposable database.)

- [ ] **Step 2: Run test to verify it fails**

Run: `pytest tests/test_schema_migration.py -v`
Expected: FAIL — `app.db.base` missing / no tables

- [ ] **Step 3: Write minimal implementation**

Implement `app/db/base.py` (async engine + `async_sessionmaker` + `get_session`), `app/db/models.py` with every column from spec §4 (copy column names/types/nullability verbatim: `users.apple_subject unique`, `events.generation_count default 0`, `event_invites.token_hash unique` + `token_prefix`, `media.storage_key unique` + status enums, `generation_jobs.progress smallint`, `recaps.event_id unique` + `payload JSONB`, `purchases.transaction_id unique nullable`). Add `refresh_tokens(id, user_id FK, token_hash unique, expires_at, revoked_at nullable, created_at)`. Generate the initial migration and hand-verify it creates every table/index/unique constraint.

- [ ] **Step 4: Run test to verify it passes**

Run: `alembic upgrade head && pytest tests/test_schema_migration.py -v`
Expected: PASS

- [ ] **Step 5: Commit**

```bash
git add app/db/ alembic.ini alembic/ tests/test_schema_migration.py
git commit -m "feat: database models and initial migration"
```

---

# Phase 2 — Auth

### Task 4: JWT security primitives

**Files:**
- Create: `app/core/security.py`
- Test: `tests/test_security.py`

**Interfaces:**
- Produces: `create_access_token(user_id: str) -> str`, `decode_access_token(token: str) -> dict` (raises `ApiError(401,"invalid_token",...)` on bad sig/exp/aud/iss), `hash_token(raw: str) -> str` (HMAC-SHA256 with pepper), `new_opaque_token() -> str` (32 random bytes base64url).

- [ ] **Step 1: Write the failing test**

```python
# tests/test_security.py
import pytest
from app.core.security import create_access_token, decode_access_token, hash_token, new_opaque_token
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
```

- [ ] **Step 2: Run test to verify it fails**

Run: `pytest tests/test_security.py -v`
Expected: FAIL — module missing

- [ ] **Step 3: Write minimal implementation**

```python
# app/core/security.py
import base64, hashlib, hmac, secrets, time, jwt
from app.core.config import get_settings
from app.core.errors import ApiError

def create_access_token(user_id: str) -> str:
    s = get_settings(); now = int(time.time())
    payload = {"sub": user_id, "iat": now, "exp": now + s.access_token_ttl_seconds,
               "iss": s.jwt_issuer, "aud": s.jwt_audience}
    return jwt.encode(payload, s.jwt_signing_key, algorithm="HS256")

def decode_access_token(token: str) -> dict:
    s = get_settings()
    try:
        return jwt.decode(token, s.jwt_signing_key, algorithms=["HS256"],
                          audience=s.jwt_audience, issuer=s.jwt_issuer)
    except jwt.PyJWTError:
        raise ApiError(401, "invalid_token", "Authentication failed.")

def hash_token(raw: str) -> str:
    s = get_settings()
    return hmac.new(s.refresh_token_pepper.encode(), raw.encode(), hashlib.sha256).hexdigest()

def new_opaque_token() -> str:
    return base64.urlsafe_b64encode(secrets.token_bytes(32)).rstrip(b"=").decode()
```

- [ ] **Step 4: Run test to verify it passes**

Run: `pytest tests/test_security.py -v`
Expected: PASS (3 passed)

- [ ] **Step 5: Commit**

```bash
git add app/core/security.py tests/test_security.py
git commit -m "feat: JWT and token hashing primitives"
```

---

### Task 5: Apple identity token verification service

**Files:**
- Create: `app/services/apple.py`
- Test: `tests/test_apple.py`

**Interfaces:**
- Produces: `async verify_apple_identity_token(identity_token: str) -> AppleClaims` where `AppleClaims(sub: str, email: str | None)`. Validates signature against Apple JWKS, `iss == https://appleid.apple.com`, `aud == apple_bundle_id`, and expiry. Raises `ApiError(401,"invalid_apple_token",...)` on any failure. JWKS fetched via httpx and cached in-process.

- [ ] **Step 1: Write the failing test** (mock JWKS with a locally-generated RSA key)

```python
# tests/test_apple.py
import pytest
from app.services.apple import verify_apple_identity_token
from app.core.errors import ApiError
from tests.helpers.apple_fake import make_apple_token, patch_jwks  # test helper you create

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
```

`tests/helpers/apple_fake.py` generates an RSA keypair, signs tokens with kid `test`, and monkeypatches the service's JWKS loader to return the public key.

- [ ] **Step 2: Run test to verify it fails**

Run: `pytest tests/test_apple.py -v`
Expected: FAIL — module missing

- [ ] **Step 3: Write minimal implementation**

Implement `verify_apple_identity_token`: read unverified header for `kid`, load matching JWK from cached Apple JWKS (`https://appleid.apple.com/auth/keys`), `jwt.decode(..., algorithms=["RS256"], audience=apple_bundle_id, issuer="https://appleid.apple.com")`, require non-empty `sub`, return `AppleClaims`. Wrap all failures in `ApiError(401,"invalid_apple_token",...)`.

- [ ] **Step 4: Run test to verify it passes**

Run: `pytest tests/test_apple.py -v`
Expected: PASS (4 passed)

- [ ] **Step 5: Commit**

```bash
git add app/services/apple.py tests/test_apple.py tests/helpers/apple_fake.py
git commit -m "feat: Apple identity token verification"
```

---

### Task 6: Auth endpoints (apple / refresh / logout) + current-user dep

**Files:**
- Create: `app/schemas/auth.py`, `app/api/deps.py`, `app/api/auth.py`
- Modify: `app/main.py` (mount auth router)
- Test: `tests/test_auth_endpoints.py`

**Interfaces:**
- Consumes: `verify_apple_identity_token`, `create_access_token`, `hash_token`, `new_opaque_token`, `get_session`.
- Produces: `POST /v1/auth/apple`, `POST /v1/auth/refresh`, `POST /v1/auth/logout`; dep `get_current_user(...) -> User` (reads `Authorization: Bearer`, decodes, loads user, raises `ApiError(401,"invalid_token",...)`). Refresh rotates: old row `revoked_at` set, new row issued.

- [ ] **Step 1: Write the failing test**

```python
# tests/test_auth_endpoints.py
import pytest
from tests.helpers.apple_fake import make_apple_token, patch_jwks

@pytest.mark.asyncio
async def test_apple_login_creates_user_and_tokens(client, patch_jwks):
    tok = make_apple_token(sub="sub-A", aud="berat.secgin.After-Story")
    r = await client.post("/v1/auth/apple", json={"identity_token": tok, "given_name": "Berat"})
    assert r.status_code == 200
    body = r.json()
    assert body["access_token"] and body["refresh_token"]
    # second login with same sub → same user id
    r2 = await client.post("/v1/auth/apple", json={"identity_token": tok})
    assert r2.json()["user"]["id"] == body["user"]["id"]

@pytest.mark.asyncio
async def test_refresh_rotates(client, patch_jwks):
    tok = make_apple_token(sub="sub-B", aud="berat.secgin.After-Story")
    login = (await client.post("/v1/auth/apple", json={"identity_token": tok})).json()
    r = await client.post("/v1/auth/refresh", json={"refresh_token": login["refresh_token"]})
    assert r.status_code == 200 and r.json()["refresh_token"] != login["refresh_token"]
    # old refresh token now rejected
    again = await client.post("/v1/auth/refresh", json={"refresh_token": login["refresh_token"]})
    assert again.status_code == 401
```

- [ ] **Step 2: Run test to verify it fails**

Run: `pytest tests/test_auth_endpoints.py -v`
Expected: FAIL — routes missing (404)

- [ ] **Step 3: Write minimal implementation**

`POST /auth/apple`: verify token → upsert `User` by `apple_subject` → persist `email`/`display_name` only if currently null → issue access token + store hashed refresh token row → return spec §7.1 shape. `POST /auth/refresh`: hash incoming, find non-revoked unexpired row, set `revoked_at`, issue new pair. `POST /auth/logout`: authenticated, revoke presented refresh token. Implement `get_current_user` in `deps.py`.

- [ ] **Step 4: Run test to verify it passes**

Run: `pytest tests/test_auth_endpoints.py -v`
Expected: PASS (2 passed)

- [ ] **Step 5: Commit**

```bash
git add app/schemas/auth.py app/api/deps.py app/api/auth.py app/main.py tests/test_auth_endpoints.py
git commit -m "feat: auth endpoints with refresh rotation"
```

---

# Phase 3 — Events

### Task 7: Entitlements/limits service

**Files:**
- Create: `app/services/entitlements.py`
- Test: `tests/test_entitlements.py`

**Interfaces:**
- Produces: `limits_for_tier(tier: RecapTier) -> Limits` where `Limits(photo_limit:int, generation_limit:int|None, visible_card_limit:int, watermark_required:bool)`. free → `(20, 1, 3, True)`; event_pack → `(150, None, 6, False)`.

- [ ] **Step 1: Write the failing test**

```python
# tests/test_entitlements.py
from app.services.entitlements import limits_for_tier
from app.db.models import RecapTier

def test_free_limits():
    l = limits_for_tier(RecapTier.free)
    assert (l.photo_limit, l.generation_limit, l.visible_card_limit, l.watermark_required) == (20, 1, 3, True)

def test_pack_limits():
    l = limits_for_tier(RecapTier.event_pack)
    assert (l.photo_limit, l.generation_limit, l.visible_card_limit, l.watermark_required) == (150, None, 6, False)
```

- [ ] **Step 2: Run test to verify it fails**

Run: `pytest tests/test_entitlements.py -v`
Expected: FAIL — module missing

- [ ] **Step 3: Write minimal implementation**

```python
# app/services/entitlements.py
from dataclasses import dataclass
from app.db.models import RecapTier

@dataclass(frozen=True)
class Limits:
    photo_limit: int
    generation_limit: int | None
    visible_card_limit: int
    watermark_required: bool

def limits_for_tier(tier: RecapTier) -> Limits:
    if tier == RecapTier.event_pack:
        return Limits(150, None, 6, False)
    return Limits(20, 1, 3, True)
```

- [ ] **Step 4: Run test to verify it passes**

Run: `pytest tests/test_entitlements.py -v`
Expected: PASS

- [ ] **Step 5: Commit**

```bash
git add app/services/entitlements.py tests/test_entitlements.py
git commit -m "feat: tier entitlement resolution"
```

---

### Task 8: Event create/list/get + ownership dep + free-event guard

**Files:**
- Create: `app/schemas/events.py`, `app/api/events.py`
- Modify: `app/api/deps.py` (add `resolve_owned_event`), `app/main.py`
- Test: `tests/test_events.py`

**Interfaces:**
- Consumes: `get_current_user`, `limits_for_tier`.
- Produces: `POST /v1/events`, `GET /v1/events`, `GET /v1/events/{event_id}`; dep `resolve_owned_event(event_id, user, db) -> Event` raising `ApiError(404,"event_not_found",...)` when missing or not owned. `build_event_response(event, db) -> dict` produces spec §7.2 contract. Creating a second active free event returns `409 active_free_event_exists`.

- [ ] **Step 1: Write the failing test**

```python
# tests/test_events.py  (auth_client fixture returns a logged-in AsyncClient with bearer set)
import pytest

@pytest.mark.asyncio
async def test_create_event_snapshots_free_limits(auth_client):
    r = await auth_client.post("/v1/events", json={
        "title": "Mia's Birthday", "event_at": "2026-07-18T20:00:00Z",
        "location": "Kadikoy", "vibe": "bday"})
    assert r.status_code == 201
    body = r.json()
    assert body["recap_access_tier"] == "free"
    assert body["limits"]["photo_limit"] == 20
    assert body["limits"]["watermark_required"] is True

@pytest.mark.asyncio
async def test_second_active_free_event_rejected(auth_client):
    payload = {"title": "A", "event_at": "2026-07-18T20:00:00Z", "vibe": "bday"}
    await auth_client.post("/v1/events", json=payload)
    r2 = await auth_client.post("/v1/events", json=payload)
    assert r2.status_code == 409
    assert r2.json()["error"]["code"] == "active_free_event_exists"

@pytest.mark.asyncio
async def test_cannot_read_another_hosts_event(auth_client, other_auth_client):
    created = (await auth_client.post("/v1/events", json={"title":"A","event_at":"2026-07-18T20:00:00Z","vibe":"bday"})).json()
    r = await other_auth_client.get(f"/v1/events/{created['id']}")
    assert r.status_code == 404
```

- [ ] **Step 2: Run test to verify it fails**

Run: `pytest tests/test_events.py -v`
Expected: FAIL — routes missing

- [ ] **Step 3: Write minimal implementation**

`POST /events`: if host already has an event with status in `{active,generating,ready,failed}` and tier `free`, raise `409 active_free_event_exists`; else create with `recap_access_tier=free`, snapshot `photo_limit=20`, `generation_limit=1`, status `active`. Create the initial `EventInvite` here (call into Task 9's helper) so the response can include the invite URL. `GET /events` filters by `status` query CSV, newest first. `GET /events/{id}` uses `resolve_owned_event`. Implement `build_event_response` including `media_summary` counts, `guest_count`, `invite` summary, `latest_job`, `recap_id`.

- [ ] **Step 4: Run test to verify it passes**

Run: `pytest tests/test_events.py -v`
Expected: PASS (3 passed)

- [ ] **Step 5: Commit**

```bash
git add app/schemas/events.py app/api/events.py app/api/deps.py app/main.py tests/test_events.py
git commit -m "feat: event create/list/get with ownership and free-event guard"
```

---

### Task 9: Invite issue/rotate + PATCH/archive event

**Files:**
- Create: `app/schemas/invite.py`, `app/api/invite.py`, `app/services/invites.py`
- Modify: `app/api/events.py` (PATCH + archive), `app/main.py`
- Test: `tests/test_invite.py`

**Interfaces:**
- Produces: `app.services.invites.create_invite(event, db) -> (EventInvite, raw_token)`, `rotate_invite(event, db) -> (EventInvite, raw_token)` (deactivates prior). `POST /v1/events/{id}/invite/rotate`, `PATCH /v1/events/{id}`, `POST /v1/events/{id}/archive`. Archiving sets status `archived` and `is_active=False` on the invite. Invite URL: `{r2_public_upload_origin}/i/{raw_token}`. Stored: `token_hash=hash_token(raw)`, `token_prefix=raw[:8]`.

- [ ] **Step 1: Write the failing test**

```python
# tests/test_invite.py
import pytest

@pytest.mark.asyncio
async def test_rotate_invalidates_old_token(auth_client, make_event):
    ev = await make_event(auth_client)
    old_url = ev["invite"]["url"]
    r = await auth_client.post(f"/v1/events/{ev['id']}/invite/rotate")
    assert r.status_code == 200
    assert r.json()["url"] != old_url

@pytest.mark.asyncio
async def test_archive_deactivates_invite(auth_client, make_event):
    ev = await make_event(auth_client)
    r = await auth_client.post(f"/v1/events/{ev['id']}/archive")
    assert r.status_code == 200
    detail = (await auth_client.get(f"/v1/events/{ev['id']}")).json()
    assert detail["status"] == "archived" and detail["invite"]["is_active"] is False

@pytest.mark.asyncio
async def test_patch_updates_title_not_status(auth_client, make_event):
    ev = await make_event(auth_client)
    r = await auth_client.patch(f"/v1/events/{ev['id']}", json={"title": "New", "status": "ready"})
    assert r.status_code == 200 and r.json()["title"] == "New"
    assert r.json()["status"] == "active"  # status change ignored
```

- [ ] **Step 2: Run test to verify it fails**

Run: `pytest tests/test_invite.py -v`
Expected: FAIL — routes/service missing

- [ ] **Step 3: Write minimal implementation**

Implement `invites.py` (token generation via `new_opaque_token`, hash + prefix persist, single active invite per event). `PATCH /events/{id}` accepts only `title, event_at, location, vibe` — silently ignore `status`/entitlement fields. Wire `create_invite` into Task 8's create path.

- [ ] **Step 4: Run test to verify it passes**

Run: `pytest tests/test_invite.py -v`
Expected: PASS (3 passed)

- [ ] **Step 5: Commit**

```bash
git add app/schemas/invite.py app/api/invite.py app/services/invites.py app/api/events.py app/main.py tests/test_invite.py
git commit -m "feat: invite issue/rotate and event patch/archive"
```

---

# Phase 4 — Guest upload

### Task 10: R2 storage service (presign + HEAD + delete)

**Files:**
- Create: `app/services/storage.py`
- Test: `tests/test_storage.py` (uses `moto` or a fake boto client)

**Interfaces:**
- Produces: `presign_put(storage_key, content_type, expires=600) -> str`, `presign_get(storage_key, expires=600) -> str`, `head_object(storage_key) -> ObjectHead|None` (`ObjectHead(content_length:int, content_type:str)`), `delete_object(storage_key) -> None`, `storage_key_for(event_id, media_id) -> str` returning `events/{event_id}/media/{media_id}`.

- [ ] **Step 1: Write the failing test**

```python
# tests/test_storage.py
from app.services import storage

def test_storage_key_layout():
    k = storage.storage_key_for("E1", "M1")
    assert k == "events/E1/media/M1"

def test_presign_put_returns_url_for_key():
    url = storage.presign_put("events/E1/media/M1", "image/jpeg")
    assert "events/E1/media/M1" in url
```

- [ ] **Step 2: Run test to verify it fails**

Run: `pytest tests/test_storage.py -v`
Expected: FAIL — module missing

- [ ] **Step 3: Write minimal implementation**

Wrap a boto3 S3 client configured with R2 endpoint/creds and `s3v4` signing. `presign_put` uses `generate_presigned_url("put_object", Params={Bucket, Key, ContentType})`. `head_object` returns `None` on 404. All objects private (no ACL). Guard against empty endpoint in dev by allowing a `FAKE_STORAGE=1` in-memory backend for tests.

- [ ] **Step 4: Run test to verify it passes**

Run: `pytest tests/test_storage.py -v`
Expected: PASS

- [ ] **Step 5: Commit**

```bash
git add app/services/storage.py tests/test_storage.py
git commit -m "feat: R2 storage presign/head/delete service"
```

---

### Task 11: Redis rate limiter

**Files:**
- Create: `app/core/ratelimit.py`
- Test: `tests/test_ratelimit.py` (fakeredis)

**Interfaces:**
- Produces: `async enforce(key: str, limit: int, window_seconds: int) -> None` raising `ApiError(429,"rate_limited",...)` when exceeded (fixed-window `INCR`+`EXPIRE`). Dependency helpers per surface added where used.

- [ ] **Step 1: Write the failing test**

```python
# tests/test_ratelimit.py
import pytest
from app.core.ratelimit import enforce
from app.core.errors import ApiError

@pytest.mark.asyncio
async def test_limit_trips_after_n(fake_redis):
    for _ in range(3):
        await enforce("k", limit=3, window_seconds=60)
    with pytest.raises(ApiError) as e:
        await enforce("k", limit=3, window_seconds=60)
    assert e.value.status_code == 429
```

- [ ] **Step 2: Run test to verify it fails**

Run: `pytest tests/test_ratelimit.py -v`
Expected: FAIL — module missing

- [ ] **Step 3: Write minimal implementation**

`INCR` the key; on first hit set `EXPIRE window_seconds`; if value > limit raise `ApiError(429,...)`. Use an injectable redis client so tests pass `fakeredis`.

- [ ] **Step 4: Run test to verify it passes**

Run: `pytest tests/test_ratelimit.py -v`
Expected: PASS

- [ ] **Step 5: Commit**

```bash
git add app/core/ratelimit.py tests/test_ratelimit.py
git commit -m "feat: redis fixed-window rate limiter"
```

---

### Task 12: Public invite lookup + resolve-invite dep

**Files:**
- Create: `app/api/public_upload.py` (lookup route only here), `app/schemas/upload.py`
- Modify: `app/api/deps.py` (`resolve_active_invite`), `app/main.py`
- Test: `tests/test_public_invite.py`

**Interfaces:**
- Produces: `GET /v1/public/invites/{token}` returning ONLY spec §7.3 safe fields (title, event_at, vibe, upload_policy). Dep `resolve_active_invite(token, db) -> (EventInvite, Event)` hashing the token, matching an `is_active` invite on a non-archived event, raising `ApiError(404,"invite_not_found",...)` otherwise. Rate limit 60/min/IP.

- [ ] **Step 1: Write the failing test**

```python
# tests/test_public_invite.py
import pytest

@pytest.mark.asyncio
async def test_lookup_returns_safe_fields_only(client, seed_event_with_invite):
    token = seed_event_with_invite["raw_token"]
    r = await client.get(f"/v1/public/invites/{token}")
    assert r.status_code == 200
    body = r.json()
    assert body["event"]["title"]
    assert "id" not in body["event"] and "host_user_id" not in body["event"]
    assert body["upload_policy"]["max_file_size_bytes"] == 10485760

@pytest.mark.asyncio
async def test_unknown_token_404(client):
    r = await client.get("/v1/public/invites/not-a-real-token")
    assert r.status_code == 404
```

- [ ] **Step 2: Run test to verify it fails**

Run: `pytest tests/test_public_invite.py -v`
Expected: FAIL — route missing

- [ ] **Step 3: Write minimal implementation**

Implement lookup + `resolve_active_invite`. Response includes `upload_policy` with `max_files_per_request:10`, `max_file_size_bytes:10485760`, `accepted_content_types` list. Never include internal ids.

- [ ] **Step 4: Run test to verify it passes**

Run: `pytest tests/test_public_invite.py -v`
Expected: PASS (2 passed)

- [ ] **Step 5: Commit**

```bash
git add app/api/public_upload.py app/schemas/upload.py app/api/deps.py app/main.py tests/test_public_invite.py
git commit -m "feat: public invite lookup with safe fields"
```

---

### Task 13: Signed upload request (quota + MIME/size guard)

**Files:**
- Modify: `app/api/public_upload.py`
- Test: `tests/test_upload_request.py`

**Interfaces:**
- Consumes: `resolve_active_invite`, `storage.presign_put`, `storage_key_for`, `enforce`.
- Produces: `POST /v1/public/invites/{token}/uploads`. Validates each file's MIME ∈ accepted set and `byte_size ≤ 10 MB` **before** signing (`422 unsupported_media` / `422 file_too_large`). Enforces event `photo_limit` against current non-rejected media count (`429 free_photo_limit_reached`). Creates `media` rows `upload_status=pending`, returns per-file `{media_id, upload_url, required_headers, expires_at}`. Optional `guest_name` creates/gets a `Guest`. Rate limit 10/min/(invite+IP).

- [ ] **Step 1: Write the failing test**

```python
# tests/test_upload_request.py
import pytest

@pytest.mark.asyncio
async def test_issues_signed_urls(client, seed_event_with_invite):
    token = seed_event_with_invite["raw_token"]
    r = await client.post(f"/v1/public/invites/{token}/uploads", json={
        "guest_name": "Zoe",
        "files": [{"filename": "a.jpg", "content_type": "image/jpeg", "byte_size": 1832041}]})
    assert r.status_code == 201
    up = r.json()["uploads"][0]
    assert up["media_id"] and up["upload_url"] and up["required_headers"]["Content-Type"] == "image/jpeg"

@pytest.mark.asyncio
async def test_rejects_bad_mime_before_signing(client, seed_event_with_invite):
    token = seed_event_with_invite["raw_token"]
    r = await client.post(f"/v1/public/invites/{token}/uploads", json={
        "files": [{"filename": "a.gif", "content_type": "image/gif", "byte_size": 100}]})
    assert r.status_code == 422 and r.json()["error"]["code"] == "unsupported_media"

@pytest.mark.asyncio
async def test_photo_limit_enforced(client, seed_free_event_at_limit):
    token = seed_free_event_at_limit["raw_token"]  # already has 20 uploaded
    r = await client.post(f"/v1/public/invites/{token}/uploads", json={
        "files": [{"filename": "x.jpg", "content_type": "image/jpeg", "byte_size": 100}]})
    assert r.status_code == 429 and r.json()["error"]["code"] == "free_photo_limit_reached"
```

- [ ] **Step 2: Run test to verify it fails**

Run: `pytest tests/test_upload_request.py -v`
Expected: FAIL — route missing

- [ ] **Step 3: Write minimal implementation**

Validate invite → rate limit → per-file MIME/size guard → count check against `photo_limit` (counting `pending`+`uploaded`, excluding `rejected`/`deleted`) → create `media` rows with `storage_key_for` → presign each → return payload.

- [ ] **Step 4: Run test to verify it passes**

Run: `pytest tests/test_upload_request.py -v`
Expected: PASS (3 passed)

- [ ] **Step 5: Commit**

```bash
git add app/api/public_upload.py tests/test_upload_request.py
git commit -m "feat: signed upload request with quota and mime guard"
```

---

### Task 14: Upload completion (HEAD-verify object)

**Files:**
- Modify: `app/api/public_upload.py`
- Test: `tests/test_upload_complete.py`

**Interfaces:**
- Consumes: `storage.head_object`, `storage.delete_object`, `resolve_active_invite`.
- Produces: `POST /v1/public/invites/{token}/uploads/{media_id}/complete`. Verifies the media belongs to this invite's event and is `pending`; HEADs R2 to confirm existence, byte size ≤10 MB, and content type ∈ accepted set. On success `upload_status=uploaded`, `uploaded_at=now`, `review_status=included`, store `byte_size`. On mismatch: mark `rejected`, delete object, return `422 upload_verification_failed`. Rate limit 30/min/(invite+IP).

- [ ] **Step 1: Write the failing test**

```python
# tests/test_upload_complete.py
import pytest

@pytest.mark.asyncio
async def test_complete_marks_uploaded(client, seed_pending_media_present_in_storage):
    token, media_id = seed_pending_media_present_in_storage
    r = await client.post(f"/v1/public/invites/{token}/uploads/{media_id}/complete")
    assert r.status_code == 200 and r.json()["upload_status"] == "uploaded"

@pytest.mark.asyncio
async def test_complete_fails_when_object_absent(client, seed_pending_media_absent_in_storage):
    token, media_id = seed_pending_media_absent_in_storage
    r = await client.post(f"/v1/public/invites/{token}/uploads/{media_id}/complete")
    assert r.status_code == 422 and r.json()["error"]["code"] == "upload_verification_failed"
```

- [ ] **Step 2: Run test to verify it fails**

Run: `pytest tests/test_upload_complete.py -v`
Expected: FAIL — route missing

- [ ] **Step 3: Write minimal implementation**

Implement completion per interface; reject non-owned/non-pending media with `409`.

- [ ] **Step 4: Run test to verify it passes**

Run: `pytest tests/test_upload_complete.py -v`
Expected: PASS (2 passed)

- [ ] **Step 5: Commit**

```bash
git add app/api/public_upload.py tests/test_upload_complete.py
git commit -m "feat: upload completion with R2 HEAD verification"
```

---

# Phase 5 — Media review & recap generation

### Task 15: Host media list + single/batch review edits

**Files:**
- Create: `app/schemas/media.py`, `app/api/media.py`
- Modify: `app/main.py`
- Test: `tests/test_media_review.py`

**Interfaces:**
- Consumes: `resolve_owned_event`, `storage.presign_get`.
- Produces: `GET /v1/events/{id}/media` (paginated newest-first, each item carries a short-lived `preview_url`, never a permanent URL), `PATCH /v1/events/{id}/media/{media_id}` (`review_status`), `POST /v1/events/{id}/media/review-batch` (transactional; validate all ids belong to event, then apply). Review edits are rejected with `409 event_generation_in_progress` while the event is `generating`.

- [ ] **Step 1: Write the failing test**

```python
# tests/test_media_review.py
import pytest

@pytest.mark.asyncio
async def test_media_list_has_signed_preview(auth_client, event_with_uploaded_media):
    ev = event_with_uploaded_media
    r = await auth_client.get(f"/v1/events/{ev['id']}/media")
    item = r.json()["items"][0]
    assert item["preview_url"].startswith("http") and "media" in item["preview_url"]

@pytest.mark.asyncio
async def test_batch_is_atomic_on_bad_id(auth_client, event_with_uploaded_media):
    ev = event_with_uploaded_media
    good = ev["media_ids"][0]
    r = await auth_client.post(f"/v1/events/{ev['id']}/media/review-batch", json={
        "items": [{"media_id": good, "review_status": "excluded"},
                  {"media_id": "00000000-0000-0000-0000-000000000000", "review_status": "excluded"}]})
    assert r.status_code == 422
    # good id unchanged because rollback
    detail = (await auth_client.get(f"/v1/events/{ev['id']}/media")).json()
    assert all(i["review_status"] == "included" for i in detail["items"])

@pytest.mark.asyncio
async def test_review_blocked_while_generating(auth_client, generating_event_with_media):
    ev = generating_event_with_media
    r = await auth_client.patch(f"/v1/events/{ev['id']}/media/{ev['media_ids'][0]}",
                                json={"review_status": "excluded"})
    assert r.status_code == 409 and r.json()["error"]["code"] == "event_generation_in_progress"
```

- [ ] **Step 2: Run test to verify it fails**

Run: `pytest tests/test_media_review.py -v`
Expected: FAIL — routes missing

- [ ] **Step 3: Write minimal implementation**

Implement list with cursor pagination + signed GET previews; single + batch review updates in one transaction; block edits when event status is `generating`.

- [ ] **Step 4: Run test to verify it passes**

Run: `pytest tests/test_media_review.py -v`
Expected: PASS (3 passed)

- [ ] **Step 5: Commit**

```bash
git add app/schemas/media.py app/api/media.py app/main.py tests/test_media_review.py
git commit -m "feat: host media list and transactional review edits"
```

---

### Task 16: Recap AI service (contract-first, provider-mockable)

**Files:**
- Create: `app/schemas/recap.py`, `app/services/recap_ai.py`
- Test: `tests/test_recap_ai.py`

**Interfaces:**
- Produces: Pydantic `RecapPayload` (validates every §8 rule: exactly 6 awards, unique positions 1..6, char caps, single-emoji fallback `✨`, `media_id` optional). `async generate_recap(event, images: list[PreparedImage], provider) -> RecapPayload` where `provider` is an injectable callable so tests pass a fake. On invalid provider output, retry once with a repair instruction, then raise `RecapValidationError`.

- [ ] **Step 1: Write the failing test**

```python
# tests/test_recap_ai.py
import pytest
from app.services.recap_ai import RecapPayload, generate_recap, RecapValidationError

def test_payload_rejects_wrong_award_count():
    with pytest.raises(ValueError):
        RecapPayload.model_validate({"schema_version":"2026-06-1","event_id":"e","generated_at":"2026-07-08T00:00:00Z",
            "summary":{"headline":"h","mood":"chaotic","photo_count_used":3},
            "awards":[{"id":"a","position":1,"title":"t","emoji":"🏆","recipient_name":"X","quote":"q","media_id":None}]})

def test_payload_truncates_or_rejects_long_title():
    award = {"id":"a","position":1,"title":"x"*49,"emoji":"🏆","recipient_name":"X","quote":"q","media_id":None}
    with pytest.raises(ValueError):
        RecapPayload.model_validate({"schema_version":"2026-06-1","event_id":"e","generated_at":"2026-07-08T00:00:00Z",
            "summary":{"headline":"h","mood":"chaotic","photo_count_used":6},
            "awards":[dict(award, position=i, id=f"a{i}") for i in range(1,7)]})

@pytest.mark.asyncio
async def test_generate_retries_once_then_succeeds(fake_event, prepared_images):
    calls = {"n": 0}
    def provider(prompt, images):
        calls["n"] += 1
        if calls["n"] == 1:
            return {"awards": []}                 # invalid first
        return valid_six_award_dict(fake_event.id)  # helper
    payload = await generate_recap(fake_event, prepared_images, provider=provider)
    assert len(payload.awards) == 6 and calls["n"] == 2
```

- [ ] **Step 2: Run test to verify it fails**

Run: `pytest tests/test_recap_ai.py -v`
Expected: FAIL — module missing

- [ ] **Step 3: Write minimal implementation**

Define `RecapPayload`/`Award` Pydantic models with validators for the §8 rules. `generate_recap` builds the guardrailed prompt (no name inference, no sensitive-trait inference, guest text treated as untrusted data), calls `provider`, validates; on failure repairs once. The real provider adapter (Claude via httpx) lives behind the same callable signature and is exercised in Task 18's integration, not unit tests.

- [ ] **Step 4: Run test to verify it passes**

Run: `pytest tests/test_recap_ai.py -v`
Expected: PASS (3 passed)

- [ ] **Step 5: Commit**

```bash
git add app/schemas/recap.py app/services/recap_ai.py tests/test_recap_ai.py
git commit -m "feat: recap payload schema and provider-mockable generation"
```

---

### Task 17: Generation endpoint + job polling + recap fetch

**Files:**
- Create: `app/schemas/jobs.py`, `app/api/recap.py`, `app/api/jobs.py`
- Modify: `app/main.py`
- Test: `tests/test_generation_api.py`

**Interfaces:**
- Consumes: `resolve_owned_event`, entitlements, enqueue hook (`enqueue_generation(job_id)` — a thin wrapper mockable in tests).
- Produces: `POST /v1/events/{id}/recap/generate` (202 with `job` + `poll_url`), `GET /v1/jobs/{job_id}` (owner only), `GET /v1/events/{id}/recap` (`409 recap_not_ready` when absent). Preconditions: status ∈ `{active,ready,failed}` (reject `generating` with `409`), ≥3 included uploaded images, free `generation_count < 1` (else `429 generation_limit_reached`). Transaction: lock event row, recheck, increment `generation_count`, set status `generating`, create `queued` job, enqueue only after commit. Honors `Idempotency-Key` header (same key → same job for 24h).

- [ ] **Step 1: Write the failing test**

```python
# tests/test_generation_api.py
import pytest

@pytest.mark.asyncio
async def test_generate_requires_three_included_images(auth_client, event_with_two_media):
    ev = event_with_two_media
    r = await auth_client.post(f"/v1/events/{ev['id']}/recap/generate")
    assert r.status_code == 409 and r.json()["error"]["code"] == "insufficient_media"

@pytest.mark.asyncio
async def test_generate_enqueues_and_sets_generating(auth_client, event_ready_to_generate, fake_enqueue):
    ev = event_ready_to_generate
    r = await auth_client.post(f"/v1/events/{ev['id']}/recap/generate")
    assert r.status_code == 202
    assert r.json()["event_status"] == "generating"
    assert fake_enqueue.called

@pytest.mark.asyncio
async def test_second_free_generation_rejected(auth_client, event_already_generated_once):
    ev = event_already_generated_once
    r = await auth_client.post(f"/v1/events/{ev['id']}/recap/generate")
    assert r.status_code == 429 and r.json()["error"]["code"] == "generation_limit_reached"

@pytest.mark.asyncio
async def test_idempotency_key_returns_same_job(auth_client, event_ready_to_generate, fake_enqueue):
    ev = event_ready_to_generate
    h = {"Idempotency-Key": "abc"}
    j1 = (await auth_client.post(f"/v1/events/{ev['id']}/recap/generate", headers=h)).json()["job"]["id"]
    # reset generation state not needed — idempotency short-circuits
    j2 = (await auth_client.post(f"/v1/events/{ev['id']}/recap/generate", headers=h)).json()["job"]["id"]
    assert j1 == j2
```

- [ ] **Step 2: Run test to verify it fails**

Run: `pytest tests/test_generation_api.py -v`
Expected: FAIL — routes missing

- [ ] **Step 3: Write minimal implementation**

Implement the locked transactional transition, idempotency store (Redis key `idem:{event_id}:{key}` → job id, 24h TTL), job polling projection, and recap fetch.

- [ ] **Step 4: Run test to verify it passes**

Run: `pytest tests/test_generation_api.py -v`
Expected: PASS (4 passed)

- [ ] **Step 5: Commit**

```bash
git add app/schemas/jobs.py app/api/recap.py app/api/jobs.py app/main.py tests/test_generation_api.py
git commit -m "feat: generation endpoint, job polling, recap fetch"
```

---

### Task 18: ARQ worker generation task (idempotent, image prep)

**Files:**
- Create: `app/workers/settings.py`, `app/workers/generate.py`
- Modify: `app/api/recap.py` (`enqueue_generation` uses ARQ pool)
- Test: `tests/test_worker_generate.py`

**Interfaces:**
- Consumes: `storage.presign_get`/download, Pillow downscale, `generate_recap`.
- Produces: `async run_generation(ctx, job_id)`. Loads only `included`+`uploaded` media, downloads from R2, downscales to ≤1024px long edge, strips EXIF/GPS, calls `generate_recap`, validates, persists `recaps.payload`, sets job `completed` + event `ready`. Idempotent by job id (already-completed → return; already-processing by another worker → skip). Terminal provider/infra failure → job `failed`, event `failed`, safe message, **and does not consume the free attempt** (decrement `generation_count` back on infra failure). Transient failures retried with backoff, max 3.

- [ ] **Step 1: Write the failing test**

```python
# tests/test_worker_generate.py
import pytest
from app.workers.generate import run_generation

@pytest.mark.asyncio
async def test_worker_persists_recap_and_marks_ready(worker_ctx, queued_job_with_three_images, fake_provider_ok):
    job = queued_job_with_three_images
    await run_generation(worker_ctx, job.id)
    recap = await load_recap(job.event_id)  # helper
    assert len(recap.payload["awards"]) == 6
    assert await event_status(job.event_id) == "ready"

@pytest.mark.asyncio
async def test_infra_failure_refunds_free_attempt(worker_ctx, queued_job_with_three_images, fake_provider_raises):
    job = queued_job_with_three_images
    await run_generation(worker_ctx, job.id)
    assert await event_status(job.event_id) == "failed"
    assert await generation_count(job.event_id) == 0  # refunded

@pytest.mark.asyncio
async def test_idempotent_completed_job_noop(worker_ctx, completed_job):
    await run_generation(worker_ctx, completed_job.id)  # must not raise or double-write
```

- [ ] **Step 2: Run test to verify it fails**

Run: `pytest tests/test_worker_generate.py -v`
Expected: FAIL — module missing

- [ ] **Step 3: Write minimal implementation**

Implement `run_generation` per interface; `PreparedImage` carries downscaled bytes + `media_id`. Distinguish `RecapValidationError`/provider errors (infra → refund) from a genuine "not enough usable images" business error. `workers/settings.py` defines ARQ `WorkerSettings` with `functions=[run_generation, ...maintenance]` and Redis from settings.

- [ ] **Step 4: Run test to verify it passes**

Run: `pytest tests/test_worker_generate.py -v`
Expected: PASS (3 passed)

- [ ] **Step 5: Commit**

```bash
git add app/workers/settings.py app/workers/generate.py app/api/recap.py tests/test_worker_generate.py
git commit -m "feat: ARQ generation worker with idempotency and refund"
```

---

### Task 19: Maintenance tasks (watchdog + cleanup)

**Files:**
- Create: `app/workers/maintenance.py`
- Modify: `app/workers/settings.py` (cron schedule)
- Test: `tests/test_maintenance.py`

**Interfaces:**
- Produces: `async watchdog(ctx)` — mark `processing` jobs older than 15 min as `failed` and their events `failed` (refund free attempt). `async cleanup(ctx)` — delete `pending` media rows/objects older than 24h and `rejected` objects. Registered as ARQ cron (watchdog every 10 min, cleanup hourly).

- [ ] **Step 1: Write the failing test**

```python
# tests/test_maintenance.py
import pytest
from app.workers.maintenance import watchdog, cleanup

@pytest.mark.asyncio
async def test_watchdog_fails_stale_jobs(worker_ctx, stale_processing_job):
    await watchdog(worker_ctx)
    assert await job_status(stale_processing_job.id) == "failed"

@pytest.mark.asyncio
async def test_cleanup_removes_old_pending(worker_ctx, old_pending_media):
    await cleanup(worker_ctx)
    assert not await media_exists(old_pending_media.id)
```

- [ ] **Step 2: Run test to verify it fails**

Run: `pytest tests/test_maintenance.py -v`
Expected: FAIL — module missing

- [ ] **Step 3: Write minimal implementation**

Implement both tasks; wire cron in `settings.py`.

- [ ] **Step 4: Run test to verify it passes**

Run: `pytest tests/test_maintenance.py -v`
Expected: PASS (2 passed)

- [ ] **Step 5: Commit**

```bash
git add app/workers/maintenance.py app/workers/settings.py tests/test_maintenance.py
git commit -m "feat: watchdog and cleanup maintenance tasks"
```

---

# Phase 6 — Entitlements hook, guest web page, hardening, acceptance

### Task 20: Minimal guest upload web page

**Files:**
- Create: `web/index.html`, `web/upload.js`
- Modify: `app/main.py` (serve `web/` static in non-prod; production serves via CDN)
- Test: `tests/test_web_page_served.py`

**Interfaces:**
- Produces: a mobile-first page at `/i/{token}` (dev) that: calls `GET /v1/public/invites/{token}`, multi-selects photos, client-side compresses to ≤1024px/≤10MB, `POST .../uploads`, PUTs each to `upload_url` with exact `Content-Type`, then `POST .../complete`. No credentials in the browser. This unblocks the manual acceptance scenario.

- [ ] **Step 1: Write the failing test**

```python
# tests/test_web_page_served.py
import pytest

@pytest.mark.asyncio
async def test_upload_page_served_in_dev(client):
    r = await client.get("/i/anytoken")
    assert r.status_code == 200 and "text/html" in r.headers["content-type"]
```

- [ ] **Step 2: Run test to verify it fails**

Run: `pytest tests/test_web_page_served.py -v`
Expected: FAIL — route missing

- [ ] **Step 3: Write minimal implementation**

Serve `web/index.html` for `/i/{token}` in non-production. `upload.js` implements the fetch/compress/PUT/complete flow using `<input type=file multiple accept="image/*">` and canvas downscaling.

- [ ] **Step 4: Run test to verify it passes**

Run: `pytest tests/test_web_page_served.py -v`
Expected: PASS

- [ ] **Step 5: Commit**

```bash
git add web/ app/main.py tests/test_web_page_served.py
git commit -m "feat: minimal guest upload web page"
```

---

### Task 21: Entitlement hook — mock Event Pack activation

**Files:**
- Create: `app/api/purchases.py`, `app/schemas/purchases.py`
- Modify: `app/api/events.py` (event response reflects tier), `app/main.py`
- Test: `tests/test_entitlement_hook.py`

**Interfaces:**
- Produces: `POST /v1/events/{id}/entitlement/mock-activate` (dev/non-prod only) that creates a `purchases` row `status=active`, sets event `recap_access_tier=event_pack`, raises `photo_limit` to 150 and `generation_limit` to null. Real StoreKit receipt verification is a later pass (spec explicitly defers). Event responses reflect the upgraded limits and `watermark_required:false`.

- [ ] **Step 1: Write the failing test**

```python
# tests/test_entitlement_hook.py
import pytest

@pytest.mark.asyncio
async def test_mock_activate_upgrades_event(auth_client, make_event):
    ev = await make_event(auth_client)
    r = await auth_client.post(f"/v1/events/{ev['id']}/entitlement/mock-activate")
    assert r.status_code == 200
    detail = (await auth_client.get(f"/v1/events/{ev['id']}")).json()
    assert detail["recap_access_tier"] == "event_pack"
    assert detail["limits"]["photo_limit"] == 150
    assert detail["limits"]["watermark_required"] is False
    assert detail["limits"]["visible_card_limit"] == 6
```

- [ ] **Step 2: Run test to verify it fails**

Run: `pytest tests/test_entitlement_hook.py -v`
Expected: FAIL — route missing

- [ ] **Step 3: Write minimal implementation**

Implement mock activation guarded to non-production; recompute limits from tier on every event response via `limits_for_tier`.

- [ ] **Step 4: Run test to verify it passes**

Run: `pytest tests/test_entitlement_hook.py -v`
Expected: PASS

- [ ] **Step 5: Commit**

```bash
git add app/api/purchases.py app/schemas/purchases.py app/api/events.py app/main.py tests/test_entitlement_hook.py
git commit -m "feat: mock Event Pack entitlement activation"
```

---

### Task 22: CORS, per-surface rate limits, and safe logging wiring

**Files:**
- Modify: `app/main.py` (CORS + rate-limit deps), `app/core/logging.py`
- Test: `tests/test_hardening.py`

**Interfaces:**
- Produces: CORS allowing only `r2_public_upload_origin` + dev origins (never `*` with credentials). Rate-limit dependencies applied on: `/auth/apple` 10/min/IP, public invite lookup 60/min/IP, signed upload 10/min/(invite+IP), completion 30/min/(invite+IP), generation 3/hour/user, invite rotation 10/day/event. Logging middleware records `request_id`, method, path, status, and (when safe) event id — and never tokens/URLs/image payloads.

- [ ] **Step 1: Write the failing test**

```python
# tests/test_hardening.py
import pytest

@pytest.mark.asyncio
async def test_cors_disallows_unknown_origin(client):
    r = await client.get("/v1/health", headers={"Origin": "https://evil.example"})
    assert r.headers.get("access-control-allow-origin") != "https://evil.example"

@pytest.mark.asyncio
async def test_auth_apple_rate_limited(client, patch_jwks):
    from tests.helpers.apple_fake import make_apple_token
    tok = make_apple_token(sub="s", aud="berat.secgin.After-Story")
    last = None
    for _ in range(12):
        last = await client.post("/v1/auth/apple", json={"identity_token": tok})
    assert last.status_code == 429
```

- [ ] **Step 2: Run test to verify it fails**

Run: `pytest tests/test_hardening.py -v`
Expected: FAIL — no CORS/limits wired

- [ ] **Step 3: Write minimal implementation**

Add `CORSMiddleware` with explicit origins; attach rate-limit dependencies per route; finalize safe logging.

- [ ] **Step 4: Run test to verify it passes**

Run: `pytest tests/test_hardening.py -v`
Expected: PASS (2 passed)

- [ ] **Step 5: Commit**

```bash
git add app/main.py app/core/logging.py tests/test_hardening.py
git commit -m "feat: CORS, per-surface rate limits, safe logging"
```

---

### Task 23: Full-suite green + README + deploy notes + acceptance walkthrough

**Files:**
- Modify: `README.md`
- Create: `docs/ACCEPTANCE.md`, `Procfile` or `render.yaml`/`fly.toml`
- Test: whole suite

**Interfaces:**
- Produces: documented local run (`docker compose up`, `alembic upgrade head`, `uvicorn app.main:create_app --factory`, `arq app.workers.settings.WorkerSettings`), env setup from `.env.example`, and the spec §12 manual end-to-end acceptance script codified in `docs/ACCEPTANCE.md`.

- [ ] **Step 1: Run the whole suite**

Run: `pytest -q`
Expected: all tests from Tasks 1–22 PASS.

- [ ] **Step 2: Verify migrations from empty DB**

Run: `dropdb afterstory_test 2>/dev/null; createdb afterstory_test && alembic upgrade head`
Expected: full schema created with no error (spec DoD).

- [ ] **Step 3: Write README + deploy config + ACCEPTANCE.md**

Document the two processes (web + worker), the R2 bucket privacy requirement, and the 10-step manual acceptance scenario from spec §12.

- [ ] **Step 4: Confirm OpenAPI matches**

Run: `uvicorn app.main:create_app --factory &` then `curl -s localhost:8000/v1/openapi.json | jq '.paths | keys'`
Expected: every `/v1` path from this plan present.

- [ ] **Step 5: Commit**

```bash
git add README.md docs/ACCEPTANCE.md render.yaml
git commit -m "docs: run/deploy instructions and acceptance walkthrough"
```

---

## Self-Review

**Spec coverage** (spec §→task): §1 scope → all; §2 layout → Task 1/file structure; §3 limits → Tasks 7,8,13,17; §4 schema → Task 3; §5 auth/authz → Tasks 4,5,6,8; §6 conventions → Task 2; §7.1 auth → Task 6; §7.2 events → Tasks 8,9; §7.3 invite meta → Tasks 9,12; §7.4 uploads → Tasks 10,13,14; §7.5 review → Task 15; §7.6 generation/jobs/recap → Task 17; §8 recap schema + worker pipeline → Tasks 16,18; §9 retries/idempotency/watchdog → Tasks 17,18,19; §10 rate limits/CORS/logging → Tasks 11,22; §11 env → Task 1; §12 tests + acceptance → every task's tests + Task 23; §13 iOS handoff → out of scope (separate iOS plan); §14 DoD → Task 23. **No uncovered spec requirement remains** (§13 is explicitly a future iOS plan).

**Placeholder scan:** No TBD/TODO/"add validation" left; every code step shows real code or a precise interface description with the exact validation rules.

**Type consistency:** `Limits` fields identical across Tasks 7/8/21; `RecapPayload`/`Award` names consistent Tasks 16/18; `resolve_owned_event` / `resolve_active_invite` / `get_current_user` names stable across deps consumers; `storage_key_for(event_id, media_id)` used identically in Tasks 10/13; `run_generation(ctx, job_id)` consistent Tasks 17/18.

**Known deferrals (matching spec):** real StoreKit receipt validation (Task 21 is a mock hook), APNs push (polling-first; add later), video processing, web host dashboard.
