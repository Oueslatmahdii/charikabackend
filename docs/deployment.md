# Deployment and rollback (Phase 15)

## Images

| Image | Built from | Runs |
|---|---|---|
| `charika-backend` | `charikaIA/Dockerfile` (Python 3.14, Tesseract, non-root) | API (`uvicorn …`), worker (default CMD), migrations (`alembic upgrade head`) |
| `charika-frontend` | `charikaIAfront/Dockerfile` (Node 24, Next.js standalone, non-root) | `node server.js` on :3000 |

Configuration is **only** environment variables (`.env.prod.example` lists them). In production
the backend refuses to start with development defaults (webhook secret, http frontend URL,
console email, text logs) — see `Settings._production_safety`.

## Rehearsal on this PC (production build, local)

```powershell
copy .env.prod.example .env.prod        # then fill in / generate secrets
docker compose -f docker-compose.prod.yml --env-file .env.prod up -d --build
# → http://localhost:3100   (FRONTEND_PORT in .env.prod)
docker compose -f docker-compose.prod.yml --env-file .env.prod down      # stop (data kept)
docker compose -f docker-compose.prod.yml --env-file .env.prod down -v   # stop + delete rehearsal data
```

Project name `charika-prod`: it never touches the development containers or volumes.

## First deployment on AWS (one-time setup, owner's account)

1. **Account safety:** MFA on root, an admin IAM user/SSO, a **budget alarm**.
2. **Network:** VPC with 2 public + 2 private subnets (2 AZs), 1 NAT gateway, security groups
   as in `aws-architecture.md`.
3. **Data:** RDS PostgreSQL (private, encrypted, backups 7 days, `CREATE EXTENSION vector` is
   done by the migrations); ElastiCache; S3 bucket (Block Public Access, SSE, versioning).
4. **Secrets Manager:** `POSTGRES_PASSWORD`, `JWT_SECRET_KEY`, `BILLING_WEBHOOK_SECRET`,
   `SMTP_PASSWORD` (generate: `python -c "import secrets; print(secrets.token_urlsafe(48))"`).
5. **SES:** verify the domain (DKIM, SPF, DMARC), request production access.
6. **ECR:** repositories `charika-backend`, `charika-frontend`.
7. **ECS cluster (Fargate)** with task definitions using the `:production` tag:
   * `api`: command `uvicorn app.main:app --host 0.0.0.0 --port 8000 --workers 2 --proxy-headers --forwarded-allow-ips=*`,
     health check `/api/v1/health/ready`, task role with S3 access to the bucket only;
   * `worker`: default command, same role;
   * `migrate`: image tag `:migrate`, command `alembic upgrade head`;
   * `frontend`: env `API_URL=http://api.charika.internal:8000/api/v1` (Service Connect).
8. **ALB + ACM + Route 53:** HTTPS listener → frontend; rule `/api/v1/billing/webhook` → api;
   HTTP → HTTPS redirect. Optional WAF with AWS managed rules.
9. **GitHub:** OIDC identity provider + deploy role (trust: this repository, branch `main`),
   repository variables listed at the top of `.github/workflows/deploy.yml`.

## Every release

1. CI is green on both repositories (`ci.yml`): tests, migration check, audit, build.
2. Run the e2e suite locally against the release candidate (`npm run test:e2e` with the full stack).
3. Back up: RDS manual snapshot (`aws rds create-db-snapshot …`) — 1 minute, makes rollback of a
   bad migration trivial.
4. GitHub → Actions → **deploy** → Run workflow. It:
   builds + pushes `:<commit>` → pushes `:migrate` and runs migrations (stops if they fail; the
   old version keeps serving) → moves `:production` → rolls the services (ECS keeps old tasks
   until the new ones pass health checks).
5. Smoke test (5 minutes): sign in, open a document, ask a question, check
   `/api/v1/health/ready`, check CloudWatch for new errors.

### Migration rules (zero downtime)

The old code runs against the NEW schema for a few minutes during rollout, so every migration
must be **backward compatible**: add columns nullable or with defaults; rename/drop in two
releases (stop using → then drop). Never edit an applied migration.

## Rollback

| Situation | Action | Time |
|---|---|---|
| New version misbehaves, schema unchanged or additive | point `:production` back at the previous commit, force a new deployment (below) | ~5 min |
| ECS deployment fails health checks | nothing: the circuit breaker keeps/rolls back to the old tasks automatically | 0 |
| A migration broke data | stop api + worker (desired count 0) → restore the pre-release RDS snapshot (or point-in-time) to a new instance → switch the secret/host → redeploy the previous commit | 30–60 min |
| Lost/overwritten files | S3 versioning: restore the previous object version | minutes |

```bash
PREV=<previous commit sha>
for REPO in charika-backend charika-frontend; do
  MANIFEST=$(aws ecr batch-get-image --repository-name $REPO --image-ids imageTag=$PREV \
    --query 'images[0].imageManifest' --output text)
  aws ecr put-image --repository-name $REPO --image-tag production --image-manifest "$MANIFEST"
done
for S in api worker frontend; do aws ecs update-service --cluster charika --service $S --force-new-deployment; done
```

Down-migrations (`alembic downgrade -1`) exist for every revision but are a last resort on
production data: restoring the snapshot is safer.
