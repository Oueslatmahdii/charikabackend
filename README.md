# CharikaIA — Backend

**Your company, understood.** CharikaIA is a multi-tenant SaaS that lets a company upload its
documents (contracts, policies, procedures) and ask questions in English, French or Arabic.
Every answer comes **with the exact document and page it was taken from**.

This repository is the **API and AI engine**. The web app that uses it lives in
[**charikafront**](https://github.com/Oueslatmahdii/charikafront) (Next.js).

> **Two repositories, one product:**
> [charikabackend](https://github.com/Oueslatmahdii/charikabackend) (this repo) and
> [charikafront](https://github.com/Oueslatmahdii/charikafront).

## The product

| Ask your documents | Team and roles |
| --- | --- |
| ![AI assistant answering with sources](screenshot/chat.png) | ![Team members, invitations and roles](screenshot/team.png) |

| Overview | Sign in |
| --- | --- |
| ![Overview dashboard](screenshot/dashboard.png) | ![Sign-in page](screenshot/loginpage.png) |

*Screenshots of the web app, which runs on this API. They use demo data only.*

## What the backend does

- **Accounts and security:** Argon2id password hashing, rotating refresh tokens with theft
  detection, account lockout, rate limiting, security headers, audit log.
- **Organizations (multi-tenant):** one private workspace per company, roles (owner, admin,
  employee), invitations by email. Every query is scoped to the organization, and
  non-members cannot even discover that one exists.
- **Documents:** upload, OCR for scans, background processing, text extraction and chunking.
- **AI assistant (RAG):** multilingual embeddings stored in PostgreSQL (pgvector), answers
  streamed word by word with validated citations, and a clear "not found" when the documents
  don't contain the answer. Runs on local models (Ollama), behind an interface so a cloud
  model is a one-class change.
- **Plans and billing:** usage limits, plans, signed and idempotent webhooks.
- **Operations:** email outbox and notifications, data-retention jobs, backups, Docker images,
  production stack, and CI with a manual deploy workflow for AWS.

## Architecture

```
Browser ──► Next.js (backend-for-frontend) ──► FastAPI ──► PostgreSQL + pgvector
                                                 │  └──► Redis ◄── Celery workers (OCR, embeddings, email, billing)
                                                 └──► Ollama / LLM provider       └──► S3 / local storage
```

**Stack:** Python 3.14 · FastAPI · PostgreSQL 18 + pgvector · SQLAlchemy 2 (async) · Alembic · Celery + Redis · Ollama (bge-m3, Qwen 2.5) · Tesseract OCR · Pytest · Docker · AWS-ready (S3, ECS)

**Quality:** 600+ automated tests running against a real PostgreSQL database, plus end-to-end
browser tests in the frontend repository.

More detail is in the [`docs/`](docs) folder (architecture, security review, deployment, operations, user guide).

---

# Running it locally

## Prerequisites

- Python 3.14
- Docker Desktop (running)

## First-time setup (Windows / PowerShell)

```powershell
# 1. Allow the venv activation script (once per Windows user)
Set-ExecutionPolicy -Scope CurrentUser -ExecutionPolicy RemoteSigned

# 2. Create and activate the virtual environment
python -m venv .venv
.venv\Scripts\Activate.ps1

# 3. Install dependencies
#    DISABLE_SQLALCHEMY_CEXT: Windows Smart App Control blocks SQLAlchemy's
#    unsigned compiled extensions, so it is installed as pure Python.
$env:DISABLE_SQLALCHEMY_CEXT = "1"
pip install -r requirements.txt

# 4. Create your local settings file, then edit it:
#    set a real POSTGRES_PASSWORD and JWT_SECRET_KEY
#    (python -c "import secrets; print(secrets.token_urlsafe(48))")
Copy-Item .env.example .env

# 5. Start PostgreSQL
docker compose up -d

# 6. Apply database migrations
alembic upgrade head
```

## Daily use

```powershell
.venv\Scripts\Activate.ps1        # activate the venv (prompt shows "(.venv)")
docker compose up -d              # start PostgreSQL
uvicorn app.main:app --reload     # start the API (auto-reload on save)
```

| URL | What |
|---|---|
| http://127.0.0.1:8000/docs | Interactive API documentation (disabled in production) |
| http://127.0.0.1:8000/api/v1/health | Liveness — app process is up |
| http://127.0.0.1:8000/api/v1/health/ready | Readiness — app can reach PostgreSQL (503 if not) |

## Tests

```powershell
docker compose up -d     # tests need PostgreSQL
pytest                   # all tests
pytest -v                # verbose
pytest tests/test_health.py -k readiness   # one file / matching tests
```

Tests use a **separate database** (`charika_test`) that is dropped, re-created
and migrated automatically on every run — your development data is never touched.

## Database migrations (Alembic)

```powershell
# After changing/adding a model (and importing it in app/models/__init__.py):
alembic revision --autogenerate -m "add users table"
# ALWAYS review the generated file in alembic/versions/ before applying it.
alembic upgrade head        # apply all pending migrations
alembic downgrade -1        # undo the last migration
alembic current             # show the current version of the database
alembic check               # fail if models and migrations are out of sync
```

## PostgreSQL (Docker)

```powershell
docker compose ps                                  # status (should be "healthy")
docker compose logs db                             # database logs
docker compose exec db psql -U charika -d charika  # SQL shell
docker compose down                                # stop (data is kept)
docker compose down -v                             # stop AND delete all data
```

## Configuration

All settings come from environment variables / `.env` (see [.env.example](.env.example)),
validated at startup by [app/core/config.py](app/core/config.py). The app refuses to
start if a required value is missing or invalid.

| Variable | Default | Notes |
|---|---|---|
| `APP_NAME` | CharikaIA API | |
| `ENVIRONMENT` | local | `local`, `test` or `production` (production disables `/docs`) |
| `LOG_LEVEL` | INFO | `DEBUG` … `CRITICAL` |
| `LOG_FORMAT` | text | `text` (readable) or `json` (production log collectors) |
| `POSTGRES_USER` / `POSTGRES_PASSWORD` / `POSTGRES_DB` | — | required; shared with Docker Compose |
| `POSTGRES_HOST` | 127.0.0.1 | use `127.0.0.1`, not `localhost` (slow IPv6 fallback on Windows) |
| `POSTGRES_PORT` | 5432 | |
| `JWT_SECRET_KEY` | — | required, ≥ 32 chars; signs access tokens — keep secret, different per environment |
| `ACCESS_TOKEN_EXPIRE_MINUTES` | 15 | |
| `REFRESH_TOKEN_EXPIRE_DAYS` | 30 | |
| `PASSWORD_RESET_TOKEN_EXPIRE_MINUTES` | 30 | |
| `LOGIN_MAX_FAILED_ATTEMPTS` / `LOGIN_LOCKOUT_MINUTES` | 5 / 15 | brute-force protection |
| `FRONTEND_URL` | http://localhost:3000 | used to build links in emails |

## Project structure

```
app/
├── main.py            # app factory: middleware, error handlers, routers, lifespan
├── api/
│   ├── router.py      # /api/v1 router — every feature router is registered here
│   └── routes/        # endpoints (HTTP only: parse request → call service → return)
├── core/
│   ├── config.py      # settings from environment
│   ├── errors.py      # AppError classes + standard error handlers
│   ├── logging.py     # text/JSON logging with request IDs
│   └── middleware.py  # request ID + one log line per request
├── db/
│   ├── base.py        # SQLAlchemy Base + constraint naming convention
│   └── session.py     # async engine + get_db() per-request session
├── models/            # database tables (import each one in models/__init__.py)
├── schemas/           # Pydantic request/response models (errors, pagination, ...)
└── services/          # business logic
alembic/               # migrations
tests/                 # pytest (conftest.py = shared fixtures, test DB setup)
```

## API conventions

- **Versioning:** every endpoint lives under `/api/v1`.
- **Success responses:** the resource itself (no wrapper).
- **Errors:** always the same shape —
  ```json
  {"error": {"code": "not_found", "message": "Organization not found.", "details": null, "request_id": "3f2a…"}}
  ```
  `code` is stable (clients branch on it); `message` is for humans.
  Services raise `NotFoundError`, `ConflictError`, … from `app/core/errors.py`;
  unexpected errors return a generic 500 and are logged in full server-side.
- **Lists:** `?limit=20&offset=0` (limit 1–100) →
  `{"items": [...], "total": 135, "limit": 20, "offset": 0}` — see `app/schemas/pagination.py`.
- **Request ID:** every response has an `X-Request-ID` header; the same ID appears
  in every log line for that request and in error bodies.

## Authentication

| Endpoint | Auth | Purpose |
|---|---|---|
| `POST /api/v1/auth/register` | — | Create an account → 201 user |
| `POST /api/v1/auth/login` | — | Email + password → `access_token` + `refresh_token` |
| `POST /api/v1/auth/refresh` | — | Refresh token → new token pair (old refresh token stops working) |
| `POST /api/v1/auth/logout` | — | Revoke a refresh token (this device) |
| `POST /api/v1/auth/forgot-password` | — | Send a reset link (always the same answer) |
| `POST /api/v1/auth/reset-password` | — | Reset token + new password |
| `GET /api/v1/users/me` | Bearer | Current user's profile |
| `PATCH /api/v1/users/me` | Bearer | Update `full_name` |
| `POST /api/v1/users/me/password` | Bearer | Change password → new tokens, other sessions logged out |

**Flow:** log in → send `Authorization: Bearer <access_token>` with every request →
when it expires (15 min, response 401 `invalid_token`) call `/auth/refresh` with the
refresh token → store the NEW refresh token (each one works only once).

**Try it in `/docs`:** register → login → copy `access_token` → click **Authorize** →
paste it → call `GET /users/me`.

**Password-reset emails** are printed in the server log during development
(`app.services.email: EMAIL (console backend) ...`) — copy the link's `token` from there.

**Protecting a new endpoint:** add a `CurrentUser` parameter —
```python
from app.api.deps import CurrentUser, DbSession

@router.get("/something")
async def something(user: CurrentUser, db: DbSession): ...
```

## Organizations and multi-tenancy

| Endpoint | Who | Purpose |
|---|---|---|
| `POST /api/v1/organizations` | any user | Create → the creator becomes `owner` |
| `GET /api/v1/organizations` | any user | Organizations I'm an active member of (paginated, by name, with my `role`) |
| `GET /api/v1/organizations/{id}` | members | Read |
| `PATCH /api/v1/organizations/{id}` | owner, admin | Rename |
| `DELETE /api/v1/organizations/{id}` | owner | Soft delete → 204; hidden from everyone at once |

**Data model:** `users ──< memberships >── organizations`. The membership holds the
`role` (`owner` / `admin` / `employee`) and `status` (`active` / `suspended`). There is
no owner column on the organization: ownership is just a role.

**Tenant model:** one shared database; every tenant-owned table has an
`organization_id` column (`TenantMixin` in `app/db/tenancy.py`).

**Tenant-isolation rules (every future feature must follow them):**

1. Organization routes put the organization in the path: `/organizations/{organization_id}/...`.
2. The route takes `OrgMember` or `OrgPermission(Permission.X)` (`app/api/deps.py`). It loads
   the organization *through the current user's active membership* and checks the permission.
3. Not a member / suspended / deleted / doesn't exist → **404** (same answer for all: an
   outsider can't even learn the organization exists). Member with the wrong role → **403**.
4. Services receive the `OrgContext` and filter **every** query on a tenant table by
   `ctx.organization.id` — start from `tenant_select(Model, ctx.organization.id)`.
5. Never trust an `organization_id` sent in a request body, and never load a tenant row by
   its id alone (`db.get(Document, id)`): a guessed id from another organization would work.
6. Every new tenant feature gets a cross-organization test ("a member of A gets 404 on B's data").

```python
from app.api.deps import DbSession, OrgPermission
from app.core.permissions import Permission
from app.db.tenancy import tenant_select

CanReadDocuments = OrgPermission(Permission.DOCUMENTS_READ)   # new permission → add it to the table

@router.get("/organizations/{organization_id}/documents")
async def list_documents(ctx: CanReadDocuments, db: DbSession):
    stmt = tenant_select(Document, ctx.organization.id).order_by(Document.created_at)
    ...
```

## Roles and permissions

Routes ask for a **permission**; the role → permission table lives in one file,
`app/core/permissions.py`. Organization responses include the caller's `permissions`
so the frontend can hide actions that would fail.

| Permission | owner | admin | employee |
|---|:-:|:-:|:-:|
| `org:read` | ✓ | ✓ | ✓ |
| `org:update` | ✓ | ✓ | |
| `org:delete` | ✓ | | |
| `members:read` | ✓ | ✓ | ✓ |
| `members:manage` (remove, suspend) | ✓ | ✓ | |
| `members:change_role` | ✓ | | |
| `invitations:manage` | ✓ | ✓ | |
| `documents:read` / `documents:upload` | ✓ | ✓ | ✓ |
| `documents:manage` (any document) | ✓ | ✓ | |
| `billing:read` | ✓ | ✓ | |
| `billing:manage` | ✓ | | |
| `audit:read` | ✓ | | |

Two more rules on top of the table:

- **Hierarchy:** owners act on everyone (owners are peers); admins act on employees only.
  Nobody changes or removes *themselves* (`cannot_modify_self`; use "leave").
- **Assignable roles:** owners invite any role; admins invite employees only.
- **Last owner:** every organization keeps ≥ 1 active owner (409 `last_owner`). Membership
  changes lock the organization row, so two simultaneous changes can't break this.

## Members

| Endpoint | Permission | Purpose |
|---|---|---|
| `GET /organizations/{id}/members` | `members:read` | Team list, owners first (includes suspended) |
| `DELETE /organizations/{id}/members/me` | member | Leave |
| `PATCH /organizations/{id}/members/{membership_id}` | `members:manage` / `members:change_role` | `{"status": "suspended"/"active"}`, `{"role": ...}` |
| `DELETE /organizations/{id}/members/{membership_id}` | `members:manage` | Remove |

## Invitations

| Endpoint | Auth | Purpose |
|---|---|---|
| `POST /organizations/{id}/invitations` | `invitations:manage` | `{"email", "role"}` → 201, email sent |
| `GET /organizations/{id}/invitations?status=pending` | `invitations:manage` | List (newest first) |
| `POST /organizations/{id}/invitations/{inv_id}/resend` | `invitations:manage` | New link + new expiry |
| `DELETE /organizations/{id}/invitations/{inv_id}` | `invitations:manage` | Revoke |
| `POST /invitations/preview` | — | `{"token"}` → organization, role, inviter, status |
| `POST /invitations/accept` | Bearer (invited email) | `{"token"}` → joined organization |
| `POST /invitations/decline` | Bearer (invited email) | `{"token"}` → 204 |
| `GET /users/me/invitations` | Bearer | My inbox: pending invitations for my email (no link needed) |
| `POST /users/me/invitations/{inv_id}/accept` | Bearer | Join → the organization |
| `POST /users/me/invitations/{inv_id}/decline` | Bearer | → 204 |

Statuses: `pending`, `accepted`, `declined`, `revoked`, `expired` (valid
`INVITATION_EXPIRE_DAYS`, default 7). The link (`{FRONTEND_URL}/invitations/accept?token=...`)
is printed in the server log during development, like password-reset emails.
Tokens are sent in request bodies, never in URLs, so they never appear in logs.

**Try it in `/docs`:** as owner, invite `someone@example.com` → copy the token from the
server log → register/login as `someone@example.com` → **Authorize** → `POST /invitations/accept`.

## Documents

| Endpoint (under `/organizations/{id}`) | Who | Purpose |
|---|---|---|
| `POST /documents` (multipart) | every member | Upload `file` (+ optional `title`, `category`, `description`) |
| `GET /documents?q=&category=&type=&status=&sort=` | every member | List / search / filter (paginated) |
| `GET /documents/categories` | every member | Categories with counts |
| `GET /documents/{doc_id}` | every member | Metadata |
| `GET /documents/{doc_id}/download` | every member | The file (attachment) |
| `PATCH /documents/{doc_id}` | uploader, owner, admin | Title, category, description |
| `DELETE /documents/{doc_id}` | uploader, owner, admin | Delete (row, then file) |

- **Allowed:** PDF, DOCX, TXT, MD — max `MAX_UPLOAD_SIZE_MB` (25). The content is checked:
  a program renamed to `.pdf` is refused (`invalid_file`).
- **Storage:** files go to `STORAGE_DIR` (default `storage/`, git-ignored) as
  `<organization_id>/<document_id>`. The code only uses the `FileStorage` interface
  (`app/services/storage.py`); production will add an S3 implementation.
- **Size limits:** request bodies above 1 MB (JSON) / 26 MB (uploads) are refused before
  they are read (`BodySizeLimitMiddleware`).
- **Try it in `/docs`:** `POST /organizations/{id}/documents` → **Try it out** → choose a file.

## Background processing (Phase 7)

After an upload, a background **worker** extracts the text of the document, page by page
(PDF) or section by section (Word/TXT/Markdown), with **OCR** for scanned pages.

```
API (upload) ──► Redis (queue) ──► worker (Docker) ──► document_pages (PostgreSQL)
                                     uploaded → processing → ready / failed
```

**Run it** (Docker Desktop must be running):

```powershell
docker compose up -d                 # db + redis + worker + flower
docker compose up -d --build worker  # after changing Python code (the worker runs from an image)
docker compose logs -f worker        # watch documents being processed
```

- **Flower dashboard:** http://127.0.0.1:5555 (login: `FLOWER_USER` / `FLOWER_PASSWORD` in `.env`).
- **Failures** have a reason code: `encrypted_pdf`, `damaged_file`, `needs_ocr`, `no_text`,
  `too_many_pages`, `file_missing`, `processing_failed` (after automatic retries).
- **Retry:** `POST /organizations/{id}/documents/{doc_id}/process` (uploader, owner, admin).
- **Extracted text:** `GET /organizations/{id}/documents/{doc_id}/pages`.
- **Stuck documents** (worker or Redis was down) are re-queued automatically every 5 minutes.
- The API keeps working without Redis/worker: uploads stay `uploaded` until the worker runs.

## AI (Phase 8: local models)

Decision and measurements: [docs/ai-architecture.md](docs/ai-architecture.md),
[docs/ai-poc-results.md](docs/ai-poc-results.md).

- **Ollama** (https://ollama.com) runs the models locally, on the GPU when possible.
  Models: `ollama pull bge-m3` (embeddings), `ollama pull qwen2.5:3b` (default LLM),
  optionally `ollama pull qwen2.5:7b`. Settings: `OLLAMA_URL`, `EMBEDDING_MODEL`, `LLM_MODEL` in `.env`.
- **pgvector:** the database image is `pgvector/pgvector:pg18`; the `vector` extension is
  enabled by a migration.
- **Code:** `app/ai/` — provider interfaces (`EmbeddingProvider`, `LLMProvider`), chunking,
  RAG prompt. Switching to a cloud provider = one new class + a setting.
- **Proof of concept:** `python -m scripts.rag_poc` re-runs the measurements and rewrites
  `docs/ai-poc-results.md` (nothing is stored: temporary table).

## Assistant and conversations (Phases 9–10)

- `POST /organizations/{id}/assistant/ask` — one question → answer with `[n]` citations (page numbers).
- `GET /organizations/{id}/search?q=` — semantic search (works across languages).
- Conversations: `/organizations/{id}/conversations` (private per user); `POST …/{cid}/messages`
  streams Server-Sent Events (`user_message`, `sources`, `token`, `done`, `error`), or JSON with `?stream=false`.

## Email and notifications (Phase 12)

Outbox table + worker delivery over SMTP (Mailpit locally: http://127.0.0.1:8025). Email
verification, password reset, invitations, failure notices; in-app notifications at
`/users/me/notifications`.

## Billing (Phase 13)

Plans, limits (402 `plan_limit_reached`), checkout, signed webhooks, renewals:
[docs/billing.md](docs/billing.md). The "dev" provider simulates a payment provider locally.

## Security and operations (Phase 14)

- Rate limits (Redis), security headers, no CORS (BFF), audit log (`/organizations/{id}/audit-logs`,
  owners), daily data-retention cleanup: [docs/security-review.md](docs/security-review.md).
- Backups with a restore drill: `python -m scripts.backup` · load test: `python -m scripts.load_test`
  · monitoring and recovery: [docs/operations.md](docs/operations.md).

## Deployment (Phase 15)

- Production stack in containers (API, worker, migrations, frontend):
  `docker compose -f docker-compose.prod.yml --env-file .env.prod up -d --build` (see `.env.prod.example`).
- AWS target architecture and costs: [docs/aws-architecture.md](docs/aws-architecture.md);
  deployment, migrations and rollback: [docs/deployment.md](docs/deployment.md).
- CI: `.github/workflows/ci.yml`; manual deployment: `.github/workflows/deploy.yml`.

## Demo data (Phase 16)

`python -m scripts.seed_demo --reset` creates "Atlas Logistics (demo)" with 3 accounts and
4 sample documents (English, French, a PDF contract) through the real API — see the script
header for the logins and questions to try.

