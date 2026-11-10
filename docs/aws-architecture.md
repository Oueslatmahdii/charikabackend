# AWS architecture (Phase 15)

## Requirements that drive the design

| Need | Consequence |
|---|---|
| Next.js server + FastAPI API + Celery worker, all stateless | containers, scaled independently |
| PostgreSQL **with pgvector** (RAG search) | Amazon RDS for PostgreSQL (pgvector is a supported extension) |
| Uploaded documents, private, up to 25 MB | S3, private bucket, accessed only by the API/worker role |
| Redis for the job queue + rate-limit counters | ElastiCache (Valkey/Redis) |
| Transactional email | Amazon SES (SMTP interface — no code change) |
| OCR (Tesseract) in the worker | already inside the backend image |
| An LLM + an embedding model | no GPU on Fargate → see "AI hosting" below |
| Small team, no AWS credits yet | managed services, minimum always-on cost, one region |

## Target architecture (region: eu-west-3 Paris — close to Tunisia/Europe)

```
                    Route 53 (app.example.com)
                              │
                     ACM certificate (HTTPS)
                              │
        ┌──────────── Application Load Balancer (public subnets) ───────────┐
        │                     WAF (managed rules + rate rule)               │
        └───────────────────────────────┬───────────────────────────────────┘
                                        │ :3000
  private subnets ──────────────────────┼──────────────────────────────────────────
                     ┌──────────────────▼─────────────┐
                     │ ECS Fargate: frontend (Next.js) │  2 tasks (2 AZs)
                     └──────────────────┬─────────────┘
                                        │ http://api.charika.internal:8000 (Service Connect)
                     ┌──────────────────▼─────────────┐      ┌───────────────────────┐
                     │ ECS Fargate: api (uvicorn)      │─────►│ S3: documents (private,│
                     └───────┬───────────────┬────────┘      │ SSE, versioning)       │
                             │               │                └───────────▲───────────┘
                ┌────────────▼───┐   ┌───────▼────────┐                   │
                │ RDS PostgreSQL │   │ ElastiCache    │◄──┐  ┌────────────┴───────────┐
                │ + pgvector     │   │ (queue, limits)│   └──│ ECS Fargate: worker     │
                │ Multi-AZ later │   └────────────────┘      │ (Celery + OCR + beat)   │
                └────────────────┘                           └────────────┬───────────┘
                                                                          │
                                        AI: Ollama on a GPU EC2 (or a managed LLM API)
  Secrets Manager (DB password, JWT, webhook secret, SMTP) · CloudWatch Logs/Alarms · ECR
```

* Only the load balancer is public. API, worker, database and Redis live in private subnets;
  security groups allow: ALB → frontend:3000, frontend → api:8000, api/worker → RDS:5432,
  Redis:6379, AI host:11434. Outbound internet (SES, payment provider, ECR) via a NAT gateway
  (or VPC endpoints for S3/ECR/Secrets Manager/CloudWatch to save NAT traffic).
* The API is **not** exposed to the internet at all (BFF): smaller attack surface, no CORS.
  The payment provider's webhook reaches it through one ALB rule `/api/v1/billing/webhook`
  → api target group (HMAC-verified).
* Celery beat runs inside ONE worker task (`-B`); scaling the worker means a separate beat service.

## Service choices

| Component | Choice | Why / alternatives |
|---|---|---|
| Containers | **ECS on Fargate** | no servers to patch, per-second billing; EKS is overkill for 3 services; App Runner has no private worker/VPC flexibility we need |
| Database | **RDS PostgreSQL**, `db.t4g.small`, 20 GB gp3, automated backups 7 days + PITR | Aurora Serverless v2 later if load is spiky |
| Cache/queue | **ElastiCache Serverless (Valkey)** or `cache.t4g.micro` | Redis protocol, no code change |
| Files | **S3** (`STORAGE_BACKEND=s3`), Block Public Access, SSE-S3, versioning + lifecycle (noncurrent → Glacier 30 d, delete 365 d) | already implemented (`S3FileStorage`) and tested |
| Email | **SES** via SMTP (`EMAIL_BACKEND=smtp`) | needs domain verification (DKIM/SPF/DMARC) + production access request |
| Secrets | **Secrets Manager** → injected as env vars by ECS | rotation for the DB password |
| TLS / DNS | **ACM** + **Route 53** | free certificates, auto-renewed |
| Logs / alarms | **CloudWatch** (JSON logs already), alarms in `docs/operations.md` | Sentry optional |
| CI/CD | GitHub Actions (`ci.yml`, manual `deploy.yml`) + **ECR**, OIDC role | no stored AWS keys |

## AI hosting (decide with the budget)

| Option | Monthly (approx.) | Notes |
|---|---|---|
| A. GPU EC2 `g4dn.xlarge` running Ollama (same models as today) | ~$380 on-demand, ~$150 with a 1-yr Savings Plan, or stop it at night | zero code change (`OLLAMA_URL`); data stays in our VPC |
| B. Embeddings on CPU (bge-m3 in the worker) + a managed LLM API (Bedrock or another provider) | pay per token (cents per hundred questions) | needs one new `LLMProvider` class (the interface exists); keep bge-m3 so stored vectors stay valid |
| C. Everything through a managed API | lowest fixed cost | changing the embedding model means re-embedding all documents (one worker job) |

Recommendation for launch: **B** — the GPU is the most expensive line, and per-token pricing
matches a small customer base; move to A when usage is steady.

## Cost estimate (eu-west-3, small production, before AI)

| Item | ≈ USD / month |
|---|---|
| ALB | 20 |
| Fargate: frontend 2×(0.25 vCPU, 0.5 GB), api 2×(0.5, 1 GB), worker 1×(1, 2 GB) | 75 |
| RDS t4g.small single-AZ + 20 GB + backups | 35 |
| ElastiCache t4g.micro | 15 |
| NAT gateway (1 AZ) | 35 |
| S3, SES, CloudWatch, Secrets Manager, Route 53, ECR | 15 |
| **Total** | **~195** (+ AI) |

Cheaper start (demo / first customers): one EC2 `t4g.large` (or Lightsail) running
`docker-compose.prod.yml` + Caddy for HTTPS, nightly `scripts/backup.py` to S3 — **~$40/month**.
The images are the same, so moving to ECS later is a deployment change, not a code change.

## What needs the owner's accounts (cannot be done from this repository)

AWS account (+ budget alarm) · domain name · SES production access · GitHub repositories
(for CI and the OIDC role) · payment provider merchant account (Konnect/Flouci/Stripe…).
