from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from .api import documents, invoices, search
from .config import settings
from .db import init_db


@asynccontextmanager
async def lifespan(_app: FastAPI):
    Path(settings.upload_dir).mkdir(parents=True, exist_ok=True)
    init_db()
    yield


app = FastAPI(
    title="InvoiceLens API",
    version="0.2.0",
    description="Upload financial documents, extract invoices with AI, validate, cross-check and search. "
                "All endpoints except /health require the X-API-Key header.",
    lifespan=lifespan,
)
app.add_middleware(CORSMiddleware, allow_origins=settings.cors_origins.split(","),
                   allow_methods=["GET", "POST", "PATCH"], allow_headers=["X-API-Key", "Content-Type"])


@app.get("/health", tags=["health"])
def health():
    return {"status": "ok"}


app.include_router(documents.router)
app.include_router(invoices.router)
app.include_router(search.router)
