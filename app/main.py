import uuid

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

from app.api import health
from app.core.config import get_settings
from app.core.errors import ApiError


def create_app() -> FastAPI:
    app = FastAPI(
        title="AfterStory API",
        docs_url="/v1/docs",
        openapi_url="/v1/openapi.json",
    )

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
            content={
                "error": {
                    "code": exc.code,
                    "message": exc.message,
                    "request_id": getattr(request.state, "request_id", "req_unknown"),
                }
            },
        )

    app.include_router(health.router, prefix="/v1")

    if get_settings().environment != "production":  # test-only boom route

        @app.get("/v1/__boom")
        async def boom():
            raise ApiError(418, "boom", "boom")

    return app
