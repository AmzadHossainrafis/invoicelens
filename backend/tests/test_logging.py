"""Logging: format, request ids, document ids across threads, and what must never be logged."""
import json
import logging
import sys
from concurrent.futures import ThreadPoolExecutor

import pytest
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient

from app import logging_setup
from tests.test_api import client  # noqa: F401 (fixture)
from app.logging_setup import (JsonFormatter, RequestLogMiddleware, TextFormatter, document_id_var,
                               request_id_var, run_in_context, setup_logging)

API_LOG = "invoicelens.api"


@pytest.fixture
def fresh_logging(monkeypatch):
    """Let setup_logging run again, and put the root logger back afterwards."""
    root = logging.getLogger()
    saved = list(root.handlers), root.level, logging.getLogRecordFactory()
    monkeypatch.setattr(logging_setup, "_configured", False)
    yield root
    for h in list(root.handlers):
        root.removeHandler(h)
    for h in saved[0]:
        root.addHandler(h)
    root.setLevel(saved[1])
    logging.setLogRecordFactory(saved[2])


def record(msg="hello %s", args=("world",), exc_info=None, **extra):
    return logging.getLogger("invoicelens.test").makeRecord("invoicelens.test", logging.INFO, __file__, 1,
                                                           msg, args, exc_info, extra=extra or None)


# ---------- setup ----------

def test_setup_is_idempotent_and_quiets_http_clients(fresh_logging):
    setup_logging(level="DEBUG", fmt="text", file="")
    handlers = list(fresh_logging.handlers)
    setup_logging(level="DEBUG", fmt="json", file="")  # second call: no change, no duplicate lines
    assert fresh_logging.handlers == handlers and len(handlers) == 1
    assert isinstance(handlers[0].formatter, TextFormatter) and fresh_logging.level == logging.DEBUG
    for name in ("httpx", "anthropic", "google_genai"):  # they log every call, with URLs
        assert logging.getLogger(name).level == logging.WARNING
    assert logging.getLogger("uvicorn.access").disabled  # the middleware logs requests instead


def test_json_format_and_log_file(fresh_logging, tmp_path):
    path = tmp_path / "app.log"
    setup_logging(level="INFO", fmt="json", file=str(path))
    token = document_id_var.set("doc-123")
    try:
        logging.getLogger("invoicelens.test").info("finished %s", "ok", extra={"pages": 3})
    finally:
        document_id_var.reset(token)
    for h in fresh_logging.handlers:
        h.flush()
    line = json.loads(path.read_text().strip().splitlines()[-1])
    assert line["msg"] == "finished ok" and line["level"] == "INFO" and line["logger"] == "invoicelens.test"
    assert line["document_id"] == "doc-123" and line["pages"] == 3 and line["ts"].endswith("+00:00")
    assert "request_id" not in line  # not in a request


def test_unwritable_log_file_falls_back_to_stdout(fresh_logging, tmp_path, capsys):
    setup_logging(level="INFO", fmt="text", file=str(tmp_path / "missing-dir" / "app.log"))
    assert len(fresh_logging.handlers) == 1  # stdout only, and the process keeps running
    assert "cannot write the log file, logging to stdout only" in capsys.readouterr().out


def test_shared_log_file_rotates_by_copy_and_truncate(tmp_path):
    log = tmp_path / "worker.log"
    writer = open(log, "a", encoding="utf-8")  # a process that keeps the file open, as workers do
    writer.write("old line\n" * 20); writer.flush()
    (tmp_path / "api.log").write_text("small\n")
    for i in range(1, 6):
        (tmp_path / f"worker.log.{i}").write_text(f"backup {i}")
    assert logging_setup.rotate_logs(str(tmp_path), max_bytes=100, keep=5) == ["worker.log"]
    assert (tmp_path / "worker.log.1").read_text() == "old line\n" * 20
    assert (tmp_path / "worker.log.5").read_text() == "backup 4"  # the oldest (backup 5) dropped
    assert not (tmp_path / "worker.log.6").exists() and (tmp_path / "api.log").read_text() == "small\n"
    writer.write("new line\n"); writer.close()  # the open writer carries on at the start of the file
    assert log.read_text() == "new line\n"


# ---------- formatters ----------

def test_text_format_shows_context_only_when_there_is_some():
    plain = TextFormatter().format(record())
    assert plain.endswith(" INFO invoicelens.test hello world")
    rec = record()
    rec.request_id, rec.document_id = "abc123", "0f1e2d3c-aaaa-bbbb"
    assert "invoicelens.test [req=abc123 doc=0f1e2d3c] hello world" in TextFormatter().format(rec)


def test_json_format_includes_extras_and_exceptions():
    try:
        raise ValueError("boom")
    except ValueError:
        rec = record(exc_info=sys.exc_info(), status=200, route="/documents/{doc_id}")
    out = json.loads(JsonFormatter().format(rec))
    assert out["status"] == 200 and out["route"] == "/documents/{doc_id}"
    assert "ValueError: boom" in out["exc"]
    assert not {"args", "levelno", "pathname", "lineno", "context"} & set(out)  # no LogRecord internals


# ---------- API requests ----------

def tiny_app():
    app = FastAPI()

    @app.get("/items/{item_id}")
    def item(item_id: int):
        logging.getLogger("invoicelens.test").info("inside the handler")
        return {"id": item_id, "request_id": request_id_var.get()}

    @app.get("/broken")
    def broken():
        raise HTTPException(503, "down")

    @app.get("/health")
    def health():
        return {"status": "ok"}

    app.add_middleware(RequestLogMiddleware)
    return TestClient(app)


def api_lines(caplog):
    return [r for r in caplog.records if r.name == API_LOG]


def test_request_is_logged_with_route_status_and_duration(caplog):
    caplog.set_level(logging.INFO)
    r = tiny_app().get("/items/7?q=secret-search-term")
    rid = r.headers["x-request-id"]
    assert len(rid) == 16 and r.json()["request_id"] == rid
    (line,) = api_lines(caplog)
    assert line.getMessage().startswith("GET /items/7 200 ")
    assert (line.method, line.path, line.route, line.status) == ("GET", "/items/7", "/items/{item_id}", 200)
    assert line.duration_ms >= 0 and line.request_id == rid
    inner = next(r for r in caplog.records if r.getMessage() == "inside the handler")
    assert getattr(inner, "request_id", None) == rid  # handler logs carry the same id
    assert "secret-search-term" not in caplog.text  # query strings can hold invoice data


@pytest.mark.parametrize("incoming,echoed", [
    ("support-ticket-42", True),
    ("x" * 65, False),             # too long
    ("bad id\nINFO forged", False),  # would forge a log line
])
def test_client_request_id_is_echoed_only_when_safe(caplog, incoming, echoed):
    caplog.set_level(logging.INFO)
    rid = tiny_app().get("/items/1", headers={"X-Request-ID": incoming}).headers["x-request-id"]
    assert (rid == incoming) is echoed
    assert api_lines(caplog)[0].request_id == rid


def test_server_errors_are_logged_as_errors_and_probes_not_at_all(caplog):
    caplog.set_level(logging.INFO)
    c = tiny_app()
    c.get("/health")
    c.get("/broken")
    (line,) = api_lines(caplog)
    assert line.status == 503 and line.levelno == logging.ERROR


# ---------- workers ----------

def test_document_id_follows_the_work_into_threads():
    seen = []
    token = document_id_var.set("doc-abc")
    try:
        with ThreadPoolExecutor(3) as pool:
            list(pool.map(run_in_context(lambda _: seen.append(document_id_var.get())), range(3)))
            bare = pool.submit(document_id_var.get).result()
    finally:
        document_id_var.reset(token)
    assert seen == ["doc-abc"] * 3
    assert bare is None  # why run_in_context exists: the pool does not carry context by itself


# ---------- the real app ----------

def test_pipeline_logs_name_the_document_never_the_file_or_key(client, caplog, tmp_path):
    from tests.test_api import KEY, invoice_text, make_pdf, upload
    caplog.set_level(logging.INFO)
    pdf = make_pdf(tmp_path / "Confidential-Acme-Payroll.pdf", invoice_text("L-1"))
    (doc,) = upload(client, pdf)
    client.post("/documents", files=[("files", ("Secret-Plans.exe", b"MZ"))], headers=KEY)
    inv = client.get(f"/documents/{doc['id']}", headers=KEY).json()["invoices"][0]
    client.patch(f"/invoices/{inv['id']}", json={"total": 111.0, "note": "typo on the scan"}, headers=KEY)

    msgs = [r.getMessage() for r in caplog.records]
    assert f"upload accepted: document {doc['id']}, pdf, {pdf.stat().st_size} bytes" in msgs
    assert "upload refused: unsupported_type (.exe)" in msgs
    assert any(m.startswith(f"invoice {inv['id']} corrected: ") and "total" in m for m in msgs)
    worker = [r for r in caplog.records if r.name == "invoicelens.tasks"]
    assert [r.getMessage().split(":")[0] for r in worker] == ["processing started", "processing finished"]
    assert all(r.document_id == doc["id"] for r in worker)  # set by process_document
    assert next(r for r in worker if r.getMessage().startswith("processing finished")).status == "completed"
    assert document_id_var.get() is None  # reset when the job ends
    for secret in ("Confidential-Acme-Payroll", "Secret-Plans", KEY["X-API-Key"], "typo on the scan", "111.0"):
        assert secret not in caplog.text, secret
