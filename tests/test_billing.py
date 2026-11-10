"""Billing (Phase 13): plans, limits, dev checkout, webhooks, renewals."""

import uuid
from datetime import timedelta
from urllib.parse import parse_qs, urlparse

import pytest
from sqlalchemy import select

from app.ai.embeddings import get_embedding_provider
from app.ai.llm import get_llm_provider
from app.core.plans import PLANS, PlanId
from app.db.mixins import utcnow
from app.models import Document
from app.models.billing import Invoice, Subscription, UsageEvent
from app.services import billing
from app.services.storage import LocalFileStorage, get_file_storage
from tests import files
from tests.helpers import ORGS

WEBHOOK = "/api/v1/billing/webhook"
DEV = "/api/v1/billing/dev"


class NoLLM:
    model = "none"

    async def generate(self, messages, **kwargs):  # pragma: no cover - must not be called
        raise AssertionError("the LLM must not be called")

    async def stream(self, messages, **kwargs):  # pragma: no cover
        raise AssertionError("the LLM must not be called")
        yield ""


@pytest.fixture
def ai(app, tmp_path):
    local = LocalFileStorage(tmp_path / "storage")
    app.dependency_overrides[get_file_storage] = lambda: local
    app.dependency_overrides[get_embedding_provider] = lambda: files.FakeEmbedder()
    app.dependency_overrides[get_llm_provider] = lambda: NoLLM()


def url(team, path=""):
    return f"{ORGS}/{team.id}/billing{path}"


async def overview(client, team, who="owner"):
    response = await client.get(url(team), headers=team.headers[who])
    assert response.status_code == 200, response.text
    return response.json()


async def checkout_session(client, team, plan="pro") -> str:
    response = await client.post(url(team, "/checkout"), headers=team.headers["owner"], json={"plan": plan})
    assert response.status_code == 200, response.text
    checkout_url = response.json()["checkout_url"]
    assert urlparse(checkout_url).path == "/billing/checkout"
    return parse_qs(urlparse(checkout_url).query)["session"][0]


async def pay(client, team, plan="pro", outcome="paid") -> dict:
    session = await checkout_session(client, team, plan)
    response = await client.post(
        f"{DEV}/complete", headers=team.headers["owner"], json={"session": session, "outcome": outcome}
    )
    assert response.status_code == 200, response.text
    return response.json()


async def subscription_of(db_session, team) -> Subscription:
    return await db_session.scalar(select(Subscription).where(Subscription.organization_id == uuid.UUID(team.id)))


# --- Overview --------------------------------------------------------------------------------


async def test_new_organization_is_on_the_free_plan(client, team):
    data = await overview(client, team)
    assert data["subscription"]["plan"]["id"] == "free"
    assert data["subscription"]["status"] == "active"
    assert data["usage"] == {"members": 3, "documents": 0, "storage_bytes": 0, "questions_this_month": 0}
    assert [p["id"] for p in data["plans"]] == ["free", "pro", "business"]
    assert data["invoices"] == []
    assert data["can_manage"] is True


async def test_admin_can_read_but_not_manage(client, team):
    data = await overview(client, team, "admin")
    assert data["can_manage"] is False
    for path in ("/checkout", "/cancel", "/resume"):
        response = await client.post(url(team, path), headers=team.headers["admin"], json={"plan": "pro"})
        assert response.status_code == 403, path


# --- Limits ----------------------------------------------------------------------------------


async def test_member_limit_counts_pending_invitations(client, team):
    limit = PLANS[PlanId.FREE].members  # 5; the team already has 3 members
    for i in range(limit - 3):
        response = await client.post(
            f"{ORGS}/{team.id}/invitations", headers=team.headers["owner"], json={"email": f"new{i}@example.com"}
        )
        assert response.status_code == 201, response.text
    response = await client.post(
        f"{ORGS}/{team.id}/invitations", headers=team.headers["owner"], json={"email": "onemore@example.com"}
    )
    assert response.status_code == 402
    error = response.json()["error"]
    assert error["code"] == "plan_limit_reached"
    assert error["details"] == {"resource": "members", "limit": limit, "used": limit, "plan": "free"}


def _document(team, size=10, n=0) -> Document:
    return Document(
        organization_id=uuid.UUID(team.id),
        title=f"doc {n}",
        original_filename=f"doc{n}.txt",
        file_type="txt",
        content_type="text/plain",
        size_bytes=size,
        sha256="0" * 64,
        storage_key=f"{team.id}/{uuid.uuid4()}",
    )


async def _upload(client, team):
    return await client.post(
        f"{ORGS}/{team.id}/documents",
        headers=team.headers["employee"],
        files={"file": ("notes.txt", b"Hello world, plain text.", "text/plain")},
    )


async def test_document_count_limit_blocks_uploads(client, db_session, team, ai):
    db_session.add_all([_document(team, n=i) for i in range(PLANS[PlanId.FREE].documents)])
    await db_session.flush()
    response = await _upload(client, team)
    assert response.status_code == 402
    assert response.json()["error"]["details"]["resource"] == "documents"


async def test_storage_limit_blocks_uploads(client, db_session, team, ai):
    db_session.add(_document(team, size=PLANS[PlanId.FREE].storage_mb * 1024 * 1024))
    await db_session.flush()
    response = await _upload(client, team)
    assert response.status_code == 402
    assert response.json()["error"]["details"]["resource"] == "storage"


async def test_upload_under_the_limit_works(client, team, ai):
    assert (await _upload(client, team)).status_code == 201
    assert (await overview(client, team))["usage"]["documents"] == 1


async def test_questions_are_counted_and_limited(client, db_session, team, ai):
    ask = f"{ORGS}/{team.id}/assistant/ask"
    response = await client.post(ask, headers=team.headers["employee"], json={"question": "What is the refund policy?"})
    assert response.status_code == 200, response.text
    assert (await overview(client, team))["usage"]["questions_this_month"] == 1

    limit = PLANS[PlanId.FREE].questions_per_month
    db_session.add_all(
        [UsageEvent(organization_id=uuid.UUID(team.id), kind="question") for _ in range(limit - 1)]
    )
    await db_session.flush()
    response = await client.post(ask, headers=team.headers["employee"], json={"question": "Another one?"})
    assert response.status_code == 402
    assert response.json()["error"]["details"]["resource"] == "questions"

    conversation = await client.post(
        f"{ORGS}/{team.id}/conversations", headers=team.headers["employee"], json={}
    )
    assert conversation.status_code == 201, conversation.text
    response = await client.post(
        f"{ORGS}/{team.id}/conversations/{conversation.json()['id']}/messages?stream=false",
        headers=team.headers["employee"],
        json={"content": "Hello?"},
    )
    assert response.status_code == 402


async def test_last_months_questions_do_not_count(client, db_session, team):
    old = utcnow().replace(day=1) - timedelta(days=1)
    db_session.add(UsageEvent(organization_id=uuid.UUID(team.id), kind="question", created_at=old))
    await db_session.flush()
    assert (await overview(client, team))["usage"]["questions_this_month"] == 0


async def test_paid_plan_raises_the_limits(client, team):
    await pay(client, team, "pro")
    for i in range(PLANS[PlanId.FREE].members):  # more than Free allows
        response = await client.post(
            f"{ORGS}/{team.id}/invitations", headers=team.headers["owner"], json={"email": f"pro{i}@example.com"}
        )
        assert response.status_code == 201, response.text


# --- Checkout (dev provider) -------------------------------------------------------------------


async def test_checkout_and_payment_upgrade_the_plan(client, team):
    session = await checkout_session(client, team, "business")
    response = await client.get(f"{DEV}/sessions/{session}", headers=team.headers["owner"])
    assert response.status_code == 200
    assert response.json()["plan"]["id"] == "business"
    assert response.json()["organization_name"] == "Acme"

    response = await client.post(
        f"{DEV}/complete", headers=team.headers["owner"], json={"session": session, "outcome": "paid"}
    )
    assert response.json() == {"result": "applied"}
    data = await overview(client, team)
    assert data["subscription"]["plan"]["id"] == "business"
    assert data["subscription"]["current_period_end"] is not None
    [invoice] = data["invoices"]
    assert invoice["status"] == "paid"
    assert invoice["amount_cents"] == PLANS[PlanId.BUSINESS].price_cents

    # Paying the same session twice (double click, retried webhook) is applied once.
    response = await client.post(
        f"{DEV}/complete", headers=team.headers["owner"], json={"session": session, "outcome": "paid"}
    )
    assert response.json() == {"result": "duplicate"}
    assert len((await overview(client, team))["invoices"]) == 1


async def test_checkout_session_is_for_owners_of_that_organization(client, team):
    session = await checkout_session(client, team)
    assert (await client.get(f"{DEV}/sessions/{session}", headers=team.headers["admin"])).status_code == 403
    assert (await client.get(f"{DEV}/sessions/{session}", headers=team.headers["outsider"])).status_code == 404


async def test_tampered_or_expired_session_is_rejected(client, team, monkeypatch):
    session = await checkout_session(client, team)
    encoded, signature = session.rsplit(".", 1)
    tampered = encoded[:-2] + ("AA" if encoded[-2:] != "AA" else "BB") + "." + signature
    response = await client.get(f"{DEV}/sessions/{tampered}", headers=team.headers["owner"])
    assert response.status_code == 400

    real_time = billing.time.time
    monkeypatch.setattr(billing.time, "time", lambda: real_time() + 7200)
    response = await client.get(f"{DEV}/sessions/{session}", headers=team.headers["owner"])
    assert response.status_code == 400
    assert "expired" in response.json()["error"]["message"]


async def test_cannot_checkout_free_or_current_plan(client, team):
    response = await client.post(url(team, "/checkout"), headers=team.headers["owner"], json={"plan": "free"})
    assert response.status_code == 400
    await pay(client, team, "pro")
    response = await client.post(url(team, "/checkout"), headers=team.headers["owner"], json={"plan": "pro"})
    assert response.status_code == 400
    assert response.json()["error"]["code"] == "billing_error"


# --- Webhooks ----------------------------------------------------------------------------------


def _event(team, kind="invoice.paid", plan="pro"):
    return {"id": f"evt_{uuid.uuid4().hex}", "type": kind, "organization_id": team.id, "plan": plan}


async def test_signed_webhook_is_applied_once(client, team):
    body, header = billing.sign_event(_event(team, "checkout.completed"))
    for expected in ("applied", "duplicate"):
        response = await client.post(WEBHOOK, content=body, headers={"X-Charika-Signature": header})
        assert response.status_code == 200
        assert response.json()["result"] == expected
    assert (await overview(client, team))["subscription"]["plan"]["id"] == "pro"


@pytest.mark.parametrize("case", ["missing", "wrong", "old", "modified"])
async def test_invalid_webhooks_are_rejected(client, team, case):
    event = _event(team, "checkout.completed")
    body, header = billing.sign_event(event)
    if case == "missing":
        header = None
    elif case == "wrong":
        header = header.split(",v1=")[0] + ",v1=" + "0" * 64
    elif case == "old":
        body, header = billing.sign_event(event, timestamp=int(billing.time.time()) - 3600)
    elif case == "modified":
        body = body.replace(b'"pro"', b'"business"')
    headers = {"X-Charika-Signature": header} if header else {}
    response = await client.post(WEBHOOK, content=body, headers=headers)
    assert response.status_code == 400
    assert response.json()["error"]["code"] == "invalid_webhook"
    assert (await overview(client, team))["subscription"]["plan"]["id"] == "free"


# --- Failed payments, cancellation, renewals ------------------------------------------------------


async def test_failed_payment_then_grace_period_then_downgrade(client, db_session, team):
    await pay(client, team, "pro")
    result = await pay(client, team, "business", outcome="failed")
    assert result == {"result": "applied"}
    data = await overview(client, team)
    assert data["subscription"]["status"] == "past_due"
    assert data["subscription"]["plan"]["id"] == "pro"  # still usable during the grace period
    assert data["subscription"]["grace_until"] is not None
    assert {i["status"] for i in data["invoices"]} == {"paid", "failed"}

    subscription = await subscription_of(db_session, team)
    assert await billing.run_renewals(db_session, now=subscription.grace_until - timedelta(hours=1)) == {
        "downgraded": 0, "renewed": 0,
    }
    assert await billing.run_renewals(db_session, now=subscription.grace_until + timedelta(seconds=1)) == {
        "downgraded": 1, "renewed": 0,
    }
    assert (await overview(client, team))["subscription"]["plan"]["id"] == "free"


async def test_payment_after_failure_reactivates(client, team):
    await pay(client, team, "pro")
    await pay(client, team, "business", outcome="failed")
    await pay(client, team, "business")
    data = await overview(client, team)
    assert data["subscription"]["status"] == "active"
    assert data["subscription"]["plan"]["id"] == "business"
    assert data["subscription"]["grace_until"] is None


async def test_cancel_keeps_the_plan_until_the_period_ends(client, db_session, team):
    assert (await client.post(url(team, "/cancel"), headers=team.headers["owner"])).status_code == 400  # free

    await pay(client, team, "pro")
    response = await client.post(url(team, "/cancel"), headers=team.headers["owner"])
    assert response.status_code == 200
    assert response.json()["cancel_at_period_end"] is True
    assert response.json()["plan"]["id"] == "pro"

    response = await client.post(url(team, "/resume"), headers=team.headers["owner"])
    assert response.json()["cancel_at_period_end"] is False
    assert (await client.post(url(team, "/resume"), headers=team.headers["owner"])).status_code == 400

    await client.post(url(team, "/cancel"), headers=team.headers["owner"])
    end = (await subscription_of(db_session, team)).current_period_end
    assert (await billing.run_renewals(db_session, now=end - timedelta(minutes=1)))["downgraded"] == 0
    assert (await billing.run_renewals(db_session, now=end + timedelta(seconds=1)))["downgraded"] == 1
    data = await overview(client, team)
    assert data["subscription"]["plan"]["id"] == "free"
    assert data["subscription"]["cancel_at_period_end"] is False


async def test_renewal_extends_the_period_and_adds_an_invoice(client, db_session, team):
    await pay(client, team, "pro")
    subscription = await subscription_of(db_session, team)
    end = subscription.current_period_end
    assert (await billing.run_renewals(db_session, now=end + timedelta(seconds=1)))["renewed"] == 1
    await db_session.refresh(subscription)
    assert subscription.current_period_start == end
    assert subscription.current_period_end == end + billing.PERIOD
    invoices = (await db_session.scalars(select(Invoice).where(Invoice.organization_id == subscription.organization_id))).all()
    assert len(invoices) == 2
    # Nothing else is due right after the renewal.
    assert await billing.run_renewals(db_session, now=end + timedelta(seconds=2)) == {"downgraded": 0, "renewed": 0}


async def test_downgrade_never_deletes_data(client, db_session, team, ai):
    await pay(client, team, "pro")
    db_session.add_all([_document(team, n=i) for i in range(PLANS[PlanId.FREE].documents + 5)])
    await db_session.flush()
    await client.post(url(team, "/cancel"), headers=team.headers["owner"])
    end = (await subscription_of(db_session, team)).current_period_end
    await billing.run_renewals(db_session, now=end + timedelta(seconds=1))
    data = await overview(client, team)
    assert data["usage"]["documents"] == PLANS[PlanId.FREE].documents + 5  # kept
    assert (await _upload(client, team)).status_code == 402  # but no new ones
