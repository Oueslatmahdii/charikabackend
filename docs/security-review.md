# Security review (Phase 14)

Date: 2026-11-10 · Scope: backend (FastAPI), frontend (Next.js BFF), worker, local Docker stack.
Method: code review against the OWASP Top 10 / ASVS level 1 checklist + the automated
test suite (608 backend tests, 50 e2e) + live checks on the running stack.

## Summary

| Area | Status | Evidence |
|---|---|---|
| Authentication | ✅ | Argon2id; JWT 15 min (algorithm pinned, type checked); rotating refresh tokens with theft detection; lockout after 5 failures; uniform errors + dummy hash timing; tokens only in httpOnly cookies (BFF). `test_security.py`, `test_auth_*.py`, e2e `auth.spec.ts` |
| Authorization | ✅ | RBAC permission table + role hierarchy in one file; every org route uses `OrgPermission(...)`; non-members get 404. Full role × endpoint matrix: `test_permissions.py` |
| Tenant isolation | ✅ | `organization_id` on every tenant table; vector search filters the tenant in the same SQL query; cross-organization tests per feature (documents, chunks, conversations, billing, audit) |
| File uploads | ✅ | type decided by content (magic bytes, DOCX zip structure, UTF-8 text), 25 MB limit enforced while streaming (middleware), random storage keys (no user file names on disk), downloads with `Content-Disposition: attachment` + `nosniff`; plan storage quota |
| Input validation | ✅ | Pydantic models with `extra="forbid"`, length limits on every string, enums for roles/statuses, path ids are UUIDs; validation errors never echo values |
| SQL injection | ✅ | SQLAlchemy expressions everywhere (bound parameters). The only raw SQL strings are constants (`SELECT 1`, `SET LOCAL hnsw...`, a partial-index predicate) — reviewed with `grep` |
| Rate limiting | ✅ new | Redis fixed windows: login 20/min/IP, register 10/10 min/IP, forgot-password 5/15 min/IP, invitation tokens 30/10 min/IP, questions 30/min/user, uploads 60/10 min/user, invitations 50/h/user, organizations 20/h/user, webhook 300/min. Fails open if Redis is down (logged). `test_hardening.py` + live check (21st login → 429) |
| CORS | ✅ new | No CORS headers by default: browsers never call the API (BFF). `CORS_ORIGINS` exists for a future mobile/SPA client |
| HTTP headers | ✅ new | API: CSP `default-src 'none'`, `nosniff`, `X-Frame-Options: DENY`, `Referrer-Policy: no-referrer`, `Cache-Control: no-store`, HSTS in production. Frontend: same-origin CSP, frame-ancestors none, no `X-Powered-By`, HSTS in production |
| Secrets | ✅ | All secrets from environment (`SecretStr`, masked in logs); `.env` git-ignored; production refuses the console email backend; Flower behind basic auth; no secret in the frontend bundle (`server-only`) |
| Webhooks | ✅ | HMAC-SHA256 + timestamp (5 min replay window), constant-time compare, idempotent event ids |
| Audit | ✅ new | `audit_logs` for organization, member, invitation, document and billing actions (actor, IP, details); owner-only view; kept 1 year |
| Data retention | ✅ new | daily `maintenance.cleanup` (tokens, read notifications, email records, audit, usage, soft-deleted organizations erased with their files after 30 days) |
| Prompt injection (AI) | ⚠ mitigated | system prompt tells the model to ignore instructions inside documents; answers only cite the user's own organization; the model has no tools / no write access. Cannot be fully eliminated with LLMs — impact limited to a wrong answer to the same organization |
| Dependencies | ⚠ to automate | versions pinned in `requirements.txt` / `package-lock.json`; add `pip-audit` + `npm audit` + Dependabot in CI (Phase 15) |

## Findings fixed during this phase

1. **Race condition on first billing access (500 under load).** Two requests creating the
   organization's Free subscription at the same moment: the loser rolled back the whole
   session, which expired the already-loaded membership → crash. Found by the load test
   (3 errors / 2,000 requests). Fixed with `INSERT … ON CONFLICT DO NOTHING` (no rollback);
   same for webhook event de-duplication. Load test after the fix: 0 errors.
2. **Per-IP limits behind the BFF.** All API calls come from the Next.js server, so per-IP
   limits would have been shared by every user. The frontend now forwards `X-Forwarded-For`;
   uvicorn only trusts it from `--forwarded-allow-ips` (127.0.0.1 locally, the frontend's
   private address in production).

## Accepted risks / follow-ups

- Access tokens stay valid up to 15 minutes after logout (suspension is checked on every request).
- CSP allows inline scripts (Next.js hydration); a nonce-based CSP would make every page dynamic.
- A real payment provider's checkout domain must be added to the frontend CSP `form-action`.
- Account deletion / data export for users (GDPR-style requests) is a manual procedure for now.
- Malware scanning of uploads (e.g. ClamAV / S3 + GuardDuty Malware Protection) recommended before
  allowing arbitrary customers.
