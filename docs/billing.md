# Billing (Phase 13)

## Plans (placeholders — a business decision)

| Plan | Price / month | Members* | Documents | Storage | AI questions / month |
|---|---|---|---|---|---|
| Free | €0 | 5 | 25 | 100 MB | 100 |
| Pro | €29 | 20 | 1,000 | 5 GB | 3,000 |
| Business | €99 | unlimited | unlimited | 50 GB | 20,000 |

\* members **plus pending invitations** — otherwise inviting 50 people and letting them accept later bypasses the limit.

Defined in one place: `app/core/plans.py`. Limits are checked on the **server**
when something is **added** (upload, invitation, question) → `402 plan_limit_reached`
with `details = {resource, limit, used, plan}`. Going down a plan never deletes
anything: it only blocks new additions until usage is back under the limit.

## Flow

```
owner ── POST /organizations/{id}/billing/checkout {plan} ──► checkout_url
      ── pays on the provider's page
provider ── POST /api/v1/billing/webhook (X-Charika-Signature: t=<ts>,v1=<hmac>) ──► subscription + invoice
worker (hourly, billing.renew) ── ends cancelled periods, downgrades unpaid ones, renews
```

* **Webhook security:** HMAC-SHA256 over `"<timestamp>.<body>"` with
  `BILLING_WEBHOOK_SECRET`; timestamps older than 5 minutes are refused
  (replay); each event id is stored in `billing_events` (unique) so a
  provider's retry is applied once.
* **Failed payment:** `past_due`, plan kept for `BILLING_GRACE_DAYS` (7), then
  automatic downgrade to Free. A later successful payment reactivates.
* **Cancellation:** `cancel_at_period_end` — the paid plan stays until the end
  of the paid period, then Free. "Resume" undoes it before that.

## The "dev" provider

Plays the payment provider locally so the full flow can be demonstrated
without an account: the checkout page is `/billing/checkout?session=…` in the
frontend (session = signed, 1-hour, base64 JSON), and its "Pay" / "Simulate a
failed payment" buttons produce a **signed event that goes through the same
`verify_webhook` + `handle_event` code** a real provider's webhook would.

## Real provider (at launch — needs the business's account)

| Market | Candidates | Notes |
|---|---|---|
| Tunisia (TND) | **Konnect**, Flouci, Paymee | Local cards + e-dinar; Stripe does not onboard Tunisian businesses (verify current status). |
| International (EUR/USD) | Stripe, Paddle, Lemon Squeezy | Paddle / Lemon Squeezy act as merchant of record (they handle VAT). |

Adding one = a class implementing "create checkout URL" + mapping its webhook
events to ours (`checkout.completed`, `invoice.paid`, `payment.failed`,
`subscription.canceled`), and `BILLING_PROVIDER=<name>`. Recurring charges are
then made by the provider (the dev provider simulates them in `run_renewals`).
