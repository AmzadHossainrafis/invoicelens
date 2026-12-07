"""Prometheus metrics: endpoint hit counts, worker counters in Redis, state read on scrape."""
import pytest
from prometheus_client.parser import text_string_to_metric_families

from app import metrics
from app.config import settings

KEY = {"X-API-Key": settings.api_key}


@pytest.fixture
def client(db_session):
    from fastapi.testclient import TestClient
    from app.main import app
    with TestClient(app) as c:
        yield c


@pytest.fixture
def clean_counters():
    from app.jobs import redis_conn
    redis_conn().delete(metrics.COUNTERS_KEY)
    yield
    redis_conn().delete(metrics.COUNTERS_KEY)


def scrape(client) -> dict:
    r = client.get("/metrics")  # no API key: Prometheus scrapes it
    assert r.status_code == 200 and r.headers["content-type"].startswith("text/plain")
    out = {}
    for fam in text_string_to_metric_families(r.text):  # raises on malformed or duplicate output
        for s in fam.samples:
            out[(s.name, tuple(sorted(s.labels.items())))] = s.value
    return out


def hits(m: dict, method: str, route: str, status: str) -> float:
    return m.get(("invoicelens_http_requests_total",
                  (("method", method), ("route", route), ("status", status))), 0)


def test_endpoint_hits_counted_by_route_pattern(client):
    before = scrape(client)
    for doc_id in ("a", "b", "c"):  # three different ids: one series, the route pattern
        client.get(f"/documents/{doc_id}", headers=KEY)
    client.get("/documents", headers=KEY)
    client.get("/documents")  # no key
    after = scrape(client)
    assert hits(after, "GET", "/documents/{doc_id}", "404") - hits(before, "GET", "/documents/{doc_id}", "404") == 3
    assert hits(after, "GET", "/documents", "200") - hits(before, "GET", "/documents", "200") == 1
    assert hits(after, "GET", "/documents", "401") - hits(before, "GET", "/documents", "401") == 1
    assert not any("/documents/a" in str(k) for k in after)  # ids never become labels


def test_unknown_paths_share_one_label_and_scrapes_are_not_counted(client):
    before = scrape(client)
    client.get("/no/such/path/1")
    client.get("/no/such/path/2")
    client.get("/health")
    after = scrape(client)
    assert hits(after, "GET", "unmatched", "404") - hits(before, "GET", "unmatched", "404") == 2
    assert not any(dict(k[1]).get("route") in ("/metrics", "/health") for k in after if k[0].startswith("invoicelens_http"))


def test_latency_histogram_recorded(client):
    client.get("/stats", headers=KEY)
    m = scrape(client)
    assert m[("invoicelens_http_request_duration_seconds_count", (("method", "GET"), ("route", "/stats")))] >= 1


def test_state_from_postgres_and_redis(client):
    m = scrape(client)
    assert m[("invoicelens_dependency_up", (("dependency", "postgres"),))] == 1
    assert m[("invoicelens_dependency_up", (("dependency", "redis"),))] == 1
    assert ("invoicelens_documents", (("status", "completed"),)) in m
    assert ("invoicelens_queue_jobs", (("state", "queued"),)) in m
    assert ("invoicelens_workers", ()) in m


def test_worker_counters_reach_metrics(client, clean_counters):
    metrics.count("gemini_requests", kind="extract", outcome="ok")
    metrics.count("gemini_requests", kind="extract", outcome="ok")
    metrics.count("gemini_requests", kind="embed", outcome="rate_limited")
    metrics.count("documents_processed", status="completed", file_type="pdf")
    metrics.count("invoices_extracted", 3)
    m = scrape(client)
    assert m[("invoicelens_gemini_requests_total", (("kind", "extract"), ("outcome", "ok")))] == 2
    assert m[("invoicelens_gemini_requests_total", (("kind", "embed"), ("outcome", "rate_limited")))] == 1
    assert m[("invoicelens_documents_processed_total", (("file_type", "pdf"), ("status", "completed")))] == 1
    assert m[("invoicelens_invoices_extracted_total", ())] == 3


def test_processing_a_document_counts_it(client, tmp_path, monkeypatch, clean_counters):
    from tests import test_api
    from app import tasks
    from app.ai import extractor
    from app.api import documents as documents_api
    monkeypatch.setattr(settings, "upload_dir", str(tmp_path / "up"))
    (tmp_path / "up").mkdir()
    monkeypatch.setattr(extractor, "generate_json", test_api.fake_generate_json)
    monkeypatch.setattr(tasks, "embed_texts", test_api.fake_embed)
    monkeypatch.setattr(documents_api, "enqueue_document", lambda doc_id, job_id=None: tasks.process_document(doc_id))
    test_api.upload(client, test_api.make_pdf(tmp_path / "a.pdf", test_api.invoice_text("M-1")))
    m = scrape(client)
    assert m[("invoicelens_documents_processed_total", (("file_type", "pdf"), ("status", "completed")))] == 1
    assert m[("invoicelens_invoices_extracted_total", ())] == 1


def test_refused_uploads_counted_by_reason(client, tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "upload_dir", str(tmp_path / "up"))
    (tmp_path / "up").mkdir()
    before = scrape(client)
    files = [("files", ("a.docx", b"PK")), ("files", ("b.pdf", b"%PDF-1.7 garbage")),
             ("files", ("c.csv", b"<html></html>"))]
    client.post("/documents", files=files, headers=KEY)
    after = scrape(client)
    d = lambda r: (after.get(("invoicelens_uploads_refused_total", (("reason", r),)), 0)  # noqa: E731
                   - before.get(("invoicelens_uploads_refused_total", (("reason", r),)), 0))
    assert d("unsupported_type") == 2 and d("corrupted") == 1


def test_counting_never_breaks_work_when_redis_is_down(monkeypatch):
    from app import jobs

    def down():
        raise ConnectionError("redis down")
    monkeypatch.setattr(jobs, "redis_conn", down)
    metrics.count("gemini_requests", kind="extract", outcome="ok")  # must not raise


def test_metrics_still_served_when_dependencies_are_down(client, monkeypatch):
    from app import jobs
    monkeypatch.setattr(jobs, "get_queue", lambda: (_ for _ in ()).throw(ConnectionError("down")))
    m = scrape(client)
    assert m[("invoicelens_dependency_up", (("dependency", "redis"),))] == 0
    assert m[("invoicelens_dependency_up", (("dependency", "postgres"),))] == 1


@pytest.mark.parametrize("message,reason", [
    (".docx files (a Word document) aren't supported. Save it as PDF", "unsupported_type"),
    ("This file is a web page (HTML), which isn't supported.", "unsupported_type"),
    ("The file's content is not a PDF, although its name ends in .pdf.", "unsupported_type"),
    ("PDF is password-protected: remove the password", "password_protected"),
    ("The image can't be read: too blurry to read.", "unreadable_image"),
    ("Corrupted XLSX: the file is incomplete or damaged", "corrupted"),
    ("File is empty", "empty"),
])
def test_refusal_reasons(message, reason):
    assert metrics.refusal_reason(message) == reason


def test_only_workers_with_a_recent_heartbeat_count(client):
    from rq import Worker
    from app.jobs import get_queue, redis_conn
    r, q = redis_conn(), get_queue()
    live = Worker([q], connection=r)
    live.register_birth()
    live.heartbeat()
    # what a killed worker left behind on the real stack: only an old heartbeat, no expiry
    r.hset("rq:worker:ghost", "last_heartbeat", "2020-01-01T00:00:00.000000Z")
    r.sadd("rq:workers", "rq:worker:ghost")
    r.sadd("rq:workers:documents", "rq:worker:ghost")
    try:
        assert Worker.count(queue=q) == 2  # what RQ itself reports
        assert scrape(client)[("invoicelens_workers", ())] == 1
    finally:
        live.register_death()
        r.delete("rq:worker:ghost")
        r.srem("rq:workers", "rq:worker:ghost")
        r.srem("rq:workers:documents", "rq:worker:ghost")
