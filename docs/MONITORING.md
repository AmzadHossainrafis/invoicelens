# Monitoring

Prometheus collects metrics every 15 seconds and keeps them for 15 days. Grafana shows them on one dashboard, **InvoiceLens**, which opens as the home page.

| | Address | Notes |
|---|---|---|
| Grafana | <http://localhost:3001> | User `admin`, password `GRAFANA_ADMIN_PASSWORD` from `.env` |
| Prometheus | <http://localhost:9090> | Queries, targets (Status › Targets), alerts |
| API metrics | <http://localhost:8000/metrics> | Raw Prometheus format |

Everything starts with the rest of the stack (`docker compose up -d`). All ports are bound to `127.0.0.1`.

## What is collected

```
API (FastAPI) ──/metrics──┐
node-exporter (VM) ───────┤
container-exporter ───────┼──> Prometheus ──> Grafana
Prometheus itself ────────┘
```

| Source | Service | What |
|---|---|---|
| API traffic | `api`, `GET /metrics` | Every request, by endpoint, method and status; duration; requests in progress; uploads refused by the guardrails |
| Worker events | workers write counters to Redis; `/metrics` reports them | Gemini calls by kind and outcome; Gemini input, output and thinking tokens; documents finished by status and file type; invoices extracted |
| Current state | read on each scrape | Documents by status (Postgres), queue and retries (Redis), workers with a recent heartbeat, invoices needing review, Postgres/Redis reachable |
| VM usage | `node-exporter` | CPU (by mode), memory, root disk, disk I/O, network per interface, load, uptime |
| Containers | `container-exporter` | CPU and memory of every container |

### Endpoint hit count

`invoicelens_http_requests_total{method, route, status}` counts each request under its route **pattern**, e.g. `/documents/{doc_id}`, so all documents share one series. Unknown paths share `route="unmatched"`. `/metrics` and `/health` are not counted, because scrapes and health checks would drown out real traffic.

Useful queries:

```promql
# hits per endpoint over the last 24 h
sort_desc(sum by (method, route) (increase(invoicelens_http_requests_total[24h])))

# 4xx and 5xx per endpoint
sum by (route, status) (increase(invoicelens_http_requests_total{status=~"[45].."}[1h]))

# p95 latency per endpoint
histogram_quantile(0.95, sum by (le, route) (rate(invoicelens_http_request_duration_seconds_bucket[5m])))

# Gemini calls today, by kind and outcome (the free tier allows about 500 generation calls a day)
sum by (kind, outcome) (increase(invoicelens_gemini_requests_total[24h]))
```

### Gemini tokens

Every Gemini call adds the token counts the API reports to `invoicelens_gemini_tokens_total{kind, type, model}`:

| `type` | What | Billed as |
|---|---|---|
| `input` | Everything sent: prompt, page images (vision), texts to embed. Includes cached tokens | input |
| `output` | The answer | output |
| `thinking` | The model's reasoning; 0 while `GEMINI_THINKING_BUDGET=0` | output |

- Tokens are counted as soon as a response arrives, before it is parsed. A response that turns out not to be valid JSON is still billed, so it is counted, and so are the retries that follow it. A call that fails (rate limit, timeout, server error) returns no tokens and counts none.
- Embeddings have input tokens only. They are counted when the API reports them (the response total, or else the per-text counts). If it reports neither, nothing is counted for that call.
- The dashboard's **Gemini tokens** row shows input, output and thinking tokens for the selected range, tokens per document, tokens per minute by type and by call, and an exact all-time total per model. The selected-range figures use Prometheus `increase()`, which estimates. To compare with the Gemini bill, use the all-time table or the raw counter.

```promql
# exact totals since counting began, per model and type
sum by (model, type) (invoicelens_gemini_tokens_total)

# tokens per finished document over the last 24 h
sum(increase(invoicelens_gemini_tokens_total[24h])) / sum(increase(invoicelens_documents_processed_total[24h]))
```

## Metrics reference

| Metric | Type | Labels |
|---|---|---|
| `invoicelens_http_requests_total` | counter | `method`, `route`, `status` |
| `invoicelens_http_request_duration_seconds` | histogram | `method`, `route` |
| `invoicelens_http_requests_in_progress` | gauge | `method` |
| `invoicelens_uploads_refused_total` | counter | `reason`: `unsupported_type`, `corrupted`, `password_protected`, `unreadable_image`, `empty`, `other` |
| `invoicelens_gemini_requests_total` | counter | `kind`: `extract`, `vision`, `embed`; `outcome`: `ok`, `rate_limited`, `quota_exhausted`, `api_error`, `timeout`, `network_error`, `invalid_response` |
| `invoicelens_gemini_tokens_total` | counter | `kind`: `extract`, `vision`, `embed`; `type`: `input`, `output`, `thinking`; `model` |
| `invoicelens_documents_processed_total` | counter | `status`: `completed`, `needs_review`, `failed`; `file_type` |
| `invoicelens_invoices_extracted_total` | counter | |
| `invoicelens_documents` | gauge | `status` |
| `invoicelens_invoices_needing_review` | gauge | |
| `invoicelens_documents_finished_last_hour`, `invoicelens_processing_seconds_avg_last_hour` | gauge | |
| `invoicelens_queue_jobs` | gauge | `state`: `queued`, `started`, `scheduled_retry`, `failed` |
| `invoicelens_workers` | gauge | |
| `invoicelens_dependency_up` | gauge | `dependency`: `postgres`, `redis` |
| `container_cpu_seconds_total`, `container_memory_working_set_bytes`, `container_memory_limit_bytes` | counter, gauge | `name`, `project`, `service` |
| `node_*` | | standard node-exporter metrics |

## Alerts

`monitoring/prometheus/alerts.yml` defines 9 rules, which are shown at <http://localhost:9090/alerts>. They are: API down, Postgres or Redis unreachable, no workers, queue backlog, more than 5% 5xx, Gemini quota exhausted, and VM CPU, memory or disk above 90%. No Alertmanager is configured, so nothing is sent anywhere. To get notifications, add an Alertmanager or use Grafana alerting.

## Design notes

- **Worker counters live in Redis.** RQ forks a new process for every job, so a counter kept in a worker's memory would be lost when the job ends. Workers add to a Redis hash (`invoicelens:metrics`) with `HINCRBY`, and the API reports it. A Redis failure never breaks a job: recording a metric is best-effort. If Redis loses its data, the counters restart from zero, and Prometheus treats that as a counter reset.
- **Workers alive** counts workers whose heartbeat is recent, not RQ's registry. The registry also lists workers that were killed until it is cleaned; on the development machine it reported 4 workers when 2 were running.
- **node-exporter runs on the host network**, so it reports the VM's own network interfaces rather than a container's. It listens only on the Docker bridge address (`NODE_EXPORTER_ADDR`, default `172.17.0.1`), which containers can reach and the LAN cannot. If your bridge has another address (`ip -4 addr show docker0`), set `NODE_EXPORTER_ADDR` in `.env`.
- **container-exporter replaces cAdvisor.** With Docker 29's containerd image store, cAdvisor (v0.49 and v0.53 were tried) cannot match cgroups to containers and reports no container names. The exporter (`monitoring/container-exporter/exporter.py`, standard library only) reads CPU and memory from `/sys/fs/cgroup` and container names from `/var/lib/docker/containers`, through read-only mounts. It does not use the Docker socket. It needs cgroup v2. It runs as root only so it can read Docker's container folder.
- **`/metrics` needs no API key**, because Prometheus has to scrape it. It exposes only counts and timings, never document content, file names or ids. The web app's proxy does not forward it.
- The tests use Redis database 15 and their own Postgres database, so running them never changes the live counters.
