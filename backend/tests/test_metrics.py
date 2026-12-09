"""Prometheus metrics: endpoint hit counts, worker counters in Redis, state read on scrape."""
import pytest
from prometheus_client.parser import text_string_to_metric_families

from app import metrics
from app.config import settings

from tests.test_api import KEY  # noqa: E402  the same headers the API tests sign in with


@pytest.fixture
def client(db_session):
    from fastapi.testclient import TestClient
    from app.main import app
    from tests.test_api import signup
    with TestClient(app) as c:
        KEY.update(signup(c))
        yield c
    KEY.pop("Authorization", None)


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
    client.get("/documents", headers={"X-API-Key": settings.api_key})  # no session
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


# ---------- Gemini token counts ----------

def fake_gemini(monkeypatch, generate=None, embed=None):
    """Replace the Gemini client: generate/embed are SDK response objects to return."""
    from types import SimpleNamespace

    from app.ai import embeddings, llm
    models = SimpleNamespace(generate_content=lambda **k: generate, embed_content=lambda **k: embed)
    fake = SimpleNamespace(models=models)
    monkeypatch.setattr(llm, "client", lambda: fake)
    monkeypatch.setattr(embeddings, "client", lambda: fake)
    monkeypatch.setattr(embeddings, "cooldown_active", lambda: False)


def gen_response(text, prompt=None, output=None, thinking=None):
    from google.genai import types
    return types.GenerateContentResponse(
        candidates=[types.Candidate(content=types.Content(role="model", parts=[types.Part(text=text)]))],
        usage_metadata=types.GenerateContentResponseUsageMetadata(
            prompt_token_count=prompt, candidates_token_count=output, thoughts_token_count=thinking))


def tokens(m: dict, kind: str, type_: str, model: str | None = None, provider: str = "gemini") -> float:
    model = model or (settings.gemini_embed_model if kind == "embed" else settings.gemini_model)
    return m.get(("invoicelens_llm_tokens_total",
                  (("kind", kind), ("model", model), ("provider", provider), ("type", type_))), 0)


def test_input_output_and_thinking_tokens_counted(client, monkeypatch, clean_counters):
    from app.ai.llm import generate_json
    fake_gemini(monkeypatch, generate=gen_response('{"a": 1}', prompt=1200, output=300, thinking=50))
    generate_json("extract this", {"type": "object"})
    generate_json("extract this", {"type": "object"})
    generate_json(["page image", "text"], {"type": "object"})  # a list of parts is a vision request
    m = scrape(client)
    assert tokens(m, "extract", "input") == 2400
    assert tokens(m, "extract", "output") == 600
    assert tokens(m, "extract", "thinking") == 100
    assert tokens(m, "vision", "input") == 1200 and tokens(m, "vision", "output") == 300


def test_tokens_of_an_unusable_answer_still_counted(client, monkeypatch, clean_counters):
    """Gemini bills a response even when it is not valid JSON."""
    from app.ai.llm import LLMError, generate_json
    fake_gemini(monkeypatch, generate=gen_response("not json", prompt=900, output=40))
    with pytest.raises(LLMError):
        generate_json("extract this", {"type": "object"}, max_retries=2)
    m = scrape(client)
    assert tokens(m, "extract", "input") == 1800 and tokens(m, "extract", "output") == 80


def test_missing_usage_counts_nothing_and_breaks_nothing(client, monkeypatch, clean_counters):
    from app.ai.llm import generate_json
    from google.genai import types
    resp = types.GenerateContentResponse(
        candidates=[types.Candidate(content=types.Content(role="model", parts=[types.Part(text="{}")]))])
    fake_gemini(monkeypatch, generate=resp)
    assert generate_json("x", {"type": "object"}) == {}
    assert not any(k[0] == "invoicelens_llm_tokens_total" for k in scrape(client))


def test_embedding_input_tokens_counted(client, monkeypatch, clean_counters):
    from google.genai import types

    from app.ai.embeddings import embed_texts
    fake_gemini(monkeypatch, embed=types.EmbedContentResponse(
        embeddings=[types.ContentEmbedding(values=[0.1] * 768)] * 2,
        usage_metadata=types.UsageMetadata(prompt_token_count=75)))
    embed_texts(["invoice one", "invoice two"])
    # no total in the response: the per-text counts are added up
    fake_gemini(monkeypatch, embed=types.EmbedContentResponse(embeddings=[
        types.ContentEmbedding(values=[0.1] * 768, statistics=types.ContentEmbeddingStatistics(token_count=n))
        for n in (10, 15)]))
    embed_texts(["invoice three", "invoice four"])
    m = scrape(client)
    assert tokens(m, "embed", "input") == 100
    assert tokens(m, "embed", "output") == 0  # embeddings have no output tokens


def test_token_counting_never_raises():
    metrics.count_tokens("gemini", "extract", "m", object())  # no token fields at all
    metrics.count_tokens("anthropic", "extract", "m", {"input": "not a number"})
