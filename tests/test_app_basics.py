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
    assert body["message"]
    assert r.headers.get("x-request-id")
