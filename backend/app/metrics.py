"""Prometheus metrics, served by the API at GET /metrics.

Three sources:
- HTTP traffic of the API process: MetricsMiddleware counts every request by endpoint
  *pattern* (/documents/{doc_id}, never the id itself: one series per endpoint, not per
  document), method and status, and times it.
- Events in the workers: RQ forks a new process for every job, so a counter kept in a worker's
  memory dies with the job. Workers add to counters in a Redis hash instead (count()), and the
  API reports them on each scrape. Redis is shared, so every worker's counts add up.
- Current state, read on each scrape: documents by status from Postgres, the job queue and
  live workers from Redis.

Host (VM) and per-container usage come from node-exporter and monitoring/container-exporter, not from here.
"""
import logging
import time
from datetime import datetime, timedelta, timezone

from prometheus_client import CONTENT_TYPE_LATEST, REGISTRY, Counter, Gauge, Histogram, generate_latest
from prometheus_client.core import CounterMetricFamily, GaugeMetricFamily

log = logging.getLogger("invoicelens.metrics")
COUNTERS_KEY = "invoicelens:metrics"
SKIP_PATHS = {"/metrics", "/health"}  # scrapes and health probes would drown the real traffic

HTTP_REQUESTS = Counter("invoicelens_http_requests_total", "API requests (endpoint hit count)",
                        ["method", "route", "status"])
HTTP_LATENCY = Histogram("invoicelens_http_request_duration_seconds", "API request duration",
                         ["method", "route"],
                         buckets=(.005, .01, .025, .05, .1, .25, .5, 1, 2.5, 5, 10, 30))
HTTP_IN_PROGRESS = Gauge("invoicelens_http_requests_in_progress", "API requests being served", ["method"])
UPLOADS_REFUSED = Counter("invoicelens_uploads_refused_total", "Files refused at upload by a guardrail",
                          ["reason"])


class MetricsMiddleware:
    """Pure ASGI (not BaseHTTPMiddleware), so streamed file downloads pass through untouched."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http" or scope["path"] in SKIP_PATHS:
            return await self.app(scope, receive, send)
        method, status = scope["method"], 500  # 500 if the app raises before responding

        async def send_and_record(message):
            nonlocal status
            if message["type"] == "http.response.start":
                status = message["status"]
            await send(message)

        HTTP_IN_PROGRESS.labels(method).inc()
        start = time.perf_counter()
        try:
            await self.app(scope, receive, send_and_record)
        finally:
            # FastAPI puts the matched route in the scope; unknown paths share one label
            route = getattr(scope.get("route"), "path", None) or "unmatched"
            HTTP_REQUESTS.labels(method, route, str(status)).inc()
            HTTP_LATENCY.labels(method, route).observe(time.perf_counter() - start)
            HTTP_IN_PROGRESS.labels(method).dec()


def refusal_reason(message: str) -> str:
    """A small, fixed set of labels for refused uploads (never the free-text message)."""
    m = message.lower()
    for key, words in (("unsupported_type", ("aren't supported", "isn't supported", "no extension",
                                             "unrecognised", "is not a", "not an ")),
                       ("password_protected", ("password",)),
                       ("unreadable_image", ("the image", "pages checked", "blank")),
                       ("corrupted", ("corrupted", "damaged", "incomplete", "malformed", "no data", "decode")),
                       ("empty", ("empty",))):
        if any(w in m for w in words):
            return key
    return "other"


# ---------- worker-side counters, kept in Redis ----------

def count(name: str, amount: int = 1, **labels: str) -> None:
    """Add to a counter shared by all processes. Never raises: metrics must not break work."""
    field = "|".join([name, *(f"{k}={v}" for k, v in sorted(labels.items()))])
    try:
        from .jobs import redis_conn
        redis_conn().hincrby(COUNTERS_KEY, field, amount)
    except Exception:  # noqa: BLE001
        log.debug("metric %s not recorded", field, exc_info=True)


def count_tokens(provider: str, kind: str, model: str, usage) -> None:
    """Tokens of one AI call: a Gemini usage_metadata, or a dict of type -> count (Claude).
    input includes images and cached tokens; thinking is billed as output but counted
    apart, so output + thinking is the billed output."""
    if usage is None:
        return
    try:
        counts = usage if isinstance(usage, dict) else {
            "input": getattr(usage, "prompt_token_count", None),
            "output": getattr(usage, "candidates_token_count", None) or getattr(usage, "response_token_count", None),
            "thinking": getattr(usage, "thoughts_token_count", None)}
        for type_, n in counts.items():
            if n:
                count("llm_tokens", int(n), provider=provider, kind=kind, model=model, type=type_)
    except Exception:  # noqa: BLE001  never break a job over a metric
        log.debug("token counts not recorded", exc_info=True)


COUNTER_HELP = {
    "gemini_requests": "Gemini API calls by kind (classify, extract, vision, embed) and outcome",
    "llm_tokens": "AI tokens by provider (gemini, anthropic), kind, model and type (input, output, thinking)",
    "gemini_failures": "Requests Gemini gave up on, by kind, reason and what the fallback model did "
                       "(ok: Claude answered; failed: Claude failed too; off: no fallback configured)",
    "documents_processed": "Documents finished by the workers, by final status",
    "invoices_extracted": "Invoices saved by the workers",
}


def live_workers(workers) -> int:
    """Workers with a recent heartbeat. RQ's own registry also lists workers that were killed
    (seen: entries with only a day-old last_heartbeat and no expiry), until it is cleaned."""
    now = datetime.now(timezone.utc)
    n = 0
    for w in workers:
        hb = w.last_heartbeat
        if hb is None:
            continue
        if hb.tzinfo is None:
            hb = hb.replace(tzinfo=timezone.utc)
        if now - hb < timedelta(seconds=(w.worker_ttl or 420) + 60):  # the expiry RQ gives a live worker
            n += 1
    return n


class StateCollector:
    """Read on every scrape: Redis counters, queue, workers and document state."""

    def collect(self):
        up = GaugeMetricFamily("invoicelens_dependency_up", "1 if the API can reach it", labels=["dependency"])
        yield from self._redis_metrics(up)
        yield from self._db_metrics(up)
        yield up

    def _redis_metrics(self, up: GaugeMetricFamily):
        try:
            from rq import Worker
            from rq.registry import FailedJobRegistry, ScheduledJobRegistry, StartedJobRegistry

            from .jobs import get_queue, redis_conn
            r, q = redis_conn(), get_queue()
            raw = r.hgetall(COUNTERS_KEY)
            queue = GaugeMetricFamily("invoicelens_queue_jobs", "Jobs in the documents queue", labels=["state"])
            queue.add_metric(["queued"], q.count)
            queue.add_metric(["started"], StartedJobRegistry(queue=q).count)
            queue.add_metric(["scheduled_retry"], ScheduledJobRegistry(queue=q).count)
            queue.add_metric(["failed"], FailedJobRegistry(queue=q).count)
            workers = GaugeMetricFamily("invoicelens_workers", "RQ workers alive (recent heartbeat)")
            workers.add_metric([], live_workers(Worker.all(queue=q)))
            up.add_metric(["redis"], 1)
        except Exception:  # noqa: BLE001
            log.warning("metrics: Redis unavailable", exc_info=True)
            up.add_metric(["redis"], 0)
            return
        families: dict[str, CounterMetricFamily] = {}
        for field, value in raw.items():
            name, *pairs = field.decode().split("|")
            labels = dict(p.split("=", 1) for p in pairs)
            if name not in families:
                families[name] = CounterMetricFamily(f"invoicelens_{name}", COUNTER_HELP.get(name, name),
                                                     labels=sorted(labels))
            families[name].add_metric([labels[k] for k in sorted(labels)], int(value))
        yield from families.values()
        yield queue
        yield workers

    def _db_metrics(self, up: GaugeMetricFamily):
        try:
            from sqlalchemy import text

            from .db import engine
            with engine.connect() as c:
                c.execute(text("SET LOCAL statement_timeout = 2000"))
                by_status = c.execute(text("SELECT status, count(*) FROM documents GROUP BY status")).all()
                review = c.execute(text("SELECT count(*) FROM invoices WHERE needs_review")).scalar()
                recent = c.execute(text(
                    "SELECT count(*), avg(processing_ms) / 1000.0 FROM documents "
                    "WHERE processing_ms IS NOT NULL AND updated_at > now() - interval '1 hour'")).one()
        except Exception:  # noqa: BLE001
            log.warning("metrics: Postgres unavailable", exc_info=True)
            up.add_metric(["postgres"], 0)
            return
        docs = GaugeMetricFamily("invoicelens_documents", "Documents by current status", labels=["status"])
        for status in ("queued", "processing", "extracting_fields", "completed", "needs_review", "not_invoice", "failed"):
            docs.add_metric([status], dict(by_status).get(status, 0))
        yield docs
        g = GaugeMetricFamily("invoicelens_invoices_needing_review", "Invoices waiting for a person")
        g.add_metric([], review or 0)
        yield g
        g = GaugeMetricFamily("invoicelens_documents_finished_last_hour", "Documents finished in the last hour")
        g.add_metric([], recent[0] or 0)
        yield g
        g = GaugeMetricFamily("invoicelens_processing_seconds_avg_last_hour",
                              "Mean processing time per document, last hour")
        g.add_metric([], float(recent[1] or 0))
        yield g
        up.add_metric(["postgres"], 1)


_registered = False


def register_state_collector() -> None:
    global _registered
    if not _registered:
        REGISTRY.register(StateCollector())
        _registered = True


def render() -> tuple[bytes, str]:
    return generate_latest(REGISTRY), CONTENT_TYPE_LATEST
