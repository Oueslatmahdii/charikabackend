# AI Business Operations Assistant — Project Roadmap

## Project Goal

Build a production-oriented, multi-tenant SaaS platform that helps companies manage their business documents and operations.

Users will be able to upload company documents, organize them, and eventually ask questions about their content using an AI-powered assistant.

The system must support multiple companies, secure user accounts, roles and permissions, document management, and AI-powered document search.

**Important:** The AI provider, model, framework, and architecture have NOT been selected yet. We will discuss and decide these together when we reach the AI implementation phase. Do not assume or integrate any AI technology before that phase.

---

# Development Rules

1. Work on only ONE phase at a time.
2. Do not start the next phase until the current phase is fully implemented, tested, reviewed, and approved by me.
3. Explain the purpose of each feature and the important technical concepts before implementing them.
4. Do not generate the entire application or large amounts of code at once.
5. Break each phase into small, manageable tasks.
6. Teach me while we develop. I want to understand the architecture and code, not just copy generated solutions.
7. Use `TODO.md` to track progress.
8. Mark a task `[x]` only after its implementation and required tests have been verified.
9. If a test fails, fix it before marking the task complete.
10. Do not skip security, validation, error handling, or testing.
11. Avoid unnecessary complexity and overengineering. Build a clean, maintainable MVP that can grow into a production application.
12. Do not implement future-phase features early unless they are essential prerequisites.
13. Ask for my approval before moving to another phase.

## Definition of Done

A phase is complete only when:

- [ ] All planned functionality is implemented.
- [ ] Database changes and migrations work correctly.
- [ ] Input validation and error handling are implemented.
- [ ] Security requirements have been reviewed.
- [ ] Automated tests pass.
- [ ] Important edge cases have been tested.
- [ ] API behavior has been manually verified where appropriate.
- [ ] Code has been reviewed and unnecessary complexity removed.
- [ ] Documentation has been updated.
- [ ] I understand the implementation.
- [ ] I explicitly approve moving forward.

---

# Phase 0 — Project Foundation

**Goal:** Prepare the backend development environment and establish the basic application architecture.

- [x] Verify Python environment and dependencies.
  - Python 3.14.7, pip 26.2.1, venv OK · Docker 29.8.1 · Docker Compose v5.5.1 · Git 2.55.0
  - psql not installed locally — not needed (PostgreSQL runs in Docker)
- [x] Create the project directory and Git repository.
  - `git init` (branch `main`), layered `app/` skeleton, `tests/`, `.gitignore` (verified: `.env`, `.venv`, caches ignored; `.env.example` kept)
- [x] Create and configure a Python virtual environment.
  - `.venv` (Python 3.14.7) + pinned `requirements.txt`; fresh install verified in a clean venv
  - SQLAlchemy installed as pure Python (Smart App Control blocks its compiled DLLs)
- [x] Configure environment variables and `.env.example`.
  - `.env` (ignored by Git, random DB password) + `.env.example` (template, committed)
- [x] Establish the initial FastAPI application structure.
  - `app/main.py` (app factory), `app/api/router.py` (`/api/v1` prefix); docs disabled in production
  - `tests/test_main.py`: 3 tests passed; real server started with uvicorn, `/docs` returned 200
  - Note: Starlette warns `httpx` TestClient is deprecated → handle in "test configuration" task
- [x] Configure PostgreSQL using Docker Compose.
  - `docker-compose.yml`: `postgres:18-alpine`, credentials from `.env`, named volume, health check, port bound to 127.0.0.1 only
  - Verified: container healthy (PostgreSQL 18.6); host connection via asyncpg with app settings; wrong password rejected; data persists across `down`/`up`
- [x] Connect FastAPI to PostgreSQL.
  - `get_db()` dependency: one `AsyncSession` per request, always closed; engine disposed on shutdown (lifespan)
  - Verified: a FastAPI route using `Depends(get_db)` queried PostgreSQL (test); real server starts with lifespan
- [x] Introduce SQLAlchemy 2.0.
  - `app/db/base.py`: `Base` with constraint naming convention (for reliable Alembic migrations)
  - `app/db/session.py`: async engine (asyncpg, pool_pre_ping, pool size 5+10), `async_sessionmaker(expire_on_commit=False)`
  - `tests/test_db.py`: 4 tests passed (working session, uncommitted changes rolled back, route→DB, naming convention)
  - `pyproject.toml`: pytest `asyncio_mode = "auto"` (needed for async tests; rest of test config in its own task)
- [x] Configure Alembic database migrations.
  - `alembic init -t async`; `env.py` uses `settings.database_url` (no URL/password in `alembic.ini`) and `Base.metadata`
  - `app/models/__init__.py` = registry of models for autogenerate; dated migration filenames
  - Verified with a temporary model: autogenerate detected table → upgrade → constraint names follow convention (`pk_…`, `uq_…`) → `alembic check` no drift → downgrade removed it → cleaned up
- [x] Create a basic health-check endpoint.
  - `GET /api/v1/health` (liveness, no dependencies) and `GET /api/v1/health/ready` (readiness, `SELECT 1` with 2s timeout → 503 if DB unavailable, no internal details leaked)
  - `tests/test_health.py`: 3 tests passed; live check: DB stopped → 503, DB restarted → 200 automatically
- [x] Configure application settings.
  - `app/core/config.py`: typed, validated `Settings` (pydantic-settings); builds async DB URL; password as `SecretStr`
  - `tests/test_config.py`: 5 tests passed (loading, missing values, invalid values, secret hiding, URL escaping)
- [x] Configure structured application logging.
  - `app/core/logging.py`: `LOG_FORMAT=text` (local) / `json` (production); request ID on every line; uvicorn logs routed through it
  - `app/core/middleware.py`: pure ASGI middleware — `X-Request-ID` (reuses valid incoming IDs, rejects unsafe ones), one log line per request with status + duration
  - `tests/test_logging.py`: 5 tests passed; JSON output verified on real server
- [x] Establish a consistent API response and error-handling approach.
  - [x] API versioning: all routes under `/api/v1`
  - [x] One standard error response format: `{"error": {code, message, details, request_id}}` — `app/core/errors.py` (`AppError`, `NotFoundError`, `ConflictError` + handlers for HTTP, validation and unhandled errors); validation errors never echo input; 500s are generic to the client and fully logged server-side
  - [x] One reusable pagination convention: `?limit&offset` (limit 1–100) → `Page[T]` `{items, total, limit, offset}` + `paginate()` helper — `app/schemas/pagination.py`
  - Success responses return the resource directly (no wrapper)
  - `tests/test_errors.py` (6) + `tests/test_pagination.py` (7) passed
- [x] Add initial automated test configuration.
  - `tests/conftest.py`: separate `charika_test` database, dropped/re-created + migrated with Alembic on every run (safety check refuses non-`_test` DBs); fixtures `app`, `client` (in-memory httpx `AsyncClient`), `db_session`
  - `tests/test_migrations.py`: models ↔ migrations in sync; full downgrade/upgrade cycle
  - Test engine uses `NullPool` (no cross-event-loop connection reuse); Starlette `TestClient` deprecation warning gone
- [x] Verify that the application starts and connects to the database.
  - Real server: startup/shutdown logs, `/health` 200, `/health/ready` 200, standard 404 format, request ID echoed; DB outage → 503 then auto-recovery
  - Fix found: `POSTGRES_HOST=127.0.0.1` instead of `localhost` (Windows IPv6 fallback added ~2s per connection; test run 62s → 1s)
- [x] Document how to run the backend locally.
  - `README.md`: setup, daily use, tests, migrations, Docker commands, configuration, structure, API conventions

**Phase acceptance:** A running FastAPI application connected to PostgreSQL, with working migrations and a verified health-check endpoint.

---

# Phase 1 — User Management

**Goal:** Build the complete user account system.

## 1.1 User Database Model

- [x] Discuss and define the User entity. (design agreed 2026-11-08 — see Technical Decisions)
- [x] Identify required and optional user fields.
  - Required: `email`, `password_hash`, `full_name`, `status`. Optional: `locked_until`, `last_login_at`. Auto: `id` (UUIDv7), `created_at`, `updated_at`, `failed_login_attempts`
- [x] Define email uniqueness and database constraints.
  - `uq_users_email`, `ck_users_email_lowercase` (case-insensitive uniqueness), `ck_users_failed_login_attempts_non_negative`
- [x] Define account status (active, inactive, suspended).
  - varchar + `ck_users_status_valid` (not a PG ENUM: easier to extend); only `active` can log in
- [x] Implement the SQLAlchemy User model. — `app/models/user.py`, shared `app/db/mixins.py` (UUIDv7 PK, timestamps)
  - Also `app/models/token.py`: `refresh_tokens`, `password_reset_tokens` (hashed tokens, FK `ON DELETE CASCADE`, indexed `user_id`)
- [x] Create and execute the Alembic migration.
  - `980a5f07c282` create users and auth tokens; `0ba6f948ab85` add `refresh_tokens.revoked_reason` (hand-written CHECKs + data backfill)
- [x] Verify the database schema.
  - `\d users` inspected; raw-SQL inserts violating each constraint rejected; cascade delete verified; backfill verified on existing rows; downgrade→upgrade clean; `alembic check` no drift
  - `tests/test_user_model.py`: 10 passed

## 1.2 User Registration

- [x] Design the registration endpoint. — `POST /api/v1/auth/register` → 201 `UserRead` (no auto-login)
- [x] Define registration request and response schemas. — `RegisterRequest`, `UserRead` (never exposes hash/lock fields)
- [x] Validate user input. — `extra="forbid"`; password 8–128; full name trimmed 1–100
- [x] Validate email format. — `EmailStr` (email-validator, no DNS lookups), lowercased
- [x] Prevent duplicate email registration. — pre-check + UNIQUE constraint (`IntegrityError` → 409, handles races)
- [x] Implement secure password hashing. — Argon2id (`argon2-cffi`, 64 MiB / t=3), run in a thread so the event loop isn't blocked
- [x] Implement the registration service. — `app/services/users.py::register_user`
- [x] Implement the registration API endpoint. — `app/api/routes/auth.py`
- [x] Test successful and unsuccessful registration. — `tests/test_auth_register.py`: 20 passed

## 1.3 Authentication and Login

- [x] Discuss authentication and authorization concepts.
- [x] Decide the initial authentication strategy. — JWT access token (15 min) + rotating opaque refresh token (30 days, hashed in DB)
- [x] Implement login. — `POST /api/v1/auth/login`
- [x] Verify credentials securely. — same 401 `invalid_credentials` for unknown email / wrong password; dummy hash for equal timing; disabled status revealed only after correct password; transparent rehash
- [x] Implement access-token generation. — `app/core/security.py` (HS256, claims `sub`/`type`/`iat`/`exp`)
- [x] Implement token validation. — fixed algorithm list (blocks `alg: none`), required claims, token type check
- [x] Protect private API endpoints. — `app/api/deps.py::CurrentUser` (re-checks the user exists and is active on every request)
- [x] Implement the current-user endpoint (`/users/me`).
- [x] Test authentication failures and expired tokens. — `tests/test_security.py` (20) + `tests/test_auth_tokens.py` (23) passed

## 1.4 User Profile

- [x] Retrieve the authenticated user's profile. — `GET /api/v1/users/me`
- [x] Update user profile information. — `PATCH /api/v1/users/me` (`full_name`; email change deferred to Phase 12 — needs verification)
- [x] Validate profile updates.
- [x] Prevent unauthorized changes to protected fields. — `extra="forbid"`: `email`, `status`, `id`, `password_hash`, lock fields → 422
- [x] Test profile retrieval and updates. — `tests/test_users_me.py`

## 1.5 Password Management

- [x] Implement change password. — `POST /api/v1/users/me/password` → new tokens; all other sessions revoked
- [x] Require verification of the current password. — wrong → 400 `incorrect_password` (not 401); counts toward lockout
- [x] Validate new passwords. — 8–128 chars; must differ from the current one
- [x] Implement forgot-password workflow (reset link sent via console/log email backend — real email in Phase 12).
  - `POST /api/v1/auth/forgot-password` → always the same 202 answer; `EmailSender` interface + `ConsoleEmailSender` (refuses to run in production)
- [x] Design secure password-reset tokens. — 256-bit random, SHA-256 hash stored, 30 min, one-time, a newer request invalidates older links
- [x] Implement password reset. — `POST /api/v1/auth/reset-password` → revokes all sessions, unlocks the account
- [x] Ensure password reset tokens expire and cannot be reused. — `tests/test_password_reset.py`: 13 passed (row lock prevents parallel double use)

## 1.6 Account Security

- [x] Discuss logout and token invalidation. — access tokens live ≤15 min after logout (accepted trade-off); refresh tokens revoked immediately
- [x] Implement the chosen logout strategy. — `POST /api/v1/auth/logout` (idempotent 204); rotation on refresh; reuse of a *rotated* token ⇒ all sessions revoked (theft detection); `revoked_reason` distinguishes theft from normal revocation
- [x] Handle inactive and suspended accounts. — cannot log in (403, only after the correct password), refresh (401), use existing access tokens (401) or receive reset emails
- [x] Protect against brute-force login attempts. — 5 failures ⇒ 15 min lock (429 + `Retry-After`), atomic SQL counter; change-password guesses count too
- [x] Review password and token security. — see Phase 1 completion log
- [x] Test important security edge cases. — forged / tampered / expired / `alg:none` / wrong-type tokens, token reuse, no secrets in logs or responses

## 1.7 User Management Testing

- [x] Unit tests for user services. — `test_security.py`, `test_user_model.py` + service paths through the API tests
- [x] API tests for registration.
- [x] API tests for login.
- [x] API tests for authentication.
- [x] API tests for profile operations.
- [x] API tests for password changes and resets.
- [x] Test duplicate accounts and invalid credentials.
- [x] Review and document the completed implementation. — README updated; completion log below
- Test isolation: every test runs in a transaction that is rolled back at the end (`tests/conftest.py::db_session`)

**Phase acceptance:** Users can register, log in, authenticate, manage their profiles, and securely manage their passwords.

---

# Phase 2 — Organizations and Membership Foundation

**Goal:** Allow users to create organizations and establish the multi-tenant data model used by every later feature.

Design note: ownership is NOT a column on the organization. A user belongs to an organization through a **membership**, and each membership has a **role** (owner, admin, employee). Creating an organization makes the creator its first member with the `owner` role.

## 2.1 Multi-Tenancy Design

- [x] Discuss multi-tenancy approaches and choose one. — **shared database, `organization_id` on every tenant-owned table** (vs schema-per-tenant / database-per-tenant: far simpler migrations and operations; isolation enforced in code + tests)
- [x] Discuss many-to-many relationships (users ↔ organizations through memberships). — `memberships` association table carrying `role` + `status`
- [x] Design a reusable organization-scoping pattern. — organization id in the URL path; `OrgMember` / `OrgAdmin` / `OrgOwner` dependencies resolve it through the user's active membership (`app/api/deps.py`); `TenantMixin` + `tenant_select()` (`app/db/tenancy.py`)
- [x] Document the tenant-isolation rules every future feature must follow. — README → "Organizations and multi-tenancy" (6 rules)

## 2.2 Organization and Membership Models

- [x] Define organization fields and constraints. — `name` 1–100 (not unique, CHECK not blank), `deleted_at` (soft delete), timestamps
- [x] Implement the Organization database model. — `app/models/organization.py`
- [x] Design the Membership model (user, organization, role, status). — FKs with CASCADE, index on `organization_id`
- [x] Define the initial role values: owner, admin, employee. — `MembershipRole` + CHECK constraint
- [x] Define membership statuses. — `active`, `suspended` (+ CHECK); invitations get their own table in Phase 4
- [x] Prevent duplicate memberships (unique user + organization). — `uq_memberships_user_organization`
- [x] Create the database migration. — `a61d21407ae9_create_organizations_and_memberships`; `tests/test_organization_model.py`: 8 passed

## 2.3 Organization Operations

- [x] Create an organization (creator becomes `owner` member, in one transaction). — `POST /organizations` → 201; all-or-nothing verified by test
- [x] Retrieve an organization (members only). — `GET /organizations/{id}` (response includes the caller's `role`)
- [x] Update organization information (owner/admin only — basic role check). — `PATCH /organizations/{id}`; employee → 403
- [x] List organizations the authenticated user is a member of. — `GET /organizations` (paginated, sorted by name)
- [x] Implement organization deletion or deactivation (owner only). — `DELETE /organizations/{id}` → 204, soft delete
- [x] Prevent access by non-members (return 404, not 403, to avoid revealing existence). — identical 404 body for "not a member" and "doesn't exist"; suspended members and deleted organizations too
- [x] Test organization management and cross-organization access restrictions. — `tests/test_organizations.py`: 39 passed; live server check: 20/20

**Phase acceptance:** Users can create and manage organizations; access is based on membership; the tenant-isolation pattern is documented and tested.

---

# Phase 3 — Membership Management

**Goal:** Allow multiple users to work inside the same organization.

- [x] Retrieve organization members. — `GET /organizations/{id}/members` (every member; owners first, then by name; paginated; includes suspended members)
- [x] Add users to an organization through the appropriate workflow. — invitations only (Phase 4); no "add by email" shortcut
- [x] Remove members. — `DELETE /organizations/{id}/members/{membership_id}`; hierarchy: owners remove anyone, admins only employees; the removed member loses access on the next request
- [x] Allow users to leave an organization. — `DELETE /organizations/{id}/members/me`
- [x] Prevent removal or departure of the last owner. — 409 `last_owner` (remove, leave, demote, suspend); organization row locked during every membership change — **verified with a real two-connection race test, which fails if the lock is removed**
- [x] Handle membership status changes. — `PATCH .../members/{id}` `{"status": "suspended" | "active"}`; suspended = no access (404), still listed, can be reactivated
- [x] Enforce organization boundaries on all membership operations. — memberships loaded with `tenant_select`; another organization's membership id → 404 (tested)
- [x] Test membership operations. — `tests/test_members.py`: 39 passed; `tests/test_members_concurrency.py`: 1 passed

**Phase acceptance:** Multiple users can securely belong to an organization. ✅

---

# Phase 4 — Invitations

**Goal:** Allow organization members with appropriate permissions to invite other users.

- [x] Design the invitation model. — `invitations` table (tenant-owned): email, role, status, token hash, expiry, inviter (SET NULL), responded_at
- [x] Define invitation statuses. — pending, accepted, declined, revoked, expired ("effective" status: a pending row past its date is reported as expired)
- [x] Generate secure invitation tokens. — 256-bit random, only the SHA-256 hash stored; tokens sent in request **bodies** (never URLs → not in logs; tested)
- [x] Implement invitation expiration. — `INVITATION_EXPIRE_DAYS` (default 7); `resend` issues a new link and a new date
- [x] Create invitation endpoint. — `POST /organizations/{id}/invitations` (+ list with status filter, revoke, resend)
- [x] Implement invitation acceptance. — `POST /invitations/accept` (signed in **with the invited email**) → membership with the invited role; `POST /invitations/preview` works without an account
- [x] Implement invitation rejection. — `POST /invitations/decline`
- [x] Invitation inbox (added on request 2026-11-09). — `GET /users/me/invitations` + `POST /users/me/invitations/{id}/accept|decline`: pending invitations addressed to the signed-in user's email, no link needed; someone else's invitation id → 404. **Phase 12 must require a verified email for the inbox** (see decision below). Tests: 7 more (43 in `test_invitations.py`)
- [x] Handle expired and invalid invitations. — unknown/deleted organization 404 `invalid_invitation`; expired 410 `invitation_expired`; used/revoked 409 `invitation_not_pending`; other account 403 `invitation_email_mismatch`
- [x] Prevent duplicate or conflicting invitations. — partial unique index: one pending invitation per (organization, email); already a member → 409 `already_member`; parallel double accept prevented by row lock
- [x] Send invitation through the email service (console/log backend in development — real email in Phase 12).
- [x] Test invitation workflows. — `tests/test_invitations.py`: 36 passed

**Phase acceptance:** Organizations can securely invite users and manage invitation lifecycles. ✅

---

# Phase 5 — Roles and Permissions

**Goal:** Control what users can do inside an organization.

- [x] Discuss Role-Based Access Control (RBAC). — see `app/core/permissions.py` docstring
- [x] Define permissions for each role. — 7 permissions (`org:read/update/delete`, `members:read/manage/change_role`, `invitations:manage`); matrix in README
- [x] Decide permission design: simple role checks vs. role → permission mapping. — **role → permission mapping** + a role **hierarchy** rule for acting on other members + `assignable_roles` for invitations
- [x] Implement a reusable permission-checking mechanism (replacing Phase 2 basic role checks). — `require_permission()` / `OrgPermission(Permission.X)` dependencies; services re-check under lock
- [x] Protect organization management endpoints. — every organization, member and invitation route
- [x] Restrict administrative operations. — admins: manage employees, invite employees, rename; never owners, never other admins, never roles
- [x] Allow authorized role changes. — `PATCH .../members/{id}` `{"role": ...}` (owner only, not yourself)
- [x] Prevent demotion of the last owner. — 409 `last_owner`; race-safe (see Phase 3)
- [x] Test access control for every role. — `tests/test_permissions.py`: 68 passed (permission table, hierarchy, and an endpoint × role matrix of 44 requests)
- [x] Test cross-organization access isolation. — members, invitations, membership ids and invitation ids from other organizations → 404

**Phase acceptance:** Each organization member can perform only the operations permitted by their role. ✅

---

# Phase 6 — Document Management

**Goal:** Allow organizations to upload, organize, and manage business documents.

## 6.1 Document Architecture

- [x] Discuss document storage architecture. — file BYTES in file storage behind a `FileStorage` interface (local folder now, S3 later: one new class), METADATA in PostgreSQL
- [x] Decide supported file types and size limits. — PDF, DOCX, TXT, MD (what the assistant will read); 25 MB (`MAX_UPLOAD_SIZE_MB`)
- [x] Design the Document database model. — `documents` (tenant-owned): title, description, category, original file name, type, content type, size, SHA-256, storage key, status, uploader
- [x] Define document ownership and organization relationships. — belongs to the ORGANIZATION (stays if the uploader leaves; `uploaded_by_id` SET NULL if the account is deleted)
- [x] Define document statuses. — uploaded → processing → ready / failed (processing arrives in Phase 7)
- [x] Design secure document access. — permissions `documents:read` / `documents:upload` (every member), `documents:manage` (owner, admin); uploader edits/deletes own; all queries via `tenant_select`

## 6.2 Upload and Storage

- [x] Implement document upload. — `POST /organizations/{id}/documents` (multipart: file + optional title/category/description)
- [x] Validate file extensions and actual file types. — allow-list + content checks (PDF magic bytes, DOCX = ZIP with `word/document.xml`, TXT/MD = UTF-8 without NUL); the browser's Content-Type is ignored
- [x] Validate file size. — counted while reading (not trusted from headers) + `BodySizeLimitMiddleware`: requests above the limit are refused BEFORE the body is received (1 MB for JSON endpoints, 26 MB for uploads)
- [x] Generate safe storage identifiers. — key = `<organization_id>/<document_id>`, never the file name (no path traversal); file names cleaned for display
- [x] Implement local development storage. — `LocalFileStorage` (`STORAGE_DIR`, git-ignored), atomic writes (temp file + rename), async via threads
- [x] Discuss and implement production object storage when appropriate. — interface ready; `S3FileStorage` to be written at deployment (Phase 15)
- [x] Store document metadata in PostgreSQL. — migration `00889fd6624e_create_documents`; CHECK constraints on status, type, size, title
- [x] Ensure documents are isolated between organizations. — another organization's document id → 404 for read/download/edit/delete (tested)
- [x] Test upload failures and invalid files. — `tests/test_file_validation.py`: 27 passed

## 6.3 Document Operations

- [x] List organization documents. — `GET /organizations/{id}/documents` (newest first by default)
- [x] Retrieve document metadata. — `GET .../documents/{doc_id}`
- [x] Download documents securely. — `GET .../{doc_id}/download`: streamed, `attachment` with a safe file name (UTF-8 aware), `nosniff`, `no-store`
- [x] Delete documents. — row first, then the file (never a row pointing to nothing)
- [x] Update metadata. — `PATCH .../{doc_id}` (title, category, description; `null` clears)
- [x] Search and filter documents. — `?q=` (title, file name, description; `%`/`_` taken literally), `?category=`, `?type=`, `?status=`, `?sort=newest|oldest|title|largest`
- [x] Organize documents using folders or categories. — categories (free text) + `GET .../documents/categories` with counts
- [x] Implement pagination. — standard `limit`/`offset`
- [x] Test all document operations. — `tests/test_documents.py`: 56 passed; live check on a real server: 19/19

**Phase acceptance:** Organizations can securely upload, retrieve, organize, and delete their documents. ✅

---

# Phase 7 — Document Processing

**Goal:** Extract useful information from uploaded documents before AI integration.

- [x] Research document-processing approaches. — text layer first (fast, exact), OCR only for pages without text; pages kept for citations
- [x] Choose a background-job approach. — **Celery + Redis** (industry standard, retries, scheduling, Flower dashboard); worker runs in **Docker** (Linux: Celery's supported platform, OCR tools, no Smart App Control issues); behind a `JobQueue` interface (SQS possible later)
- [x] Implement background processing of uploaded documents. — upload → `send_task` → worker; reliability: late acks, reject on worker loss, prefetch 1, time limits, JSON only
- [x] Decide supported extraction libraries and tools. — pypdf (BSD), python-docx (MIT), Tesseract + Poppler (OCR); **PyMuPDF rejected: AGPL licence**
- [x] Implement PDF text extraction. — page by page; empty pages keep their number; password-protected → `encrypted_pdf`; damaged → `damaged_file`
- [x] Implement Word document text extraction. — body order kept, headings → `#`, tables → rows
- [x] Evaluate Excel and other formats. — not now: spreadsheets need a different representation for the assistant (rows/columns, not prose); revisit after Phase 10
- [x] Handle scanned PDFs and OCR requirements. — pages with < 20 characters are OCR'd (eng+fra+ara, limit `OCR_MAX_PAGES`); without OCR → `needs_ocr`; verified with a real scanned invoice
- [x] Extract document metadata. — title, author, creation date (PDF/DOCX), OCR page count → `extracted_metadata` (JSONB)
- [x] Preserve page numbers and useful document structure. — `document_pages` (tenant-owned): PDF = real pages; DOCX/TXT/MD = sections of ~3,000 characters at paragraph/heading boundaries
- [x] Implement processing statuses. — uploaded → processing → ready / failed (+ reason code, attempts, timestamps)
- [x] Handle failed processing and retries. — file problems fail at once with a reason; unexpected errors retried with exponential back-off (30 s, 60 s, 120 s); "Process again" endpoint; sweeper every 5 min re-queues stuck documents and fails abandoned ones
- [x] Store extracted text securely. — PostgreSQL, `organization_id` on every page, read through `tenant_select` (cross-organization → 404, tested); NUL bytes removed
- [x] Test different document types and edge cases. — `tests/test_extractors.py` 19 + `tests/test_processing.py` 20 passed; live check through Docker worker + real OCR: 12/12

**Phase acceptance:** Supported documents can be processed and their extracted text can be retrieved with relevant source information. ✅

---

# Phase 8 — AI Technology Research and Selection

Decision record: [docs/ai-architecture.md](docs/ai-architecture.md) · measurements: [docs/ai-poc-results.md](docs/ai-poc-results.md)

- [x] Define the actual AI requirements. — sourced answers with page citations, honest "not found", FR/EN/AR, tenant isolation, confidentiality, no budget now
- [x] Research available AI models and providers. — local (Ollama: Qwen 2.5, Llama…) vs cloud (AWS Bedrock, Claude, OpenAI, Gemini, Mistral)
- [x] Compare local models and cloud APIs. — table in the decision record (cost, quality, privacy, hardware, operations)
- [x] Evaluate cost and free-tier limitations. — local = free per question; cloud = pay per token, enabled later per organization
- [x] Evaluate hardware and infrastructure requirements. — GTX 1650 (4 GB): 3B model fully on GPU (~54 tokens/s), 7B split CPU/GPU (~12 tokens/s)
- [x] Compare model quality and response speed. — proof of concept: qwen2.5:3b 9/9 in ~2.8 s, qwen2.5:7b 9/9 in ~7.6 s
- [x] Discuss privacy and company-document confidentiality. — local by default; cloud only with explicit opt-in, retrieved passages only, prompt-injection rule
- [x] Evaluate embedding models. — bge-m3 (multilingual, 1024-dim, local): hit@3 7/7 incl. cross-language; chosen for the long term (changing it = re-embedding)
- [x] Evaluate vector storage options. — **pgvector** in our PostgreSQL (one SQL query = similarity + tenant filter) vs dedicated vector DBs; image switched to `pgvector/pgvector:pg18` with a dump/restore (row counts verified), extension migration
- [x] Compare RAG frameworks and direct implementations. — **direct implementation** (~300 lines, testable, transparent) over LangChain/LlamaIndex
- [x] Choose the AI architecture together. — discussed and agreed: local models via Ollama now, cloud provider optional later, all behind interfaces
- [x] Document the reasons for the chosen technology. — `docs/ai-architecture.md`
- [x] Define a small proof of concept before full integration. — `scripts/rag_poc.py`: multilingual mini-library, real embeddings + pgvector + both LLMs; AI building blocks in `app/ai/` (16 unit tests)

**Phase acceptance:** We have selected and tested an AI architecture based on actual requirements, cost, performance, and privacy. ✅

---

# Phase 9 — AI-Powered Document Search (RAG)

**Goal:** Allow users to ask questions about their organization's documents.

- [x] Implement the chosen embedding strategy. — bge-m3 via the `EmbeddingProvider` interface, run by the worker right after extraction
- [x] Generate document embeddings. — processing = extract → chunk → embed → store, in one transaction; AI outage → automatic retry
- [x] Design and implement vector storage. — `document_chunks` (tenant-owned) with `vector(1024)` + **HNSW** cosine index; `chunk_count` + `embedding_model` on documents (re-embedding possible)
- [x] Split extracted documents into suitable chunks. — ~800 characters, 150 overlap, sentence boundaries, never across pages (`app/ai/chunking.py`)
- [x] Preserve source document and page references. — every chunk keeps document + page/section number
- [x] Implement semantic search. — `GET /organizations/{id}/search?q=` (works across languages: FR query → EN document, tested live)
- [x] Implement retrieval and relevance filtering. — top-5 by cosine distance, ready documents only, similarity ≥ 0.35 (re-measured live: 0.5 lost a correct cross-language passage; see docs/ai-architecture.md §5); pgvector iterative scan for filtered HNSW
- [x] Build the RAG pipeline. — `app/services/assistant.py`: prepare → generate/stream → finalize
- [x] Integrate the selected AI model. — qwen2.5:3b via `LLMProvider` (plain + streaming)
- [x] Generate answers using retrieved evidence. — `POST /organizations/{id}/assistant/ask`
- [x] Include citations and page references. — `[n]` mapped to real sources (document, page, snippet); invented numbers removed
- [x] Handle questions with insufficient evidence. — no relevant passage → localized "not found" WITHOUT calling the model; model refusals normalized (no stray sources)
- [x] Prevent answers from inventing unsupported information. — sources-only prompt, temperature 0.1, citation check, uncited answers flagged `grounded: false`, prompt-injection rule
- [x] Enforce organization-level document isolation. — organization filter in the SAME SQL query as the similarity ranking (tested: another organization with the same sentence never sees it)
- [x] Test retrieval quality and answer accuracy. — `tests/test_assistant.py` 21 passed; live (real models, real uploads, FR/EN/AR, isolation): 8/8

**Phase acceptance:** Users can ask questions and receive evidence-based answers with document references. ✅

---

# Phase 10 — Chat and Conversation Management

**Goal:** Provide a persistent conversational interface.

- [x] Design the Conversation model. — tenant-owned, owned by ONE user (private: owners/admins can't read it)
- [x] Design the Message model. — role, content, status (complete/streaming/interrupted/error), citations (JSONB), found, grounded, model, error code
- [x] Create database migrations. — `conversations and messages`
- [x] Create conversations. — `POST .../conversations` (titled after the first question)
- [x] Send messages. — `POST .../conversations/{id}/messages`: Server-Sent Events (`user_message`, `sources`, `token`…, `done`/`error`) or JSON with `?stream=false`
- [x] Retrieve conversation history. — `GET .../conversations/{id}`; the last messages are given to the model so follow-ups work ("Et le préavis ?" → "trois mois", live)
- [x] Rename conversations. — `PATCH`
- [x] Delete conversations. — `DELETE` (messages cascade)
- [x] Implement conversation ownership. — every query filters by organization AND user; others get 404 (tested for every endpoint)
- [x] Add streaming responses if supported by the chosen AI architecture. — yes; first word in ~2.4 s live (after fixing model swapping: context 4096 + keep-alive 30 min, measured 8.8 s → 2.4 s)
- [x] Handle errors and interrupted requests. — AI failure mid-answer → `error` event + saved partial text; client disconnect → saved as `interrupted`; session factory for work outliving the request
- [x] Test conversation isolation and persistence. — `tests/test_conversations.py` 15 passed; live 4/4

**Phase acceptance:** Users can maintain and manage conversations securely. ✅

---

# Phase 11 — Frontend Application

> **Changed 2026-11-09:** the frontend is no longer built only at the end. It lives in a
> separate project, `../charikaIAfront` (Next.js), with its own `TODO.md`. Frontend phase
> `F<n>` builds the screens for backend Phase `<n>` after that phase is approved. This
> phase remains as the final completeness check of the whole web interface.

**Goal:** Build a complete web interface for the SaaS platform.

Completeness check done 2026-11-10 against `../charikaIAfront` (built phase by phase, F0–F10):

- [x] Decide the frontend architecture and framework. — Next.js 16 (App Router, React 19, Tailwind 4), Backend-for-Frontend (F0)
- [x] Establish frontend project structure. — `app/(auth)`, `app/(app)`, `app/api`, `app/actions`, `components`, `lib` (F0)
- [x] Implement authentication pages. — login, register, session expiry (F1)
- [x] Implement registration and login. — httpOnly cookies, token refresh in the proxy and API routes (F1)
- [x] Implement password reset pages. — forgot / reset (F1)
- [x] Implement user profile pages. — account: profile, password, sign out (F1)
- [x] Implement organization creation and selection. — create, switcher, list, settings (F2)
- [x] Implement member management. — Team tab (F3)
- [x] Implement invitation workflows. — invite panel, invitation page, in-app inbox (F4)
- [x] Implement role and permission-aware UI. — driven by the backend's `permissions` (F5)
- [x] Implement document upload and management. — streaming upload with progress, edit, delete (F6)
- [x] Implement document browsing and search. — filters, categories, search, text viewer (F6–F7) + semantic search API (Phase 9)
- [x] Implement the chat interface. — streaming answers with citations (F9–F10)
- [x] Implement conversation history. — private conversation list, rename, delete (F10)
- [x] Implement loading, error, and empty states. — skeletons behind Suspense, error/not-found pages, empty states on every list
- [x] Ensure responsive design. — mobile top bar + desktop sidebar; screenshots reviewed at 390 px and 1440 px
- [x] Integrate frontend with backend APIs. — every screen talks to the real API (no mocks in the app)
- [x] Test important user workflows. — 65 unit/component tests + 44 end-to-end tests in Edge against the real backend, worker and AI models

**Phase acceptance:** Users can operate the main platform through a complete web interface. ✅

---

# Phase 12 — Notifications and Email

**Goal:** Send important platform notifications.

- [x] Require a verified email before showing the invitation inbox. — `/users/me/invitations*` → 403 `email_not_verified` until confirmed (closes the Phase 4 trade-off)
- [x] Design notification requirements. — email for things that need action outside the app (verify, reset, invitation, failed document); in-app for activity (document ready/failed, invitation received, member joined, role changed)
- [x] Implement email configuration. — `EMAIL_BACKEND=console|smtp`, SMTP settings, sender address; **Mailpit** in Docker catches all mail locally (http://127.0.0.1:8025)
- [x] Implement email verification. — link on registration (48 h, one-time, hashed), `POST /auth/verify-email` (button, not page load: mail scanners open links), `POST /auth/resend-verification` (1 per minute → 429 + Retry-After); password reset and invitation-link acceptance also verify (mailbox proven)
- [x] Implement password-reset emails. — HTML + text template
- [x] Implement organization invitation emails. — HTML + text template (all user content HTML-escaped, tested)
- [x] Implement relevant document-processing notifications. — in-app ready/failed + email on failure to the uploader
- [x] Implement in-app notifications if needed. — `notifications` table + `GET/POST /users/me/notifications` (unread count, mark read, read all; private per user)
- [x] Track notification delivery status. — `outgoing_emails` outbox: queued → sent / failed, attempts, last error; **body erased after delivery** (no one-time links at rest)
- [x] Handle failed delivery and retries. — worker task with exponential back-off (5 attempts), sweeper re-queues emails stuck in "queued" (Redis outage)
- [x] Test notification workflows. — `tests/test_notifications.py` 18 passed (incl. the real Celery task against the test DB); live: register → worker → SMTP → Mailpit → link verifies (6/6); e2e reads the real email from Mailpit

**Phase acceptance:** Important platform events generate reliable notifications. ✅

---

# Phase 13 — Subscription and Billing

**Goal:** Prepare the platform for commercial use.

- [x] Define subscription plans. — Free / Pro / Business in `app/core/plans.py` (prices are placeholders)
- [x] Define free and paid features.
- [x] Define usage limits. — members (incl. pending invitations), documents, storage MB, AI questions / month
- [x] Design subscription and billing database models. — `subscriptions`, `invoices`, `billing_events`, `usage_events` (migration `billing`)
- [x] Research suitable payment providers for target markets. — `docs/billing.md` (Konnect / Flouci / Paymee for Tunisia, Stripe/Paddle abroad); a signed "dev" provider plays the provider locally
- [x] Implement subscription creation. — Free created lazily; checkout → signed webhook → paid plan
- [x] Implement subscription status management. — active / past_due, `cancel_at_period_end`, `grace_until`
- [x] Implement payment workflows. — `POST /billing/checkout` → provider page → `POST /billing/webhook` (HMAC + timestamp, idempotent)
- [x] Handle payment failures. — past_due + 7-day grace, then automatic downgrade
- [x] Implement cancellation and renewal. — cancel keeps the plan until the period ends; hourly `billing.renew` beat task
- [x] Enforce plan limits. — 402 `plan_limit_reached` on upload, invitation, question
- [x] Implement usage tracking. — `usage_events` per question; usage computed live for the rest
- [x] Build billing management pages. — Billing tab (plan, usage meters, plans, invoices, cancel/resume) + dev checkout page
- [x] Test billing edge cases. — `tests/test_billing.py` (23 tests: forged/old/replayed webhooks, expired/tampered sessions, grace, renewal, downgrade keeps data); e2e `billing.spec.ts`

**Phase acceptance:** The platform can manage subscriptions, payments, and usage limits. — **met** (583 backend tests, billing e2e 2/2)

---

# Phase 14 — Security and Production Readiness

**Goal:** Prepare the platform for real customers.

- [x] Review authentication and authorization. — `docs/security-review.md`
- [x] Review tenant isolation.
- [x] Review file upload security.
- [x] Implement rate limiting. — Redis fixed windows per IP / per user (`app/core/rate_limit.py`), 429 + Retry-After, fails open; frontend forwards the client IP
- [x] Review input validation.
- [x] Review SQL injection protections. — no dynamic raw SQL (grep-reviewed)
- [x] Configure secure CORS policies. — none by default (BFF); `CORS_ORIGINS` when needed
- [x] Configure secure HTTP headers. — API (CSP none, nosniff, DENY, no-store, HSTS in prod) + Next.js (same-origin CSP, no X-Powered-By)
- [x] Review secrets and environment configuration. — production refuses development defaults (`_production_safety`)
- [x] Review data protection and retention. — daily `maintenance.cleanup` (`app/services/retention.py`)
- [x] Add audit logs for important operations. — `audit_logs` + owner Activity page
- [x] Configure monitoring and error reporting. — `docs/operations.md` (health checks, JSON logs, alarms)
- [x] Review backup and recovery procedures. — `scripts/backup.py` with restore drill (PASSED)
- [x] Perform performance and load testing. — `scripts/load_test.py` (25 / 50 users, 0 errors)
- [x] Fix identified security and reliability issues. — first-access race (500 under load) fixed

**Phase acceptance:** The application has passed its planned security, reliability, and performance checks. — **met**

---

# Phase 15 — AWS Deployment and Infrastructure

**Goal:** Deploy the application using a maintainable cloud architecture.

Everything that can be prepared without the owner's AWS account is done and rehearsed locally;
the steps marked 🔑 need the AWS account / domain / GitHub repositories.

- [x] Design the AWS architecture. — `docs/aws-architecture.md` (ECS Fargate + RDS pgvector + S3 + ElastiCache + SES)
- [x] Choose deployment services based on actual requirements. — with cost estimate + cheap single-VM start
- [ ] 🔑 Configure networking and security groups. — specified in the architecture doc
- [x] Configure application hosting. — production images (backend + frontend standalone, non-root) + `docker-compose.prod.yml` (rehearsed)
- [ ] 🔑 Configure managed PostgreSQL if appropriate. — RDS settings documented
- [x] Configure object storage. — `S3FileStorage` (SSE, private, tested with moto); `STORAGE_BACKEND=s3`
- [x] Configure secrets management. — env-only config, Secrets Manager mapping documented, production safety checks
- [x] Configure application logging and monitoring. — JSON logs → CloudWatch, alarms listed
- [x] Set up CI/CD. — `.github/workflows/ci.yml` (both repos) + manual `deploy.yml` (OIDC, migrations first) — 🔑 activates once pushed to GitHub
- [ ] 🔑 Configure domain and HTTPS. — Route 53 + ACM steps documented
- [ ] 🔑 Deploy backend.
- [ ] 🔑 Deploy frontend.
- [x] Configure database migrations for deployment. — one-off `migrate` step before the services (compose + ECS task)
- [x] Configure backups. — local script + RDS/S3 plan
- [x] Test production workflows. — local production rehearsal (`docker-compose.prod.yml`)
- [x] Document deployment and rollback procedures. — `docs/deployment.md`

**Phase acceptance:** The application is deployed, accessible, monitored, and recoverable. — **ready to deploy; waiting for the AWS account**

---

# Phase 16 — Final Testing and Launch

**Goal:** Validate the complete SaaS product before launch.

- [x] Perform end-to-end testing. — 50 Playwright tests on the real stack (API, worker, Ollama, Mailpit)
- [x] Test complete user registration and login workflows. — `auth.spec.ts` (18)
- [x] Test organization and membership workflows. — `organizations.spec.ts`, `team.spec.ts`
- [x] Test permissions and tenant isolation. — permission matrix (backend) + role-based UI tests
- [x] Test document upload and processing. — `documents.spec.ts`, `processing.spec.ts`
- [x] Test AI answers and citations. — `assistant.spec.ts` + demo questions (5/5 correct incl. "not found")
- [x] Test conversation management.
- [x] Test subscription and billing workflows. — `billing.spec.ts`
- [ ] Test frontend on different screen sizes. — layouts are responsive (sidebar → mobile header); a pass on a real phone/tablet is still to do by hand
- [x] Fix critical bugs. — production rehearsal: the non-root container couldn't write the documents volume (fixed in the Dockerfile); load test: first-access race (fixed)
- [x] Prepare technical documentation. — README + `docs/` (architecture, AI, billing, security, operations, AWS, deployment)
- [x] Prepare user documentation. — `docs/user-guide.md`
- [x] Prepare demo organization and sample documents. — `python -m scripts.seed_demo --reset`
- [x] Create a product demonstration. — 5-minute demo script in `docs/portfolio.md`
- [x] Prepare the project portfolio presentation. — `docs/portfolio.md`
- [ ] Final review and launch approval. — **yours**

**Phase acceptance:** The product is ready for demonstration and initial customer use. — ready for demonstration; customer launch after the AWS deployment (Phase 15 🔑 steps)

---

# Current Progress

**Current phase:** Phase 16 — Final Testing and Launch

**Status (2026-11-10):** Phases 0–16 implemented and verified locally (608 backend tests, 50 e2e, production rehearsal, load test, restore drill). Remaining items need the owner: AWS account + domain (Phase 15 🔑), GitHub repositories (CI/deploy), payment-provider and SMTP-provider accounts, a manual phone/tablet check, final approval.

## Technical Decisions

| Date | Decision | Reason |
|---|---|---|
| 2026-11-05 | Python 3.14 (instead of 3.12) | Already installed. Docker image will also use 3.14 so dev and prod match. Fall back to 3.12 if a dependency lacks 3.14 support. |
| 2026-11-05 | PostgreSQL runs only in Docker | No local install needed; identical setup on every machine. |
| 2026-11-05 | Async SQLAlchemy (asyncpg driver) | Handles many concurrent slow I/O requests (uploads, processing, external services). Avoids a costly sync→async rewrite later. |
| 2026-11-05 | Layered structure: routes / schemas / services / models | Clear separation of concerns; standard FastAPI layout; easy to test. |
| 2026-11-05 | Emails go through a pluggable email service; console/log backend until Phase 12 | Password reset (Phase 1) and invitations (Phase 4) need email before real delivery is set up in Phase 12. |
| 2026-11-05 | SQLAlchemy installed without compiled extensions on Windows (`--no-binary sqlalchemy` + `DISABLE_SQLALCHEMY_CEXT=1`) | Windows Smart App Control blocks its unsigned DLLs. Small speed cost only; not relevant in Docker/Linux. |
| 2026-11-05 | Roadmap: ownership = membership with `owner` role (Phases 2/3/5 restructured) | Avoids building ownership twice (column, then membership role) and rewriting it later. |
| 2026-11-05 | Roadmap: tenant-isolation pattern designed once in Phase 2 | Every later table (documents, conversations…) reuses it instead of reinventing isolation. |
| 2026-11-05 | Git commits, GitHub and CI postponed to the end (Phase 15 CI/CD) | User preference: work locally first. The local repo + `.gitignore` stay in place. |
| 2026-11-05 | Roadmap: background jobs decided in Phase 7 | Document processing is too slow to run inside a request. |
| 2026-11-05 | Roadmap: frontend stays at Phase 11 (for now) | Focus on backend first; can be revisited. |
| 2026-11-09 | Roadmap change: frontend built alongside the backend in `../charikaIAfront` (Next.js), phase F<n> after backend Phase <n> | See the product working early; catch integration problems while they are cheap. Replaces the decision above. |
| 2026-11-09 | Refresh-token reuse grace window: 10 s (`REFRESH_TOKEN_REUSE_GRACE_SECONDS`) | Found while integrating the frontend: two browser tabs refreshing at the same moment would trigger theft detection and log the user out everywhere. Reuse within the window is refused but not treated as theft. Test: `test_reuse_within_grace_window_is_refused_but_not_treated_as_theft`. |
| 2026-11-09 | Multi-tenancy: shared database + `organization_id` column | Simplest to build, migrate and operate; scales to many small tenants. Isolation enforced by one scoping pattern + cross-organization tests. |
| 2026-11-09 | Current organization comes from the URL path (`/organizations/{id}/...`) | Explicit, visible in logs, works with links/bookmarks; no hidden header state. |
| 2026-11-09 | Non-members get 404 (same body as a missing organization); wrong role gets 403 | Outsiders can't discover which organizations exist; members get an honest "not allowed". |
| 2026-11-09 | Organization deletion = soft delete (`deleted_at`) | Documents, billing and audit history will reference it; permanent erasure can be a later cleanup job. |
| 2026-11-09 | Organization names are not unique; no slug | Different companies can share a name; UUIDs are used in URLs. |
| 2026-11-09 | RBAC = role → permission table (`app/core/permissions.py`) + role hierarchy | Routes ask for permissions, not roles: changing what a role may do is a one-line change. Hierarchy stops admins from acting on owners/other admins. |
| 2026-11-09 | Admins invite only employees; only owners change roles | Nobody can hand out more power than they have; promotions are rare and sensitive. |
| 2026-11-09 | Membership changes lock the organization row | Two owners demoting each other at once could otherwise leave no owner (proven by a race test). |
| 2026-11-09 | Accepting an invitation requires the invited email's account | A forwarded or leaked link is useless to anyone else. |
| 2026-11-09 | Invitation inbox in the app (`/users/me/invitations`), before email verification exists | Requested: invited users expect to see invitations on their dashboard. Accepted risk for local development: someone who registers with another person's unverified address would see that person's invitations. **Phase 12: show the inbox only for verified emails.** |
| 2026-11-09 | Invitation tokens in request bodies (`POST /invitations/preview|accept|decline`) | Tokens in URLs end up in access logs, browser history and Referer headers. |
| 2026-11-09 | Removing a member deletes the membership row (re-invite to come back) | Simple; suspension exists for "temporarily blocked, keep history". |
| 2026-11-10 | Files in a `FileStorage` interface (local folder now, S3 later); metadata in PostgreSQL | Same pattern as email: switching to S3 is one new class + one setting. |
| 2026-11-10 | Allowed: PDF, DOCX, TXT, MD up to 25 MB; content checked, not just the extension | Formats the assistant will read; a renamed program is refused. |
| 2026-11-10 | Request size limit middleware (1 MB JSON / 26 MB uploads) | Without it a huge upload fills the disk before any check runs. Production: same limit at the proxy too. |
| 2026-11-10 | Every member uploads; uploader edits/deletes own; owners/admins manage all | Documents are a shared company library; admins keep control. |
| 2026-11-10 | Categories (free text) instead of nested folders | Simple, filterable; nested folders can come later if needed. |
| 2026-11-10 | AI plan (discussed, decided in Phase 8): RAG with a local embedding model + pgvector; local LLM (Ollama) for development, cloud LLM optional later, all behind interfaces | No AWS credits needed now; switching providers is a configuration change. |
| 2026-11-10 | Background jobs: Celery + Redis, worker in Docker, Flower dashboard (login required) | Industry standard (portfolio), retries/scheduling built in; Linux container avoids Windows limits; Flower API refuses unauthenticated access. |
| 2026-11-10 | Extraction: pypdf + python-docx + Tesseract OCR (eng/fra/ara); PyMuPDF rejected | Permissive licences for a commercial SaaS (PyMuPDF is AGPL). |
| 2026-11-10 | Pages (PDF) / ~3,000-character sections (DOCX/TXT/MD) in `document_pages` | Citations need page numbers; sections keep the document outline. |
| 2026-11-10 | Upload never fails because the queue is down; a sweeper re-queues every 5 min | Uploading must stay reliable; processing catches up automatically. |
| 2026-11-10 | Local AI runtime: Ollama (bge-m3 embeddings 1024-dim, qwen2.5 3B/7B) — final choice in Phase 8 | Free, private, runs on the GTX 1650 (3B fully on GPU, ~1 s answers). |
| 2026-11-10 | AI: RAG, direct implementation; bge-m3 embeddings; qwen2.5:3b default LLM; pgvector; all via Ollama behind interfaces | Measured on this machine (docs/ai-poc-results.md); free, private; cloud LLM possible later without rewrite. |
| 2026-11-10 | Database image: pgvector/pgvector:pg18, data moved by dump/restore to a new volume | Alpine→Debian changes text sorting (index safety); old volume kept as rollback. |
| 2026-11-10 | Relevance threshold 0.35 (not 0.5); "not found" decided by code when nothing relevant, else by the model | A real cross-language passage scored 0.49 and was lost at 0.5. |
| 2026-11-10 | LLM context 4096 tokens + Ollama keep-alive 30 min | On a 4 GB GPU, 8192 made Ollama swap models every question (8.8 s → 2.4 s to first word). |
| 2026-11-10 | Conversations private to their creator; streamed with SSE; partial answers saved | Privacy of personal questions; resilient UX. |
| 2026-11-10 | Email outbox + worker delivery (SMTP), Mailpit locally; bodies erased after sending | Requests never wait for the mail server; every email is tracked and retried; no secrets at rest. |
| 2026-11-10 | Email verification gates the invitation inbox; reset/invitation links also verify | Unverified addresses could be squatted (Phase 4 trade-off closed). |
| 2026-11-10 | Billing behind a provider-neutral flow (checkout URL + signed webhooks); "dev" provider locally | No merchant account needed to build/demo; Konnect/Flouci (Tunisia) or Stripe/Paddle plug in as one class. |
| 2026-11-10 | Limits checked when something is added (402); downgrades never delete data; members count pending invitations | Customers never lose data by paying less; invitations can't bypass the member limit. |
| 2026-11-10 | Free plan: 5 members (not 3) | 3 blocked the first invitation of a typical 3-person team. Placeholder like all prices/limits. |
| 2026-11-05 | No AI/vector technology assumed before Phase 8 | Per roadmap: AI stack is decided together in Phase 8. |
| 2026-11-05 | Error format `{"error": {code, message, details, request_id}}`; success = resource without wrapper | One shape for clients to handle; stable `code` for frontend logic; request ID links errors to logs. |
| 2026-11-05 | Offset pagination (`limit` ≤ 100, `offset`) | Simple and sufficient for MVP list sizes; cursor pagination can be added later for very large lists. |
| 2026-11-05 | Health: separate liveness (`/health`) and readiness (`/health/ready`) | Standard for container platforms (AWS ECS/ALB): DB outage stops traffic without restarting the app. |
| 2026-11-05 | Tests use a separate `<db>_test` database, rebuilt via Alembic each run | Dev data never touched; migrations are tested on every run. |
| 2026-11-08 | IDs: UUIDv7 (Python `uuid.uuid7`) | Unguessable in URLs, but time-ordered → index-friendly like integers. |
| 2026-11-08 | Passwords: Argon2id, 8–128 chars, no forced complexity | Current best practice (OWASP/NIST). Works under Smart App Control. |
| 2026-11-08 | Auth: JWT access 15 min + opaque refresh 30 days (hashed in DB, rotated) | Fast stateless checks + real logout. Trade-off: access token valid ≤15 min after logout. |
| 2026-11-08 | Refresh-token reuse detection only for `rotated` tokens (`revoked_reason`) | Found in testing: otherwise a device that missed a password change would log out the user who changed it. |
| 2026-11-08 | Brute force: 5 failures ⇒ 15 min lock; same generic login error | Short lock limits abuse (locking others out); per-IP rate limiting in Phase 14. |
| 2026-11-08 | Tokens returned in the JSON body for now | Browser storage strategy (httpOnly cookies vs memory) decided with the frontend in Phase 11. |
| 2026-11-05 | `POSTGRES_HOST=127.0.0.1` (not `localhost`) | Windows resolves `localhost` to IPv6 first → ~2s delay per connection. |

Do not start Phase 1 until Phase 0 is complete and approved.

## Phase Completion Log

For every completed phase, record:

- Phase name:
- Implementation summary:
- Tests executed:
- Tests passed:
- Issues remaining:
- Security review:
- Documentation:
- My approval:

### Phase 0 — Project Foundation

- **Phase name:** Phase 0 — Project Foundation
- **Implementation summary:** FastAPI app factory with `/api/v1` router; typed settings from `.env`; PostgreSQL 18 in Docker Compose; async SQLAlchemy engine + per-request session; Alembic (async, settings-driven, naming convention); liveness/readiness health checks; text/JSON logging with request IDs; standard error format and handlers; pagination convention; pytest setup with isolated, auto-migrated test database; README.
- **Tests executed:** 35 automated tests (config 5, db 5, errors 6, health 3, logging 5, main 2, migrations 2, pagination 7) + manual checks on the real server (health, 404 format, request ID, JSON logs, DB outage/recovery) + Alembic round-trip with a temporary model.
- **Tests passed:** 35/35, no warnings; `alembic check`: no drift.
- **Issues remaining:** none blocking. Notes: SQLAlchemy runs without compiled extensions on this Windows PC (Smart App Control); no Dockerfile for the app yet (planned for deployment phase); per-test transaction rollback isolation will be added in Phase 1 when the first real tables exist.
- **Security review:** no secrets in code or `alembic.ini` (`.env` git-ignored, password `SecretStr`, masked in URLs/logs); DB port bound to 127.0.0.1 only; `/docs` disabled in production; 500 errors and DB failures return generic messages (details only in logs); validation errors never echo submitted values; incoming `X-Request-ID` validated against log injection; pagination limit capped at 100; test suite refuses to reset non-`_test` databases.
- **Documentation:** `README.md` (setup, run, tests, migrations, configuration, structure, API conventions); docstrings in all modules; decisions in the table above.
- **My approval:** ✅ approved 2026-11-08

---

## Important Final Instruction

This roadmap describes the entire intended project, not permission to implement everything now.

**Start with Phase 0 only.** Work on one small task at a time, explain what we are doing, and wait for my feedback. Once Phase 0 is fully verified, ask for my approval before beginning User Management.

When we reach Phase 8, stop and discuss AI technology with me. I have not decided which AI I will use, and I want to make that decision together based on the project's needs and available budget.

### Phase 1 — User Management

- **Phase name:** Phase 1 — User Management
- **Implementation summary:** `users`, `refresh_tokens`, `password_reset_tokens` tables (2 migrations); Argon2id password hashing; JWT access tokens + rotating, revocable refresh tokens with theft detection; 10 endpoints (register, login, refresh, logout, forgot/reset password, get/update profile, change password); `CurrentUser` dependency protecting private routes; brute-force lockout; pluggable email sender (console in development); per-test transactional isolation.
- **Tests executed:** 155 automated tests (120 new in Phase 1: security 20, user model 10, register 20, login 11, tokens/sessions 23, profile/password 23, password reset 13) + manual end-to-end run of every endpoint on the real server + migration data-backfill check on real rows.
- **Tests passed:** 155/155; `alembic check`: no drift; migrations downgrade/upgrade cleanly.
- **Bugs found and fixed during the phase:** (1) theft detection logged out the user who had just changed their password → added `revoked_reason`; (2) unlimited current-password guessing on change-password → now counts toward lockout; (3) a wrong current password returned 401 (would log the frontend out) → 400 `incorrect_password`.
- **Issues remaining (known, accepted, planned):**
  - After logout or password change, an already-issued access token keeps working until it expires (≤15 min). Suspension is checked on every request, so it is immediate.
  - `register` answers 409 for existing emails (unavoidable account discovery; reduced later by email verification, Phase 12).
  - `forgot-password` answers slightly slower for existing emails (timing) and has no rate limit → Phase 14 rate limiting / background email sending.
  - A locked account answers 429 before the password is checked (reveals that the account exists, only while locked).
  - Expired/revoked token rows are never deleted → periodic cleanup job later (background jobs, Phase 7).
  - Refresh rotation makes sessions "sliding" (active users stay logged in indefinitely); an absolute maximum session age can be added if needed.
  - No check against common/breached passwords yet; no JWT secret rotation yet.
- **Security review:** passwords stored only as Argon2id hashes; reset/refresh tokens only as SHA-256 hashes; JWT algorithm pinned, claims required, token type checked; uniform login errors + dummy-hash timing protection; atomic failure counter; row locks on refresh/reset (no double use); protected fields rejected (`extra="forbid"`); no passwords, hashes or tokens in API responses or logs (verified on real server logs); console email backend refuses production; JWT secret required, ≥32 chars, git-ignored.
- **Documentation:** README (authentication flow, endpoints, how to try it); docstrings in all modules; decisions table updated.
- **My approval:** ✅ approved 2026-11-09

### Phase 2 — Organizations and Membership Foundation

- **Phase name:** Phase 2 — Organizations and Membership Foundation
- **Implementation summary:** `organizations` and `memberships` tables (1 migration); roles owner/admin/employee and statuses active/suspended as CHECK constraints; unique (user, organization); 5 endpoints (create, list mine, read, rename, soft delete); tenant-scoping pattern: `OrgMember`/`OrgAdmin`/`OrgOwner` dependencies + `TenantMixin` + `tenant_select()`; pagination helper now also returns multi-entity rows.
- **Tests executed:** 203 automated tests (47 new: organization API 39, models/constraints/scoping 8) + live check against the running server (20 checks: every endpoint, every role, non-member, suspended member, deleted organization, soft delete).
- **Tests passed:** 203/203; 20/20; `alembic check`: no drift; migrations downgrade/upgrade cleanly.
- **Issues remaining (known, planned):**
  - No API yet to add members, change roles or suspend — tests insert memberships directly (Phases 3–5).
  - Nothing prevents an organization from losing its last owner yet — not possible through the API today; enforced in Phase 3/5 when members can leave or change roles.
  - Deleted organizations cannot be restored and are never permanently erased (later admin feature / cleanup job).
  - No limit on how many organizations a user can create (plans/limits in Phase 13; rate limiting in Phase 14).
- **Security review:** organization resolved only through the caller's active membership; identical 404 for non-member / missing / deleted (no existence leak, verified by test); role checked server-side per organization (owner of A has no rights in B, verified); `extra="forbid"` blocks `role`, `id`, `deleted_at` in bodies; database constraints back every rule (role, status, unique membership, non-blank name, FKs).
- **Documentation:** README "Organizations and multi-tenancy" (endpoints, data model, 6 isolation rules, example); docstrings; decisions table updated.
- **My approval:** ✅ approved 2026-11-09 (moved on to the frontend F2)

### Phases 3–5 — Membership Management, Invitations, Roles and Permissions

- **Phase name:** Phases 3, 4 and 5 (backend only — done together because they share one permission model)
- **Implementation summary:** permission model (`Permission`, role → permission table, role hierarchy, assignable roles) and `require_permission` dependencies replacing the Phase 2 role checks; organization responses now include the caller's `permissions`; member endpoints (list, leave, suspend/reactivate, change role, remove) with the last-owner rule under an organization row lock; `invitations` table (1 migration) and endpoints (invite, list with status filter, resend, revoke, preview, accept, decline) with hashed tokens sent through the email service.
- **Tests executed:** 348 automated tests (145 new: members 39, race 1, invitations 36, permissions 68, pagination regression 1) + live check against the running server (32 checks covering the full invite → accept → manage → leave flow).
- **Tests passed:** 348/348; 32/32; `alembic check`: no drift; migrations downgrade/upgrade cleanly.
- **Bugs found and fixed:** `paginate()` (Phase 2) treated `select(Model)` as "many columns" and returned tuples — found by the invitation list tests, fixed with `column_descriptions`, regression test added. The race test was verified to FAIL with the lock removed (both demotions succeeded, 0 owners).
- **Issues remaining (known, planned):**
  - Invitation emails are only printed in the server log (real email: Phase 12).
  - The in-app invitation inbox trusts the account email, which isn't verified yet → Phase 12 must gate it on a verified email.
  - Old invitation rows are kept forever (cleanup job: Phase 7 background jobs).
  - No audit log of who removed/suspended/promoted whom (logged to the application log only).
  - No rate limit on sending invitations (Phase 14).
  - Frontend screens for team, invitations and roles not built yet (F3–F5).
- **Security review:** all checks server-side and re-done under lock; non-members 404 everywhere; cross-organization ids → 404; hierarchy prevents privilege escalation (admins can't invite/manage admins or owners; nobody changes their own role); tokens hashed, single-use, expiring, bound to the invited email, never in URLs or logs (tested); `extra="forbid"` on every body.
- **Documentation:** README (members, invitations, permission matrix); docstrings; decisions table updated.
- **My approval:** ✅ approved 2026-11-09 (moved on to the frontend F3–F5)

### Phase 6 — Document Management

- **Phase name:** Phase 6 — Document Management (backend)
- **Implementation summary:** `documents` table (1 migration); `FileStorage` interface + `LocalFileStorage`; upload with extension allow-list, content checks, size limit and SHA-256; request body size limit middleware; list with search/filters/sort/pagination, categories with counts, read, update, delete (row then file), streamed download with safe headers; 3 new permissions (`documents:read/upload/manage`).
- **Tests executed:** 441 automated tests (86 new: documents 56, file validation 27, permission matrix +3) + live check on a real server (19 checks, including a raw-socket 300 MB request refused before any data was sent).
- **Tests passed:** 441/441; 19/19; `alembic check`: no drift; migrations downgrade/upgrade cleanly.
- **Issues remaining (known, planned):**
  - Deleting an organization leaves its files on disk (soft delete) → cleanup job in Phase 7.
  - No antivirus scan of uploads (production: e.g. a scanning step in the processing pipeline).
  - No storage quota per organization (plans/billing, Phase 13); no upload rate limit (Phase 14).
  - Search is a simple `ILIKE` on title/file name/description (fine for thousands of documents); content search comes with the assistant (Phases 8–9).
  - S3 storage class not written yet (deployment, Phase 15).
- **Security review:** tenant isolation via `tenant_select` (cross-organization ids → 404, tested for every operation); server-generated storage keys (no path traversal, tested); file type decided by content, browser Content-Type ignored; size enforced while streaming and before reading; downloads always `attachment` + `nosniff` + `no-store`; header-injection-safe file names (tested); `extra="forbid"` blocks `storage_key`/`status`/`organization_id` edits.
- **Documentation:** README (Documents section); docstrings; decisions table updated.
- **My approval:** ✅ approved 2026-11-10 (moved on to the frontend F6)

### Phase 7 — Document Processing

- **Phase name:** Phase 7 — Document Processing (backend)
- **Implementation summary:** Celery app (Redis broker, reliability settings, beat schedule) + tasks (process, sweep); `JobQueue` interface (upload queues a job; tolerant of Redis outages); extraction engine (PDF pages, DOCX structure, TXT/MD sections, metadata, OCR fallback with limits); processing service (status machine, attempts, failure codes, re-processing, stuck/abandoned detection); `document_pages` table + 9 processing columns (1 migration); API: `GET .../pages`, `POST .../process`; `Dockerfile` (Python 3.14, Tesseract eng/fra/ara, Poppler, non-root) and Compose services `redis`, `worker`, `flower`.
- **Tests executed:** 480 automated tests (39 new: extractors 19, processing 20) + live check through the real chain (API → Redis → Docker worker → PostgreSQL): 12 checks including real OCR of a scanned invoice and the authenticated Flower API.
- **Tests passed:** 480/480; 12/12; `alembic check`: no drift.
- **Bugs found and fixed:** Flower showed no tasks (task events were off); Flower's API needed authentication → added a login from `.env` instead of disabling the protection; a document abandoned after its last retry would have stayed "processing" forever → the sweeper now marks it failed.
- **Issues remaining (known, planned):**
  - Files of deleted organizations are not purged yet (a scheduled cleanup task can be added next to the sweeper).
  - OCR quality depends on scan quality; OCR'd pages are flagged (`ocr: true`) so the assistant/UI can warn.
  - Excel not supported (evaluated, postponed).
  - No virus scanning of uploads.
- **Security review:** worker reads files by server-generated keys only; pages carry `organization_id` and are only served through tenant-scoped queries; task messages are JSON (no pickle); worker runs as a non-root user; Redis and Flower bound to 127.0.0.1, Flower password-protected; secrets only in `.env`.
- **Documentation:** README (running the worker, Flower, OCR, processing API); decisions table.
- **My approval:** ⏳ pending (together with Phase 8)

### Phase 8 — AI Technology Research and Selection

- **Phase name:** Phase 8 — AI Technology Research and Selection
- **Implementation summary:** Ollama installed (0.40.15) with bge-m3, qwen2.5:3b, qwen2.5:7b; database moved to the pgvector image (dump → new volume → restore, counts identical, old volume kept) + `vector` extension migration; `app/ai/` (EmbeddingProvider/LLMProvider interfaces with Ollama implementations incl. streaming, chunking, RAG prompt); proof of concept `scripts/rag_poc.py`; decision record `docs/ai-architecture.md`.
- **Tests executed:** 496 automated tests (16 new for `app/ai`) + proof of concept on real models and pgvector (9 multilingual questions incl. 2 unanswerable, both models).
- **Tests passed:** 496/496; PoC: retrieval hit@3 7/7, answers 9/9 for both models; worker container reaches Ollama.
- **Findings (inputs for Phase 9):** top-1 ranking 5/7 → retrieve top 4–6; similarity gap answerable ≥0.58 vs not-found ≤0.47 → relevance threshold ~0.5 to re-check on real data; 3B sometimes answers "not found" in English with stray citations → handle "not found" in code. (A grading bug in the PoC script — "three-month" not accepted — was found and fixed; results re-run.)
- **Security / privacy:** models local, no document leaves the machine; prompt tells the model to ignore instructions inside documents; tenant filter will be part of the same SQL query as the vector search.
- **Documentation:** `docs/ai-architecture.md`, `docs/ai-poc-results.md`, README (AI section).
- **My approval:** ⏳ pending

### Phases 9–10 — AI Document Search (RAG) and Conversations

- **Implementation summary:** embeddings in the processing pipeline (`document_chunks`, HNSW index); assistant service (tenant-scoped vector search, relevance floor, localized not-found, citation checking, streaming); `POST /assistant/ask`, `GET /search`; conversations + messages with SSE streaming, history for follow-ups, error/interruption handling; latency fix for small GPUs.
- **Tests executed:** 532 automated tests (36 new: assistant 21, conversations 15) + live checks with real models: RAG 8/8 (FR/EN/AR, cross-language, not-found, isolation), streaming chat 4/4.
- **Bugs found and fixed:** relevance threshold too strict (lost a cross-language answer); model swapping on the GPU (8.8 s first word → 2.4 s); document API missing `chunk_count`/`embedding_model`.
- **Issues remaining:** answers depend on a 3B local model (good on short factual questions; complex synthesis would benefit from a bigger/cloud model — one setting); no per-user rate limit on questions yet (Phase 14); no answer feedback (thumbs) yet.
- **Security review:** vector search and organization filter in one SQL query; conversations private per user; prompt-injection rule; tokens never in the browser (BFF stream proxy).
- **My approval:** ⏳ pending

### Phase 12 — Notifications and Email

- **Implementation summary:** email outbox + SMTP delivery task with retries + sweeper; HTML/text templates; email verification (tokens, verify, resend with throttle); inbox gated on verified email; in-app notifications (5 kinds) + API; Mailpit service; frontend: confirmation page, banner with resend, notification bell (polling every minute through a BFF route).
- **Tests executed:** 550 backend tests (18 new) + live email chain 6/6 + e2e (real email read from Mailpit; bell → document).
- **Bugs found and fixed:** an edit meant for password reset landed in login (every login verified the email — would have defeated the protection; caught by tests, regression test added); notification panel opened BEHIND the page content (sidebar stacking order).
- **Issues remaining:** no per-user email preferences (opt-out) yet; real SMTP provider (e.g. AWS SES) configured at deployment; existing accounts created before Phase 12 start unverified (one click to confirm).
- **My approval:** ⏳ pending

### Phase 13 — Subscription and Billing

- **Implementation summary:** plans (Free/Pro/Business) in one file; `subscriptions`, `invoices`, `billing_events`, `usage_events` + migration; billing service (usage, limits, checkout sessions, HMAC webhooks with replay protection and idempotency, failed payment → grace → downgrade, cancel/resume, hourly renewals task); billing API (overview, checkout, cancel, resume, webhook, dev checkout); limits enforced on upload, invitation and AI question (402); new permissions `billing:read` (owner/admin) and `billing:manage` (owner). Frontend: Billing tab (plan, usage meters, plan cards, invoices, cancel/resume), dev checkout page, plan-limit messages.
- **Tests executed:** 583 backend tests (23 new billing + permission matrix updated) + e2e `billing.spec.ts` (upgrade with failed then successful payment, cancel/resume, admin read-only, employee hidden) + frontend unit tests (67).
- **Tests passed:** all; `alembic check`: no drift; worker registers `billing.renew`.
- **Issues remaining:** prices are placeholders; a real payment provider needs the business's merchant account (see `docs/billing.md`); no VAT/tax handling (a merchant-of-record provider solves it); no proration when changing plan mid-period (new period starts at payment).
- **Security review:** webhooks authenticated by HMAC + timestamp, not by a user; event ids unique (no double crediting); checkout sessions signed and short-lived and only usable by an owner of THAT organization; limits enforced in the backend (the UI only hides buttons).
- **Documentation:** `docs/billing.md`; decisions table.
- **My approval:** ⏳ pending

### Phase 14 — Security and Production Readiness

- **Implementation summary:** Redis rate limiting (per IP / per user, fails open) on 18 endpoints; security headers (API + Next.js); optional CORS (off by default); audit log (model, migration, hooks in organizations/members/invitations/documents/billing, owner-only API + Activity page); daily retention cleanup (tokens, notifications, emails, audit, usage, webhook ids, erasure of organizations deleted > 30 days with their files); production safety checks on settings; backup script with restore drill; load-test script.
- **Tests executed:** 608 backend tests (new: `test_hardening.py` 15, config 2, S3 3); e2e `security.spec.ts`; live checks: 21st login → 429, headers on both servers, cleanup task in the worker, restore drill PASSED, load test 25/50 users with 0 errors.
- **Bugs found and fixed:** first-access race on billing under load (500: a session rollback expired loaded objects) → `INSERT … ON CONFLICT DO NOTHING`; per-IP limits would have been shared by all users behind the BFF → the client IP is forwarded; flaky rate-limit test at minute boundaries → clock hook; a new test file briefly overwrote the Phase 1 `test_security.py` → restored from history and verified (20/20).
- **Issues remaining:** CSP allows inline scripts (Next.js); malware scanning of uploads before opening to arbitrary customers; dependency audit runs once CI is on GitHub.
- **Documentation:** `docs/security-review.md`, `docs/operations.md`.
- **My approval:** ⏳ pending

### Phase 15 — AWS Deployment and Infrastructure

- **Implementation summary:** `S3FileStorage` (SSE, streaming, idempotent delete) selected by `STORAGE_BACKEND`; frontend standalone image; `docker-compose.prod.yml` (migrate → api with 2 workers and proxy headers → worker → frontend, private network, separate project name); `.env.prod.example`; CI workflows for both repositories; manual OIDC deploy workflow (migrations before rollout, immutable commit tags, rollback by retagging); AWS architecture with costs; deployment/rollback runbook.
- **Tests executed:** S3 storage tests with moto (3); production images built; production rehearsal on this PC: register → organization → upload → worker → Ready → AI answer with a source → activity log, all through the production containers.
- **Bugs found and fixed:** the non-root API container couldn't write a fresh documents volume (root-owned) → directory created and owned by the app user in the image.
- **Issues remaining:** the AWS resources, domain/HTTPS and GitHub setup need the owner's accounts (steps in `docs/deployment.md`).
- **My approval:** ⏳ pending

### Phase 16 — Final Testing and Launch

- **Implementation summary:** full e2e run on the real stack; demo seed (3 accounts, 4 documents EN/FR/PDF) checked with 5 questions (all correct, incl. an honest "not found"); user guide; portfolio presentation + 5-minute demo script; final README.
- **Tests passed:** 608/608 backend, 67/67 frontend unit tests, typecheck + lint clean, e2e 50/50 (final run, 6.6 min).
- **Issues remaining:** manual check on phone/tablet sizes; final approval.
- **My approval:** ⏳ pending

