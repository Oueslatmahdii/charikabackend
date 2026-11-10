# CharikaIA — AI assistant for company documents (multi-tenant SaaS)

**One line:** companies upload their contracts, policies and procedures; employees ask
questions in English, French or Arabic and get answers **with the exact page as proof**.

## What I built

| | |
|---|---|
| **Product** | Multi-tenant SaaS: organizations, roles (owner/admin/employee), invitations by email, document library with OCR, RAG assistant with citations and streamed answers, private conversations, notifications, plans & billing, activity log |
| **Backend** | Python 3.14, FastAPI (async), PostgreSQL 18 + pgvector, SQLAlchemy 2 + Alembic (20 tables, every change a reviewed migration), Celery + Redis workers, Tesseract OCR, SMTP outbox |
| **AI** | Retrieval-augmented generation built directly (no framework): bge-m3 multilingual embeddings, HNSW vector index, tenant filter in the same SQL query, relevance threshold tuned on measurements, citation validation, localized "not found", Qwen 2.5 via Ollama behind a provider interface (cloud LLM = one class) |
| **Frontend** | Next.js 16 (App Router, Server Components/Actions) as a backend-for-frontend: tokens never reach the browser (httpOnly cookies), streaming upload with progress, SSE chat proxy |
| **Quality** | 600+ backend tests (real PostgreSQL), 50 end-to-end browser tests (Playwright, real email via Mailpit, real AI), permission matrix tests for every role × endpoint, load test, restore drill |
| **Security** | Argon2id, rotating refresh tokens with theft detection, account lockout, rate limiting (Redis), CSP & security headers, HMAC-signed idempotent webhooks, tenant isolation tests, audit log, data-retention jobs — see `security-review.md` |
| **Ops** | Docker images (non-root), production compose stack, GitHub Actions CI + manual OIDC deploy to AWS ECS, S3 storage, backups, runbooks — see `aws-architecture.md`, `deployment.md` |

## Architecture

```
Browser ──► Next.js (BFF, cookies) ──► FastAPI ──► PostgreSQL + pgvector
                                         │  └──► Redis ◄── Celery worker (extract, OCR, embed, email, billing)
                                         └──► Ollama / LLM provider          └──► S3 / local storage
```

## Engineering decisions worth discussing

1. **Shared database + `organization_id` everywhere**, enforced by one query helper and tested
   per feature; non-members get 404 (organizations can't be discovered).
2. **RAG without LangChain**: ~300 lines I fully understand and can test; measured retrieval
   (hit@3 7/7) before choosing thresholds; a cross-language passage at 0.49 similarity changed the
   threshold from 0.5 to 0.35 (documented with data).
3. **GPU of 4 GB**: an 8k context made Ollama swap models on every question (8.8 s to first
   word) → 4k context + keep-alive → 2.4 s.
4. **Outbox pattern for email**: requests never wait for SMTP; every email is tracked and retried.
5. **Provider-neutral billing**: checkout URL + HMAC webhooks; a local "dev provider" goes through
   the exact webhook code path, so the flow is demonstrable without a merchant account.
6. **Bugs found by tests, not users**: a login path that silently verified emails (would have
   defeated verification), a refresh-token race between two browser tabs, a 10 MB body truncation
   in the framework's proxy, a first-access race under load (found by the load test).

## Demo (5 minutes)

Setup: `python -m scripts.seed_demo --reset` → "Atlas Logistics (demo)", 3 accounts, 4 documents.

1. **Sign in as Sana (owner)** → organization overview: role, team, setup checklist.
2. **Documents**: 4 files (EN handbook, EN security policy, FR expenses policy, PDF contract) all
   *Ready*; open the contract → extracted text page by page.
3. **Assistant**: "What is the late delivery penalty with MedTrans?" → streamed answer
   "0.5 % per day, capped at 10 %" with **[1]** → click → page 2 of the PDF.
4. Follow-up: "And how long is the notice period?" (uses the conversation) → 60 days.
5. **Cross-language**: "Quel est le plafond pour un repas d'affaires ?" → 40 TND, cited from the
   French document; then ask the same in English.
6. **Honesty**: "What is our parental leave policy?" → "not found in your documents" (no guessing).
7. **Team**: invite someone as employee → the email arrives in Mailpit → accept from the dashboard.
8. **Sign in as Leila (employee)**: no Billing/Activity tabs, can't delete others' documents.
9. **Billing (Sana)**: usage meters → upgrade to Pro → test checkout → invoice; **Activity** shows
   every action with who/when.
10. Close on the architecture slide + test numbers.

## Status

Feature-complete and verified locally; deployment to AWS prepared (images, CI/CD, runbooks)
and waiting for the production account and domain.
