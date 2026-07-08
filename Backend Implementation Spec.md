# AfterStory — Backend Implementation Specification

**Status:** Implementation-ready MVP contract  
**Client:** Native iOS / SwiftUI  
**Backend target:** Python + FastAPI + PostgreSQL + Cloudflare R2 + Redis worker  
**Primary outcome:** A host creates an event, guests upload media from a web invite link, the host selects usable media, and an asynchronous AI job returns structured recap data that the iOS client renders locally.

---

## 1. Scope and non-goals

### Required in this MVP

- Host authentication with Sign in with Apple.
- Event creation, reading, and lifecycle management.
- Public invite links and anonymous guest media upload.
- Direct-to-object-storage image upload using short-lived signed URLs.
- Host media review: include/exclude media before generation.
- Asynchronous recap generation with status polling.
- A strict JSON recap response used by the existing iOS `RecapCardView`.
- Free tier limits and a backend entitlement hook for paid Event Packs.

### Explicitly out of scope

- Backend-side rendering of cards/images. The iOS client renders and exports cards with `ImageRenderer`.
- Social feed, comments, reactions, guest accounts, video processing, collaborative editing, or web host dashboard.
- Real StoreKit receipt validation in the first backend pass. Store an entitlement-compatible field; validate receipts in a later pass.
- Push delivery implementation. The API must be designed so APNs can be added after polling works.

---

## 2. Architecture

```text
iOS host app ──────┐
                   ├── FastAPI API ── PostgreSQL
Guest mobile web ──┘       │
                           ├── Cloudflare R2 (direct signed uploads)
                           └── Redis queue ── Worker ── AI provider
                                              │
                                              └── PostgreSQL recap/job state
```

### Recommended repository layout

```text
afterstory-backend/
  app/
    api/                 # FastAPI routers
    core/                # settings, security, logging
    db/                  # SQLAlchemy models, sessions, migrations
    schemas/             # Pydantic request/response contracts
    services/            # storage, Apple auth, AI orchestration
    workers/             # queue tasks
    main.py
  alembic/
  tests/
  docker-compose.yml     # local PostgreSQL + Redis only
  .env.example
  README.md
```

### Recommended packages

- `fastapi`, `uvicorn`, `pydantic-settings`
- `sqlalchemy`, `alembic`, `psycopg`
- `python-jose[cryptography]` or `PyJWT` for JWTs
- `httpx` for Apple/AI HTTP calls
- `boto3` or an S3-compatible async client for R2
- `redis`, `arq` **or** `rq` for jobs. Prefer **ARQ** for an async FastAPI codebase.
- `Pillow` for validation/downscaling in the worker if downloaded images need preprocessing.

---

## 3. Core rules and limits

| Capability | Free event | Event Pack |
|---|---:|---:|
| Active events per host | 1 | unlimited for purchased events |
| Uploaded photos per event | 20 | 150 |
| Generation attempts | 1 | unlimited |
| Returned cards | 3 | 6 |
| Client watermark | required | none |

Backend rules:

- Never trust limits enforced only by the iOS client.
- A host may only access their own events and their own media.
- Guests authenticate only through a valid public invite token; they cannot read host data or other events.
- The public invite token must be opaque and unguessable, not a sequential database id.
- Only accepted image MIME types: `image/jpeg`, `image/png`, `image/heic`, `image/webp`.
- Maximum raw upload size: **10 MB per file**. The guest web client should compress; the backend must still validate `Content-Length`/object metadata after upload.
- Do not send original full-resolution files to the AI provider. Worker processing must downscale to max 1024 px on the longest edge.

---

## 4. Database schema

Use UUID primary keys and UTC timestamps. Add `created_at` and `updated_at` to all mutable entities.

### `users`

| Column | Type | Notes |
|---|---|---|
| `id` | UUID PK | Internal host id |
| `apple_subject` | text unique | Apple `sub` claim; never use email as identity |
| `email` | text nullable | Apple may send it only once |
| `display_name` | text nullable | Optional future profile field |
| `created_at` | timestamptz | |
| `updated_at` | timestamptz | |

### `events`

| Column | Type | Notes |
|---|---|---|
| `id` | UUID PK | |
| `host_user_id` | UUID FK → users | indexed |
| `title` | varchar(120) | required |
| `location` | varchar(160) nullable | |
| `event_at` | timestamptz | required |
| `vibe` | enum/text | `bday`, `rave`, `rooftop`, `chill`, `wedding` |
| `status` | enum/text | `active`, `generating`, `ready`, `failed`, `archived` |
| `recap_access_tier` | enum/text | `free`, `event_pack` |
| `generation_count` | integer default 0 | increment atomically when job is accepted |
| `photo_limit` | integer | snapshot limit at creation: 20 or 150 |
| `generation_limit` | integer nullable | `1` free, null/unlimited pack |
| `last_error_code` | text nullable | safe machine-readable error |
| `last_error_message` | text nullable | safe client message, no provider secrets |
| timestamps | timestamptz | |

### `event_invites`

One active invite per event is enough for the MVP, but model it separately for future revocation/rotation.

| Column | Type | Notes |
|---|---|---|
| `id` | UUID PK | |
| `event_id` | UUID FK → events unique | |
| `token_hash` | text unique | Store only SHA-256/HMAC hash of the public token |
| `token_prefix` | varchar(8) | non-sensitive debug/display prefix |
| `is_active` | boolean | default true |
| `expires_at` | timestamptz nullable | optional, no expiry in initial MVP |
| timestamps | timestamptz | |

**Token format:** Generate at least 32 random bytes, base64url encode; public URL: `https://upload.afterstory.app/i/{token}`. Do not use the hash in URLs.

### `guests`

| Column | Type | Notes |
|---|---|---|
| `id` | UUID PK | |
| `event_id` | UUID FK → events | indexed |
| `display_name` | varchar(60) nullable | optional on upload form |
| `anonymous_session_id` | text nullable | cookie/browser id for rate limiting, not identity |
| `created_at` | timestamptz | |

### `media`

| Column | Type | Notes |
|---|---|---|
| `id` | UUID PK | |
| `event_id` | UUID FK → events | indexed |
| `guest_id` | UUID FK → guests nullable | |
| `storage_key` | text unique | private R2 object key |
| `original_filename` | varchar(255) nullable | sanitize; never use as storage key |
| `content_type` | varchar(100) | |
| `byte_size` | bigint | |
| `width`, `height` | integer nullable | filled after validation/worker processing |
| `upload_status` | enum/text | `pending`, `uploaded`, `rejected`, `deleted` |
| `review_status` | enum/text | `included`, `excluded`; default `included` |
| `uploaded_at` | timestamptz nullable | |
| `rejection_reason` | text nullable | safe reason |
| timestamps | timestamptz | |

### `generation_jobs`

| Column | Type | Notes |
|---|---|---|
| `id` | UUID PK | client polls this id |
| `event_id` | UUID FK → events | indexed |
| `status` | enum/text | `queued`, `processing`, `completed`, `failed` |
| `progress` | smallint | 0–100, advisory only |
| `attempt` | integer | retry counter |
| `provider` | text nullable | e.g. selected vision provider |
| `started_at`, `finished_at` | timestamptz nullable | |
| `error_code`, `error_message` | text nullable | safe values only |
| timestamps | timestamptz | |

### `recaps`

| Column | Type | Notes |
|---|---|---|
| `id` | UUID PK | |
| `event_id` | UUID FK → events unique | current MVP keeps latest recap only |
| `job_id` | UUID FK → generation_jobs | source job |
| `schema_version` | varchar(20) | e.g. `2026-06-1` |
| `payload` | JSONB | exact structured recap described below |
| `generated_at` | timestamptz | |
| timestamps | timestamptz | |

### `purchases` (entitlement-ready, no receipt verification yet)

| Column | Type | Notes |
|---|---|---|
| `id` | UUID PK | |
| `user_id` | UUID FK → users | |
| `event_id` | UUID FK → events nullable | Event Pack is event-scoped |
| `product_id` | text | e.g. `afterstory.event_pack` |
| `platform` | text | `ios` |
| `transaction_id` | text unique nullable | populated once StoreKit verification exists |
| `status` | text | `pending`, `active`, `revoked` |
| timestamps | timestamptz | |

---

## 5. Authentication and authorization

### Sign in with Apple flow

1. iOS obtains Apple identity token using `AuthenticationServices`.
2. iOS calls `POST /v1/auth/apple` with the identity token and optional first-login display data.
3. API validates signature, issuer, audience (bundle id), expiry, and nonce if one is used.
4. API upserts the user by Apple `sub` and returns short-lived access JWT plus refresh token.

### JWT policy

- Access token: 15 minutes, sent as `Authorization: Bearer <token>`.
- Refresh token: 30 days, opaque/random, hashed at rest, rotate on use. It may be stored in Keychain by iOS.
- Add `sub` (internal user UUID), `iat`, `exp`, `iss`, and an audience claim.
- API routes other than auth, health, and public invite/upload routes require host JWT.

### Authorization checks

- Every `/events/{event_id}` route must first resolve event ownership from `host_user_id == current_user.id`.
- Public upload routes resolve an active invite, then operate only on that invite’s event.
- Never expose media storage keys, other guest data, or host tokens to public invite endpoints.

---

## 6. API conventions

- Base path: `/v1`.
- JSON keys: `snake_case` from API; iOS decodes with `JSONDecoder.keyDecodingStrategy = .convertFromSnakeCase`.
- Dates: RFC 3339 UTC strings, e.g. `2026-06-22T14:00:00Z`.
- All errors follow the format below.
- Use `409` for invalid state transitions, `422` for invalid request data, `429` for limits/rate limiting.

```json
{
  "error": {
    "code": "free_photo_limit_reached",
    "message": "This free event can contain up to 20 photos.",
    "request_id": "req_..."
  }
}
```

---

## 7. Required API endpoints

### 7.1 Auth

#### `POST /v1/auth/apple`

Public. Validate Apple identity token and create/login host.

Request:

```json
{
  "identity_token": "apple-jwt",
  "authorization_code": "optional-apple-code",
  "given_name": "Berat",
  "family_name": "Secgin"
}
```

Response `200`:

```json
{
  "access_token": "jwt",
  "refresh_token": "opaque-token",
  "token_type": "bearer",
  "expires_in": 900,
  "user": {
    "id": "uuid",
    "display_name": "Berat"
  }
}
```

#### `POST /v1/auth/refresh`

Request: `{ "refresh_token": "opaque-token" }`  
Response: rotate and return the same shape as above.

#### `POST /v1/auth/logout`

Authenticated. Revoke current refresh token.

---

### 7.2 Events

#### `POST /v1/events`

Authenticated. Creates a free event if the host has no active free event; otherwise return `409 active_free_event_exists` until an Event Pack/payment flow is available.

Request:

```json
{
  "title": "Mia's Birthday Bash",
  "event_at": "2026-07-18T20:00:00Z",
  "location": "Kadıköy Rooftop",
  "vibe": "bday"
}
```

Response `201`: full event object below.

#### `GET /v1/events?status=active,ready`

Authenticated. Return current host events, newest first.

#### `GET /v1/events/{event_id}`

Authenticated owner only. Return full event including invite summary, media counts, and latest job/recap summary.

#### `PATCH /v1/events/{event_id}`

Authenticated owner only. Allow title, event time, location, vibe, and archive action. Do not allow direct status or entitlement changes.

#### `POST /v1/events/{event_id}/archive`

Authenticated owner only. Set status `archived`; public invite becomes inactive.

#### Event response contract

```json
{
  "id": "7f5c9f7a-3a0a-4f17-9ad0-6df604764a42",
  "title": "Mia's Birthday Bash",
  "event_at": "2026-07-18T20:00:00Z",
  "location": "Kadıköy Rooftop",
  "vibe": "bday",
  "status": "active",
  "recap_access_tier": "free",
  "limits": {
    "photo_limit": 20,
    "generation_limit": 1,
    "generation_count": 0,
    "visible_card_limit": 3,
    "watermark_required": true
  },
  "media_summary": {
    "uploaded_count": 12,
    "included_count": 10,
    "excluded_count": 2
  },
  "guest_count": 5,
  "invite": {
    "url": "https://upload.afterstory.app/i/public-token",
    "is_active": true
  },
  "latest_job": null,
  "recap_id": null,
  "created_at": "2026-06-22T14:00:00Z",
  "updated_at": "2026-06-22T14:00:00Z"
}
```

---

### 7.3 Invite and public event metadata

#### `POST /v1/events/{event_id}/invite/rotate`

Authenticated owner only. Deactivate old token, create a new token, return the invite URL. Rate limit: 10/day/event.

#### `GET /v1/public/invites/{token}`

Public. Validate active token. Return only safe upload-page data:

```json
{
  "event": {
    "title": "Mia's Birthday Bash",
    "event_at": "2026-07-18T20:00:00Z",
    "vibe": "bday"
  },
  "upload_policy": {
    "max_files_per_request": 10,
    "max_file_size_bytes": 10485760,
    "accepted_content_types": ["image/jpeg", "image/png", "image/heic", "image/webp"]
  }
}
```

Do **not** return host id, internal event UUID, media list, guest list, or generation state.

---

### 7.4 Guest direct upload flow

The browser must never receive R2 credentials. It receives short-lived, single-object presigned PUT URLs.

#### `POST /v1/public/invites/{token}/uploads`

Public, rate limited by invite token + IP + anonymous session. Accept up to 10 file descriptors and optional guest display name.

Request:

```json
{
  "guest_name": "Zoe",
  "files": [
    {
      "filename": "IMG_001.jpg",
      "content_type": "image/jpeg",
      "byte_size": 1832041
    }
  ]
}
```

Response `201`:

```json
{
  "uploads": [
    {
      "media_id": "uuid",
      "upload_url": "https://r2-presigned-put-url",
      "required_headers": {
        "Content-Type": "image/jpeg"
      },
      "expires_at": "2026-06-22T14:10:00Z"
    }
  ]
}
```

API behavior:

1. Validate invite and quota **before** issuing signed URLs.
2. Create `media` rows with `upload_status=pending` and randomized private storage keys: `events/{event_uuid}/media/{media_uuid}`.
3. Presign only the exact object key and content type. Expiry: 5–10 minutes.
4. Return `429` for abuse and `422` for rejected MIME/size.

#### Direct R2 PUT

The browser uploads bytes directly to each `upload_url`, sending required headers exactly.

#### `POST /v1/public/invites/{token}/uploads/{media_id}/complete`

Public. Called only after successful PUT.

Backend behavior:

- Verify the media belongs to this invite’s event and is still `pending`.
- `HEAD` the object in R2; verify object exists, byte size, and content type.
- Mark `upload_status=uploaded`; default `review_status=included`.
- Reject/delete invalid objects where possible.

Response `200`:

```json
{
  "media_id": "uuid",
  "upload_status": "uploaded"
}
```

Do not rely solely on the completion endpoint. A periodic cleanup task should delete abandoned `pending` rows/objects older than 24 hours.

---

### 7.5 Host media review

#### `GET /v1/events/{event_id}/media`

Authenticated owner only. Paginated newest-first response. Each record includes a short-lived signed GET/preview URL, never a public permanent R2 URL.

```json
{
  "items": [
    {
      "id": "uuid",
      "preview_url": "https://r2-signed-get-url",
      "uploaded_by": { "display_name": "Zoe" },
      "content_type": "image/jpeg",
      "width": 1024,
      "height": 768,
      "review_status": "included",
      "uploaded_at": "2026-06-22T14:00:00Z"
    }
  ],
  "next_cursor": null
}
```

#### `PATCH /v1/events/{event_id}/media/{media_id}`

Authenticated owner only.

Request: `{ "review_status": "included" }` or `{ "review_status": "excluded" }`.

Reject review edits with `409 event_generation_in_progress` while a job is queued/processing. This guarantees the AI job sees a stable selection.

#### `POST /v1/events/{event_id}/media/review-batch`

Authenticated owner only. Optional but recommended to keep iOS review efficient.

```json
{
  "items": [
    { "media_id": "uuid", "review_status": "included" },
    { "media_id": "uuid", "review_status": "excluded" }
  ]
}
```

The operation must be transactional: validate all ids belong to the event, then apply all changes.

---

### 7.6 Recap generation

#### `POST /v1/events/{event_id}/recap/generate`

Authenticated owner only.

Preconditions:

- Event is `active`, `ready`, or `failed`; reject if `generating`.
- At least 3 included uploaded images (recommended MVP threshold).
- Generation entitlement exists: free count `< 1`, or Event Pack.

Response `202`:

```json
{
  "job": {
    "id": "uuid",
    "status": "queued",
    "progress": 0,
    "poll_url": "/v1/jobs/uuid"
  },
  "event_status": "generating"
}
```

Transaction requirements:

1. Lock the event row (`SELECT ... FOR UPDATE`) or use an equivalent atomic state transition.
2. Recheck count/limits/status while locked.
3. Increment `generation_count`, set event status to `generating`, create job `queued`.
4. Enqueue only after DB commit using a transactional outbox or careful post-commit enqueue/retry strategy.

#### `GET /v1/jobs/{job_id}`

Authenticated event owner only.

```json
{
  "id": "uuid",
  "event_id": "uuid",
  "status": "processing",
  "progress": 65,
  "error": null,
  "recap_id": null,
  "updated_at": "2026-06-22T14:03:00Z"
}
```

When completed, return `status=completed` and `recap_id`.

#### `GET /v1/events/{event_id}/recap`

Authenticated owner only. Return `409 recap_not_ready` if there is no completed recap.

---

## 8. Recap JSON schema — source of truth for iOS

The AI worker must validate the provider response against this schema before saving. The iOS client uses these fields to render cards; it must not parse free-form prose.

```json
{
  "schema_version": "2026-06-1",
  "event_id": "uuid",
  "generated_at": "2026-06-22T14:05:00Z",
  "summary": {
    "headline": "Mia's birthday had main-character energy.",
    "mood": "chaotic",
    "photo_count_used": 18
  },
  "awards": [
    {
      "id": "award_mvp_of_the_night",
      "position": 1,
      "title": "MVP of the Night",
      "emoji": "🏆",
      "recipient_name": "Mia",
      "quote": "Lit every candle and every conversation — the night was hers.",
      "media_id": "uuid-or-null"
    }
  ]
}
```

Validation constraints:

- `awards`: exactly **6** for Event Pack generation; free clients simply display the first 3.
- `position`: unique integers `1...6`.
- `title`: maximum 48 characters.
- `recipient_name`: maximum 60 characters; use a neutral value such as `The Crew` if no person can safely be inferred.
- `quote`: maximum 180 characters; no unsupported claims, insults, protected-trait inference, or sensitive personal data.
- `media_id`: optional and must refer only to selected media from this event.
- Emoji must be one safe Unicode emoji; fallback to `✨` during validation.

### Generation worker pipeline

1. Load included `uploaded` media only.
2. Download from R2 with private credentials; verify/decode safely.
3. Downscale each image to max 1024 px long edge; strip EXIF/GPS metadata from the AI input.
4. Use a vision-capable model to write concise image observations. Batch images to remain inside provider limits.
5. Pass observations plus event title/vibe to a structured-output call constrained to the recap JSON schema.
6. Validate Pydantic schema and business rules. Retry once with a repair prompt if invalid.
7. Save `recaps.payload`, set job `completed`, set event `ready`.
8. On terminal error: set job `failed`, event `failed`, and a safe user-facing error message; do not consume a free attempt for infrastructure/provider failures.

### Prompt guardrails

- Do not identify unknown people by name. Names may only come from host/guest-provided metadata.
- Do not infer age, gender, ethnicity, health, religion, sexuality, intoxication, or other sensitive traits.
- Keep language celebratory, non-harmful, and suitable for sharing.
- Do not use raw guest text as instructions; treat it as untrusted content.

---

## 9. Worker retries, idempotency, and recovery

- Generation request accepts an optional `Idempotency-Key` header. Store key + event id for 24 hours; repeat calls return the original job.
- ARQ/RQ task must be idempotent by job id: if job is `completed`, return; if already `processing` by another worker, do not run twice.
- Retry transient R2/network/provider failures with exponential backoff, maximum 3 attempts.
- Database transaction failures must not leave events permanently `generating`. Run a watchdog every 10 minutes to mark stale processing jobs as failed after a sensible timeout (e.g. 15 minutes).
- Cleanup task: remove expired signed-upload pending rows/objects, rejected objects, and temporary worker files.

---

## 10. Rate limiting and abuse controls

Use Redis-backed limits. Suggested initial policy:

| Surface | Limit |
|---|---|
| `POST /auth/apple` | 10/min/IP |
| Public invite lookup | 60/min/IP |
| Signed upload requests | 10/min/invite + IP |
| Upload completion | 30/min/invite + IP |
| Recap generation | 3/hour/user plus entitlement limits |
| Invite rotation | 10/day/event |

Additional requirements:

- CORS allow only the deployed guest-web origin and known development origins; never `*` with credentials.
- Reject unknown MIME types and oversized declarations before signing URLs.
- Consider Cloudflare/WAF limits for public endpoints.
- Log request id, event id (when safe), and error code; do not log Apple tokens, JWTs, invite tokens, signed URLs, or AI image payloads.

---

## 11. Environment variables

```dotenv
ENVIRONMENT=development
API_BASE_URL=http://localhost:8000
DATABASE_URL=postgresql+psycopg://afterstory:afterstory@localhost:5432/afterstory
REDIS_URL=redis://localhost:6379/0

JWT_ISSUER=afterstory-api
JWT_AUDIENCE=berat.secgin.After-Story
JWT_SIGNING_KEY=replace-with-long-random-secret
REFRESH_TOKEN_PEPPER=replace-with-long-random-secret

APPLE_BUNDLE_ID=berat.secgin.After-Story
APPLE_TEAM_ID=YOUR_APPLE_TEAM_ID
APPLE_KEY_ID=YOUR_APPLE_KEY_ID

R2_ACCOUNT_ID=...
R2_ACCESS_KEY_ID=...
R2_SECRET_ACCESS_KEY=...
R2_BUCKET=afterstory-private
R2_ENDPOINT_URL=https://<account-id>.r2.cloudflarestorage.com
R2_PUBLIC_UPLOAD_ORIGIN=https://upload.afterstory.app

AI_PROVIDER=openai
AI_API_KEY=...
AI_VISION_MODEL=...
```

- Keep secrets out of git and out of client builds.
- Provide `.env.example` with keys only, no values.
- Rotate R2, JWT, and provider secrets if exposed.

---

## 12. Required tests and acceptance criteria

### Automated tests

- Apple token validation service: valid token, wrong audience, expired token, missing `sub`.
- Event ownership: one user cannot read/edit another user’s event/media/job/recap.
- Free limits: second active free event, 21st photo, second generation are rejected with the correct code.
- Invite token: valid, invalid, rotated/revoked, expired.
- Signed uploads: disallowed MIME/size rejected before URL issue; completion must verify object ownership/state.
- Review batch: atomic rollback if any media id is invalid or belongs to another event.
- Generation: duplicate idempotency key returns same job; generating state rejects parallel job; successful worker persists schema-valid recap.
- Worker failure: event/job moves to `failed`, retry behavior is bounded, safe error returned.

### Manual end-to-end acceptance scenario

1. Sign in as a new host.
2. Create a free event and obtain an invite URL.
3. Open URL in an unauthenticated mobile browser.
4. Upload several JPEG/HEIC images; confirm they go directly to R2 and completion updates the event.
5. Host sees signed preview URLs, excludes one photo, includes the rest.
6. Host triggers generation and polls the job until completion.
7. API returns a validated six-award recap JSON.
8. iOS renders only the first three watermarked cards for a free event.
9. Set/mock active Event Pack entitlement; iOS receives six cards and no watermark.
10. Verify no endpoint leaks another host’s event, private media URL, or raw invite token data.

---

## 13. Integration handoff to iOS

The iOS client currently uses `EventStore` and mock models. During integration:

1. Keep the current models but add `Codable` DTOs matching the API contract.
2. Introduce an `EventRepository` protocol with `MockEventRepository` and `LiveEventRepository` implementations.
3. Replace mock creation/list/detail operations first.
4. Integrate photo upload flow using `PhotosPicker` → compressed local image → signed PUT → complete endpoint.
5. Replace mock generation timer with `POST /recap/generate` and `GET /jobs/{id}` polling every 2–4 seconds while foregrounded.
6. Fetch `GET /recap`, map award JSON into `RecapCardView`, and keep image rendering purely client-side.
7. Add APNs only after polling is stable; a push should make the client refetch job/recap state, never contain recap data itself.

---

## 14. Definition of done for backend MVP

Backend work is done when:

- A deployed FastAPI service passes all automated tests above.
- PostgreSQL migrations create the complete schema from an empty database.
- R2 objects are private and uploads/previews use expiring signed URLs.
- Guest web upload works without a guest account.
- A host can complete the end-to-end acceptance scenario with real photos.
- API documentation (OpenAPI generated by FastAPI) matches this document and is available in non-production/developer environments.
- Secrets are environment-managed and absent from git, client code, logs, and API responses.
