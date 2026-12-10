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
| Worker events | workers write counters to Redis; `/metrics` reports them | Gemini calls by kind and outcome; Gemini failures and whether the fallback model answered; input, output and thinking tokens per provider and model; documents finished by status and file type; invoices extracted |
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

### AI tokens (Gemini and the fallback model)

Every AI call adds the token counts the provider reports to `invoicelens_llm_tokens_total{provider, kind, type, model}`. `provider` is `gemini`, or `anthropic` for the fallback model.

| `type` | What | Billed as |
|---|---|---|
| `input` | Everything sent: prompt, page images (vision), texts to embed. Includes cached tokens | input |
| `output` | The answer | output |
| `thinking` | The model's reasoning; 0 while `GEMINI_THINKING_BUDGET=0`. The fallback model runs without thinking | output |

- Tokens are counted as soon as a response arrives, before it is parsed. A response that turns out not to be valid JSON is still billed, so it is counted, and so are the retries that follow it. A call that fails (rate limit, timeout, server error) returns no tokens and counts none.
- Embeddings have input tokens only, and are always Gemini. They are counted when the API reports them (the response total, or else the per-text counts). If it reports neither, nothing is counted for that call.
- The dashboard's **AI tokens** row shows input, output and thinking tokens for the selected range, tokens per document, tokens per minute by type and by call, and an exact all-time total per provider and model. The selected-range figures use Prometheus `increase()`, which estimates. To compare with a bill, use the all-time table or the raw counter.

```promql
# exact totals since counting began, per provider, model and type
sum by (provider, model, type) (invoicelens_llm_tokens_total)

# tokens per finished document over the last 24 h
sum(increase(invoicelens_llm_tokens_total[24h])) / sum(increase(invoicelens_documents_processed_total[24h]))
```

### Gemini failures and the fallback model

When Gemini cannot answer an extraction request, the same request (prompt, page images, JSON schema) goes to the fallback model, Claude (`FALLBACK_MODEL`), if `ANTHROPIC_API_KEY` is set. Each such failure adds one to `invoicelens_gemini_failures_total{kind, reason, fallback}`:

| Label | Values |
|---|---|
| `kind` | `classify`, `extract`, `vision` (embeddings have no fallback: Anthropic has no embedding API) |
| `reason` | `quota_exhausted`, `rate_limited`, `api_error`, `timeout`, `network_error`, `invalid_response`, `not_configured` (no Gemini key) |
| `fallback` | `ok`: Claude answered, the document is processed as usual. `failed`: Claude failed too; the Gemini error stands. `off`: no `ANTHROPIC_API_KEY` |

Gemini gets `GEMINI_ATTEMPTS_BEFORE_FALLBACK` tries (default 2) before failing over. A used-up daily quota fails over at once, since retrying cannot help until it resets. The dashboard's **Gemini failures and fallback model** row shows both outcomes, failures by reason, and failures per minute.

## Metrics reference

| Metric | Type | Labels |
|---|---|---|
| `invoicelens_http_requests_total` | counter | `method`, `route`, `status` |
| `invoicelens_http_request_duration_seconds` | histogram | `method`, `route` |
| `invoicelens_http_requests_in_progress` | gauge | `method` |
| `invoicelens_uploads_refused_total` | counter | `reason`: `unsupported_type`, `corrupted`, `password_protected`, `unreadable_image`, `empty`, `other` |
| `invoicelens_gemini_requests_total` | counter | `kind`: `classify` (the invoice check), `extract`, `vision`, `embed`; `outcome`: `ok`, `rate_limited`, `quota_exhausted`, `api_error`, `timeout`, `network_error`, `invalid_response` |
| `invoicelens_gemini_failures_total` | counter | `kind`: `classify`, `extract`, `vision`; `reason` (see above); `fallback`: `ok`, `failed`, `off` |
| `invoicelens_llm_tokens_total` | counter | `provider`: `gemini`, `anthropic`; `kind`: `classify`, `extract`, `vision`, `embed`; `type`: `input`, `output`, `thinking`; `model` |
| `invoicelens_documents_processed_total` | counter | `status`: `completed`, `needs_review`, `not_invoice`, `failed`; `file_type` |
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

`monitoring/prometheus/alerts.yml` defines 11 rules, which are shown at <http://localhost:9090/alerts>. They are: API down, Postgres or Redis unreachable, no workers, queue backlog, more than 5% 5xx, Gemini quota exhausted, Gemini failed (fallback answered or not), and VM CPU, memory or disk above 90%. Prometheus has no Alertmanager, so these are shown but not sent.

### Email alerts

Grafana sends email for the two Gemini failure alerts (`monitoring/grafana/provisioning/alerting/`):

| Alert | Severity | Fires when, in the last 5 minutes |
|---|---|---|
| Gemini failed, fallback model answered | warning | Gemini failed and Claude answered: nothing lost, but Gemini needs a look |
| Gemini failed, no answer | critical | Gemini failed and Claude failed too or is not set up: documents are failing |

Emails are grouped by alert and reason, and repeated every 4 hours while the alert lasts. To turn them on, set in `.env` and restart Grafana (`docker compose up -d grafana`):

```bash
SMTP_ENABLED=true
SMTP_HOST=smtp.gmail.com:587       # your provider's SMTP server and port
SMTP_USER=you@gmail.com
SMTP_PASSWORD=...                  # Gmail: an app password (Google account › Security › App passwords)
SMTP_FROM=you@gmail.com
ALERT_EMAIL=ops@example.com        # several: separate with ;
```

To check the setup, open Grafana › Alerting › Contact points › **invoicelens-email** › Test.

## Logs

Every backend process (API, workers, maintenance loop) logs in one format, set up by `backend/app/logging_setup.py`, to two places:

| Where | What | Kept |
|---|---|---|
| `logs/` in the project folder: `api.log`, `worker.log` (both workers), `maintenance.log` | The backend services' logs | Across restarts, rebuilds and `docker compose down`. Rotated at 10 MB, 5 old files kept (`api.log.1` … `api.log.5`): at most 60 MB per service |
| Docker (`docker compose logs`) | Every container, including the web app, Postgres, Redis and Grafana | Only while the container exists. Capped at 3 files of 10 MB per container |

```bash
tail -f logs/worker.log                    # follow the workers
grep 227edb99 logs/worker.log*             # one document's whole run, rotated files included
docker compose logs -f api worker          # the same lines, from Docker
docker compose logs web                    # services without a log file
```

The two workers, their job processes and their threads all append to one `worker.log`. Appending is safe from many processes, but Python's rotating file handler is not (each process would rotate on its own). So the files are rotated by the maintenance loop, every 20 s if needed, by copy and truncate, like logrotate's `copytruncate`. If the log folder is not writable, the services log a warning and carry on with Docker's log only. The tests never write to these files.

```
2026-12-08 13:25:02 INFO invoicelens.documents [req=5f0c2b9e1d7a4c33] upload accepted: document 8c1f…, pdf, 48213 bytes
2026-12-08 13:25:02 INFO invoicelens.api [req=5f0c2b9e1d7a4c33] POST /documents 202 41ms
2026-12-08 13:25:03 INFO invoicelens.tasks [doc=8c1f0a2b] processing started: pdf file, attempt 1
2026-12-08 13:25:06 WARNING invoicelens.llm [doc=8c1f0a2b] Gemini failed (quota_exhausted: …); sending the extract request to claude-haiku-5-5
2026-12-08 13:25:09 INFO invoicelens.tasks [doc=8c1f0a2b] processing finished: completed, 1 page(s), 1 invoice(s), 5.8s
```

- **Request ids.** Each API request gets an id, logged on every line it causes and returned in the `X-Request-ID` response header. A client may send its own `X-Request-ID` (letters, digits, `.`, `_`, `-`, up to 64 characters), which is then used instead. To find what happened to a request someone reports: `docker compose logs api | grep <id>`.
- **Document ids.** Every line written while a document is processed, including the extraction threads, carries `doc=` (the first 8 characters). `docker compose logs worker | grep <first 8 of the id>` shows one document's whole run.
- One line per API request: method, path, status, time. 5xx responses are logged as errors. `/health` and `/metrics` are not logged, because probes and scrapes would bury real requests. Uvicorn's own access log is off.
- Also logged: uploads accepted or refused (with the reason), reprocess requests, invoice corrections (which fields), fallback model use, retries, and failures with their tracebacks.
- **Never logged:** API keys, request and response bodies, document text, extracted values, query strings (search terms can contain invoice data), and file names. Documents are identified by id.

| Variable | Default | |
|---|---|---|
| `LOG_LEVEL` | `INFO` | `DEBUG`, `INFO`, `WARNING`, `ERROR`. HTTP client libraries are kept at `WARNING` at every level, since they log each call |
| `LOG_FORMAT` | `text` | `json`: one JSON object per line (`ts`, `level`, `logger`, `msg`, `request_id`, `document_id`, plus fields such as `route`, `status`, `duration_ms`, `pages`, `invoices`), for Loki, Elasticsearch or CloudWatch |
| `LOG_FILE` | set by `docker-compose.yml` | The file to append to. Compose sets one per service, in `logs/` |

## Design notes

- **Worker counters live in Redis.** RQ forks a new process for every job, so a counter kept in a worker's memory would be lost when the job ends. Workers add to a Redis hash (`invoicelens:metrics`) with `HINCRBY`, and the API reports it. A Redis failure never breaks a job: recording a metric is best-effort. If Redis loses its data, the counters restart from zero, and Prometheus treats that as a counter reset.
- **Workers alive** counts workers whose heartbeat is recent, not RQ's registry. The registry also lists workers that were killed until it is cleaned; on the development machine it reported 4 workers when 2 were running.
- **node-exporter runs on the host network**, so it reports the VM's own network interfaces rather than a container's. It listens only on the Docker bridge address (`NODE_EXPORTER_ADDR`, default `172.17.0.1`), which containers can reach and the LAN cannot. If your bridge has another address (`ip -4 addr show docker0`), set `NODE_EXPORTER_ADDR` in `.env`.
- **container-exporter replaces cAdvisor.** With Docker 29's containerd image store, cAdvisor (v0.49 and v0.53 were tried) cannot match cgroups to containers and reports no container names. The exporter (`monitoring/container-exporter/exporter.py`, standard library only) reads CPU and memory from `/sys/fs/cgroup` and container names from `/var/lib/docker/containers`, through read-only mounts. It does not use the Docker socket. It needs cgroup v2. It runs as root only so it can read Docker's container folder.
- **`/metrics` needs no API key**, because Prometheus has to scrape it. It exposes only counts and timings, never document content, file names or ids. The web app's proxy does not forward it.
- The tests use Redis database 15 and their own Postgres database, so running them never changes the live counters.
