from contextlib import asynccontextmanager
from pathlib import Path

import math

from fastapi import FastAPI, Request
from fastapi.encoders import jsonable_encoder
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse, Response

from .api import accounts, documents, invoices, search
from .config import settings
from .db import init_db
from .logging_setup import RequestLogMiddleware, setup_logging
from .metrics import MetricsMiddleware, register_state_collector, render

setup_logging()


@asynccontextmanager
async def lifespan(_app: FastAPI):
    Path(settings.upload_dir).mkdir(parents=True, exist_ok=True)
    init_db()
    yield


app = FastAPI(
    title="InvoiceLens API",
    version="0.2.0",
    description="Upload financial documents, extract invoices with AI, validate, cross-check and search. "
                "All endpoints except /health and /metrics require the X-API-Key header. Every data "
                "endpoint also needs a signed-in user: `Authorization: Bearer <token>` from "
                "/auth/login or /auth/signup. A user only ever sees their current workspace's data.",
    lifespan=lifespan,
)
app.add_middleware(CORSMiddleware, allow_origins=settings.cors_origins.split(","),
                   allow_methods=["GET", "POST", "PATCH", "DELETE"],
                   allow_headers=["X-API-Key", "Authorization", "Content-Type"])
app.add_middleware(MetricsMiddleware)
app.add_middleware(RequestLogMiddleware)  # added last = outermost: it sees every request, sets its request id
register_state_collector()


def _json_safe(v):
    """NaN/Infinity are not valid JSON: show them as text instead of failing the response."""
    if isinstance(v, float) and not math.isfinite(v):
        return str(v)
    if isinstance(v, dict):
        return {k: _json_safe(x) for k, x in v.items()}
    if isinstance(v, list):
        return [_json_safe(x) for x in v]
    return v


@app.exception_handler(RequestValidationError)
async def validation_error(_request: Request, exc: RequestValidationError):
    # same body as FastAPI's default handler, but a rejected NaN in "input" can't turn the 422 into a 500
    return JSONResponse(status_code=422, content={"detail": _json_safe(jsonable_encoder(exc.errors()))})


@app.get("/health", tags=["health"])
def health():
    return {"status": "ok"}


@app.get("/metrics", tags=["health"], response_class=Response,
         summary="Prometheus metrics (no API key: counts only, never document content)")
def metrics():
    body, content_type = render()
    return Response(body, media_type=content_type)


app.include_router(accounts.router)
app.include_router(documents.router)
app.include_router(invoices.router)
app.include_router(search.router)
