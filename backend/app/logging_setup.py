"""Logging for every InvoiceLens process: API, workers and the maintenance loop.

  LOG_LEVEL   DEBUG | INFO (default) | WARNING | ERROR
  LOG_FORMAT  text (default, for people: docker compose logs) | json (one JSON object per line,
              for a log collector such as Loki, Elasticsearch or CloudWatch)
  LOG_FILE    optional: also append to this file (docker compose sets one per service, in ./logs).
              Many processes may share one file: rotate_logs() rotates it, from the maintenance loop.

Each line carries its context when there is one: the API request id (also returned to the
client in the X-Request-ID header, so a user's report can be matched to the logs) and the
document being processed. Context is kept in contextvars, so it follows the work: into a
request's handlers and into the threads that call Gemini and Claude for one document.

What is never logged: API keys, request and response bodies, document text, and query strings
(search terms can contain invoice data). Document ids are logged, file names are not.
"""
import contextvars
import json
import logging
import os
import re
import shutil
import sys
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path

request_id_var: contextvars.ContextVar[str | None] = contextvars.ContextVar("request_id", default=None)
document_id_var: contextvars.ContextVar[str | None] = contextvars.ContextVar("document_id", default=None)

# chatty below WARNING, and nothing an operator needs: HTTP clients log every call they make
QUIET = ("httpx", "httpx2", "httpcore", "google_genai", "anthropic", "urllib3", "PIL", "multipart",
         "python_multipart", "watchfiles")
_STANDARD = set(vars(logging.LogRecord("", 0, "", 0, "", None, None))) | {"message", "asctime", "taskName",
                                                                         "request_id", "document_id"}
_configured = False


def _add_context(factory):
    def make(*args, **kwargs):
        record = factory(*args, **kwargs)
        record.request_id = request_id_var.get()
        record.document_id = document_id_var.get()
        return record
    return make


class TextFormatter(logging.Formatter):
    """2026-12-08 13:12:11 INFO invoicelens.tasks [doc=1f2e3d4c] document completed"""

    def __init__(self):
        super().__init__("%(asctime)s %(levelname)s %(name)s%(context)s %(message)s", "%Y-%m-%d %H:%M:%S")

    def format(self, record):
        ctx = []
        if getattr(record, "request_id", None):
            ctx.append(f"req={record.request_id}")
        if getattr(record, "document_id", None):
            ctx.append(f"doc={record.document_id[:8]}")
        record.context = f" [{' '.join(ctx)}]" if ctx else ""
        return super().format(record)


class JsonFormatter(logging.Formatter):
    """One JSON object per line. Fields passed with extra={...} are included as they are."""

    def format(self, record):
        out = {"ts": datetime.fromtimestamp(record.created, timezone.utc).isoformat(timespec="milliseconds"),
               "level": record.levelname, "logger": record.name, "msg": record.getMessage()}
        for key in ("request_id", "document_id"):
            if getattr(record, key, None):
                out[key] = getattr(record, key)
        out.update({k: v for k, v in vars(record).items() if k not in _STANDARD and not k.startswith("_")
                    and k != "context"})
        if record.exc_info:
            out["exc"] = self.formatException(record.exc_info)
        return json.dumps(out, default=str, ensure_ascii=False)


def setup_logging(level: str | None = None, fmt: str | None = None, file: str | None = None) -> None:
    """Configure the root logger once per process. Safe to call more than once."""
    global _configured
    from .config import settings
    level = (level or settings.log_level).upper()
    fmt = (fmt or settings.log_format).lower()
    file = file if file is not None else settings.log_file
    if _configured:
        return
    _configured = True

    formatter = JsonFormatter() if fmt == "json" else TextFormatter()
    handlers: list[logging.Handler] = [logging.StreamHandler(sys.stdout)]
    file_error = None
    if file:
        try:
            # plain append (O_APPEND): the 2 workers, their job processes and their threads all write
            # to one file safely. Python's RotatingFileHandler would not: each process would rotate
            # on its own. rotate_logs() rotates instead, by copy and truncate, like logrotate.
            handlers.append(logging.FileHandler(file, mode="a", encoding="utf-8"))
        except OSError as e:  # e.g. the logs folder is not writable: keep running, stdout only
            file_error = e
    root = logging.getLogger()
    for h in list(root.handlers):  # e.g. a basicConfig made earlier
        root.removeHandler(h)
    for h in handlers:
        h.setFormatter(formatter)
        root.addHandler(h)
    root.setLevel(level)
    logging.setLogRecordFactory(_add_context(logging.getLogRecordFactory()))

    for name in QUIET:
        logging.getLogger(name).setLevel(logging.WARNING)
    # uvicorn and RQ: same handlers and format as everything else
    for name in ("uvicorn", "uvicorn.error", "rq", "rq.worker"):
        lg = logging.getLogger(name)
        lg.handlers.clear()
        lg.propagate = True
    logging.getLogger("uvicorn.access").disabled = True  # RequestLogMiddleware logs requests instead
    if file_error:
        logging.getLogger("invoicelens").warning("cannot write the log file, logging to stdout only: %s",
                                                 file_error)


def rotate_logs(directory: str, max_bytes: int = 10_000_000, keep: int = 5) -> list[str]:
    """Rotate every *.log in directory that reached max_bytes: app.log -> app.log.1 ... app.log.<keep>.

    Copy, then truncate in place: the processes writing it keep their open file and, appending,
    carry on at the new end. Lines written between the copy and the truncate (microseconds) are
    lost; that is the usual price of copy-truncate. Returns the names of the files rotated."""
    rotated = []
    for path in sorted(Path(directory).glob("*.log")):
        try:
            if path.stat().st_size < max_bytes:
                continue
            for i in range(keep - 1, 0, -1):
                older = path.with_name(f"{path.name}.{i}")
                if older.exists():
                    older.replace(path.with_name(f"{path.name}.{i + 1}"))
            shutil.copyfile(path, path.with_name(f"{path.name}.1"))
            os.truncate(path, 0)
            rotated.append(path.name)
        except OSError:
            logging.getLogger("invoicelens").warning("could not rotate %s", path.name, exc_info=True)
    return rotated


# ---------- API requests ----------

_REQUEST_ID = re.compile(r"^[A-Za-z0-9._-]{1,64}$")
SKIP_PATHS = {"/health", "/metrics"}  # probes and scrapes every few seconds would bury real requests
log = logging.getLogger("invoicelens.api")


class RequestLogMiddleware:
    """Pure ASGI. One log line per request: method, path, matched route, status, duration.
    Sets the request id (the client's X-Request-ID if it is safe to echo, else a new one)."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        incoming = dict(scope.get("headers") or []).get(b"x-request-id", b"").decode("latin-1")
        rid = incoming if _REQUEST_ID.match(incoming) else uuid.uuid4().hex[:16]
        request_id_var.set(rid)  # each request runs in its own task: this never leaks to another
        status = 500

        async def send_with_id(message):
            nonlocal status
            if message["type"] == "http.response.start":
                status = message["status"]
                message.setdefault("headers", [])
                message["headers"] = [*message["headers"], (b"x-request-id", rid.encode())]
            await send(message)

        start = time.perf_counter()
        try:
            await self.app(scope, receive, send_with_id)
        finally:
            if scope["path"] not in SKIP_PATHS:
                ms = (time.perf_counter() - start) * 1000
                route = getattr(scope.get("route"), "path", None)
                level = logging.ERROR if status >= 500 else logging.INFO
                log.log(level, "%s %s %s %.0fms", scope["method"], scope["path"], status, ms,
                        extra={"method": scope["method"], "path": scope["path"], "route": route,
                               "status": status, "duration_ms": round(ms, 1)})


# ---------- workers ----------

def run_in_context(fn):
    """Wrap fn so it runs with the caller's context (document id) in a worker thread.
    ThreadPoolExecutor does not carry contextvars into its threads by itself."""
    ctx = contextvars.copy_context()

    def call(*args, **kwargs):
        return ctx.copy().run(fn, *args, **kwargs)  # a fresh copy per call: threads run at once
    return call
