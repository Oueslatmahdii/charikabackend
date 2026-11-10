# Operations (Phase 14)

## Monitoring and error reporting

| Signal | Where | Production |
|---|---|---|
| Liveness / readiness | `GET /api/v1/health` (alive), `/api/v1/health/ready` (checks the database) | load balancer / ECS health checks |
| Request logs | one JSON line per request (`LOG_FORMAT=json`): method, path, status, duration, `request_id` | CloudWatch Logs (container stdout) |
| Errors | 500s are logged with the stack trace and the `request_id` the user sees in the error body | CloudWatch metric filter on `"level": "ERROR"` → alarm (email/SNS); Sentry optional (add `sentry-sdk`, one `init` call) |
| Background jobs | Flower (http://127.0.0.1:5555, login required); task logs | Flower behind the VPN / not exposed; CloudWatch |
| Security events | `Rate limit exceeded`, `Invalid webhook`, lockouts — WARNING lines with rule/IP | metric filter → alarm on spikes |
| Business events | `audit_logs` table (owner view in the app: Activity tab) | same |

Recommended alarms: 5xx rate > 1 % for 5 min · p95 latency > 2 s · ready check failing ·
worker queue length > 100 · database CPU > 80 % / free storage < 20 %.

To find a user's error: they give the `request_id` from the error message → search the logs for it.

## Backups and recovery

Local (Docker):

```powershell
python -m scripts.backup            # dump + files zip in backups/, then a RESTORE DRILL
python -m scripts.backup --keep 14  # same, keeping the 14 newest
python -m scripts.backup --verify backups\charika-YYYYMMDD-HHMMSS.dump
```

The drill restores into a scratch database (`<db>_restore_check`), compares every table's
row count with the live database, then drops it — the live database is never touched.
Last drill: 2026-11-10, all 20 tables identical → **PASSED**.

Restoring for real (data loss incident), deliberately manual:

1. Stop the API and the worker (`docker compose stop worker`, stop uvicorn).
2. `docker compose exec -T db dropdb -U <user> <db>` then `createdb -U <user> <db>`.
3. `docker compose exec -T db pg_restore -U <user> -d <db> --no-owner < backups\charika-….dump`
4. Unzip the matching `storage-….zip` into `storage/`.
5. `alembic upgrade head` (if the dump is older than the code), start everything, check `/api/v1/health/ready`.

Production (AWS, Phase 15): RDS automated backups (7–35 days) + point-in-time recovery,
a monthly restore drill into a temporary instance; S3 versioning + lifecycle rules for files.
Targets: RPO ≤ 5 min (PITR), RTO ≤ 1 h.

## Data retention

Daily worker task `maintenance.cleanup` (`app/services/retention.py`):
expired tokens (+7 days), read notifications (90 d), email records (30 d), audit log (365 d),
AI usage counters (13 months), webhook ids (90 d), soft-deleted organizations erased
for good with their files after 30 days. Durations are settings (`RETENTION_*`).

## Rate limits

Counted in Redis (`app/core/rate_limit.py`), shared by all API processes. If Redis is down,
requests are allowed and a warning is logged. Behind a proxy, run uvicorn with
`--proxy-headers --forwarded-allow-ips=<proxy IPs>` so limits see the real client IP.
`RATE_LIMIT_ENABLED=false` switches them off (e.g. a dedicated load-test environment).

## Load test

`python -m scripts.load_test --users N --seconds S` (local only; refuses other hosts).
Results on the development PC (Windows, single uvicorn process with `--reload`, database in Docker):

| Concurrent users | Requests / s | p50 | p95 | p99 | Errors |
|---|---|---|---|---|---|
| 25 | 114 | 205 ms | 371 ms | 551 ms | 0 |
| 50 | 138 | 351 ms | 665 ms | 905 ms | 0 |

Before the fix described in `security-review.md` (first-access race on billing) the same
test showed 3 errors / 2,000 requests. Throughput is CPU-bound on one process: production
runs several uvicorn workers per container on Linux (no `--reload`, compiled SQLAlchemy
extensions), scaled horizontally behind the load balancer. AI questions are limited by the
GPU / LLM provider, not by the API — measured separately in `ai-poc-results.md`.
