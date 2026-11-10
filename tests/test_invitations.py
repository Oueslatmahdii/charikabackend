"""Phase 4 — Invitations."""

import logging
import re
import uuid
from datetime import timedelta

import pytest
from sqlalchemy import select, update

from app.db.mixins import utcnow
from app.models import Invitation, Membership
from tests.helpers import ORGS, bearer, create_org, login

PUBLIC = "/api/v1/invitations"


def inv_url(team, suffix: str = "") -> str:
    return f"{ORGS}/{team.id}/invitations{suffix}"


def token_from(email_message) -> str:
    match = re.search(r"token=([A-Za-z0-9_-]+)", email_message.body)
    assert match, email_message.body
    return match.group(1)


async def invite(client, team, email="new@example.com", role="employee", who="owner"):
    response = await client.post(
        inv_url(team), headers=team.headers[who], json={"email": email, "role": role}
    )
    assert response.status_code == 201, response.text
    return response.json()


async def expire(db_session, invitation_id) -> None:
    await db_session.execute(
        update(Invitation)
        .where(Invitation.id == uuid.UUID(invitation_id))
        .values(expires_at=utcnow() - timedelta(seconds=1))
    )
    await db_session.commit()


@pytest.fixture
async def invitee(make_user, headers_for):
    """An account for new@example.com (the default invited email)."""
    user = await make_user(email="new@example.com", full_name="Nora New")
    return user, await headers_for(user)


# --- Create ---------------------------------------------------------------------------------


async def test_owner_invites_and_an_email_is_sent(client, team, email_outbox):
    response = await client.post(
        inv_url(team), headers=team.headers["owner"], json={"email": "New@Example.com", "role": "admin"}
    )

    assert response.status_code == 201
    body = response.json()
    assert body["email"] == "new@example.com"
    assert body["role"] == "admin"
    assert body["status"] == "pending"
    assert body["invited_by_id"] == str(team.users["owner"].id)
    assert "token" not in body and "token_hash" not in body

    assert len(email_outbox) == 1
    message = email_outbox[0]
    assert message.to == "new@example.com"
    assert "Acme" in message.subject
    assert "/invitations/accept?token=" in message.body


async def test_default_role_is_employee(client, team, email_outbox):
    assert (await invite(client, team, role="employee"))["role"] == "employee"
    response = await client.post(inv_url(team), headers=team.headers["owner"], json={"email": "x@example.com"})
    assert response.json()["role"] == "employee"


@pytest.mark.parametrize(
    ("who", "role", "expected"),
    [
        ("owner", "owner", 201),
        ("owner", "admin", 201),
        ("admin", "employee", 201),
        ("admin", "admin", 403),  # admins can't create peers...
        ("admin", "owner", 403),  # ...or superiors
        ("employee", "employee", 403),
        ("outsider", "employee", 404),
    ],
)
async def test_who_can_invite_which_role(client, team, email_outbox, who, role, expected):
    response = await client.post(
        inv_url(team), headers=team.headers[who], json={"email": "new@example.com", "role": role}
    )

    assert response.status_code == expected


async def test_cannot_invite_an_existing_member(client, team, email_outbox):
    response = await client.post(
        inv_url(team), headers=team.headers["owner"], json={"email": "employee@example.com"}
    )

    assert response.status_code == 409
    assert response.json()["error"]["code"] == "already_member"
    assert email_outbox == []


async def test_cannot_invite_the_same_email_twice(client, team, email_outbox):
    await invite(client, team)

    response = await client.post(inv_url(team), headers=team.headers["admin"], json={"email": "NEW@example.com"})

    assert response.status_code == 409
    assert response.json()["error"]["code"] == "invitation_pending"


async def test_an_expired_invitation_can_be_replaced(client, team, email_outbox, db_session):
    first = await invite(client, team)
    await expire(db_session, first["id"])

    second = await invite(client, team)

    assert second["id"] != first["id"]
    old = await db_session.get(Invitation, uuid.UUID(first["id"]))
    assert old.status == "expired"


@pytest.mark.parametrize("payload", [{"email": "not-an-email"}, {"email": "a@b.co", "role": "boss"}, {"email": "a@b.co", "token": "x"}])
async def test_invalid_invitation_rejected(client, team, payload):
    response = await client.post(inv_url(team), headers=team.headers["owner"], json=payload)

    assert response.status_code == 422


# --- List / revoke / resend -------------------------------------------------------------------


async def test_list_invitations_with_status_filter(client, team, email_outbox, db_session):
    a = await invite(client, team, email="a@example.com")
    b = await invite(client, team, email="b@example.com")
    await expire(db_session, b["id"])

    all_ = (await client.get(inv_url(team), headers=team.headers["admin"])).json()
    pending = (await client.get(inv_url(team, "?status=pending"), headers=team.headers["owner"])).json()
    expired = (await client.get(inv_url(team, "?status=expired"), headers=team.headers["owner"])).json()

    assert all_["total"] == 2
    assert {i["email"]: i["status"] for i in all_["items"]} == {
        "a@example.com": "pending",
        "b@example.com": "expired",  # effective status
    }
    assert [i["id"] for i in pending["items"]] == [a["id"]]
    assert [i["id"] for i in expired["items"]] == [b["id"]]


async def test_employee_cannot_see_invitations(client, team):
    assert (await client.get(inv_url(team), headers=team.headers["employee"])).status_code == 403


async def test_revoke_invitation(client, team, email_outbox, invitee):
    invitation = await invite(client, team)
    token = token_from(email_outbox[0])

    assert (await client.delete(inv_url(team, f"/{invitation['id']}"), headers=team.headers["admin"])).status_code == 204
    again = await client.delete(inv_url(team, f"/{invitation['id']}"), headers=team.headers["admin"])
    accept = await client.post(f"{PUBLIC}/accept", headers=invitee[1], json={"token": token})

    assert again.status_code == 409
    assert accept.status_code == 409
    assert accept.json()["error"]["code"] == "invitation_not_pending"


async def test_admin_cannot_revoke_an_owner_invitation(client, team, email_outbox):
    invitation = await invite(client, team, role="owner")

    response = await client.delete(inv_url(team, f"/{invitation['id']}"), headers=team.headers["admin"])

    assert response.status_code == 403


async def test_resend_replaces_the_link_and_extends_expiry(client, team, email_outbox, db_session, invitee):
    invitation = await invite(client, team)
    old_token = token_from(email_outbox[0])
    await expire(db_session, invitation["id"])

    response = await client.post(inv_url(team, f"/{invitation['id']}/resend"), headers=team.headers["owner"])

    assert response.status_code == 200
    assert response.json()["status"] == "pending"
    new_token = token_from(email_outbox[1])
    assert new_token != old_token
    assert (await client.post(f"{PUBLIC}/preview", json={"token": old_token})).status_code == 404
    accept = await client.post(f"{PUBLIC}/accept", headers=invitee[1], json={"token": new_token})
    assert accept.status_code == 200


async def test_invitations_are_isolated_between_organizations(client, team, email_outbox):
    invitation = await invite(client, team)
    other = await create_org(client, team.headers["outsider"], "Other")
    other_url = f"{ORGS}/{other['id']}/invitations"

    # The outsider owns "Other" but can't reach Acme's invitation through it...
    assert (await client.delete(f"{other_url}/{invitation['id']}", headers=team.headers["outsider"])).status_code == 404
    assert (await client.get(other_url, headers=team.headers["outsider"])).json()["total"] == 0
    # ...nor through Acme's URL.
    assert (await client.get(inv_url(team), headers=team.headers["outsider"])).status_code == 404


# --- Preview / accept / decline ------------------------------------------------------------


async def test_preview_without_signing_in(client, team, email_outbox):
    await invite(client, team, role="admin")

    response = await client.post(f"{PUBLIC}/preview", json={"token": token_from(email_outbox[0])})

    assert response.status_code == 200
    body = response.json()
    assert body["organization_name"] == "Acme"
    assert body["organization_id"] == team.id
    assert body["email"] == "new@example.com"
    assert body["role"] == "admin"
    assert body["status"] == "pending"
    assert body["invited_by_name"] == "Owner"


@pytest.mark.parametrize("token", ["nope", "x" * 200])
async def test_unknown_token_is_404(client, token):
    response = await client.post(f"{PUBLIC}/preview", json={"token": token})

    assert response.status_code == 404
    assert response.json()["error"]["code"] == "invalid_invitation"


async def test_accept_creates_the_membership(client, team, email_outbox, invitee, db_session):
    await invite(client, team, role="admin")
    user, headers = invitee

    response = await client.post(f"{PUBLIC}/accept", headers=headers, json={"token": token_from(email_outbox[0])})

    assert response.status_code == 200
    body = response.json()
    assert body["id"] == team.id
    assert body["role"] == "admin"
    assert "invitations:manage" in body["permissions"]
    assert (await client.get(f"{ORGS}/{team.id}", headers=headers)).status_code == 200
    listed = (await client.get(f"{ORGS}/{team.id}/members", headers=team.headers["owner"])).json()
    assert "new@example.com" in [m["email"] for m in listed["items"]]
    invitation = await db_session.scalar(select(Invitation).where(Invitation.email == "new@example.com"))
    assert invitation.status == "accepted"
    assert invitation.responded_at is not None


async def test_an_invitation_works_only_once(client, team, email_outbox, invitee):
    await invite(client, team)
    token = token_from(email_outbox[0])
    await client.post(f"{PUBLIC}/accept", headers=invitee[1], json={"token": token})

    again = await client.post(f"{PUBLIC}/accept", headers=invitee[1], json={"token": token})

    assert again.status_code == 409


async def test_accept_requires_the_invited_account(client, team, email_outbox):
    await invite(client, team)

    response = await client.post(
        f"{PUBLIC}/accept", headers=team.headers["outsider"], json={"token": token_from(email_outbox[0])}
    )

    assert response.status_code == 403
    assert response.json()["error"]["code"] == "invitation_email_mismatch"
    assert (await client.get(f"{ORGS}/{team.id}", headers=team.headers["outsider"])).status_code == 404


async def test_accept_requires_signing_in(client, team, email_outbox):
    await invite(client, team)

    response = await client.post(f"{PUBLIC}/accept", json={"token": token_from(email_outbox[0])})

    assert response.status_code == 401


async def test_expired_invitation_cannot_be_accepted(client, team, email_outbox, invitee, db_session):
    invitation = await invite(client, team)
    await expire(db_session, invitation["id"])

    response = await client.post(f"{PUBLIC}/accept", headers=invitee[1], json={"token": token_from(email_outbox[0])})

    assert response.status_code == 410
    assert response.json()["error"]["code"] == "invitation_expired"
    row = await db_session.get(Invitation, uuid.UUID(invitation["id"]))
    assert row.status == "expired"


async def test_decline(client, team, email_outbox, invitee):
    await invite(client, team)
    token = token_from(email_outbox[0])

    response = await client.post(f"{PUBLIC}/decline", headers=invitee[1], json={"token": token})
    accept = await client.post(f"{PUBLIC}/accept", headers=invitee[1], json={"token": token})

    assert response.status_code == 204
    assert accept.status_code == 409
    listed = (await client.get(inv_url(team), headers=team.headers["owner"])).json()
    assert listed["items"][0]["status"] == "declined"


async def test_decline_requires_the_invited_account(client, team, email_outbox):
    await invite(client, team)

    response = await client.post(
        f"{PUBLIC}/decline", headers=team.headers["outsider"], json={"token": token_from(email_outbox[0])}
    )

    assert response.status_code == 403


async def test_invitation_to_a_deleted_organization_is_invalid(client, team, email_outbox, invitee):
    await invite(client, team)
    await client.delete(f"{ORGS}/{team.id}", headers=team.headers["owner"])

    response = await client.post(f"{PUBLIC}/accept", headers=invitee[1], json={"token": token_from(email_outbox[0])})

    assert response.status_code == 404


async def test_removed_member_can_be_invited_back(client, team, email_outbox):
    await client.delete(f"{ORGS}/{team.id}/members/{team.members['employee']}", headers=team.headers["owner"])
    await invite(client, team, email="employee@example.com")

    response = await client.post(
        f"{PUBLIC}/accept", headers=team.headers["employee"], json={"token": token_from(email_outbox[0])}
    )

    assert response.status_code == 200
    assert response.json()["role"] == "employee"


async def test_accept_when_already_member_is_refused(client, team, email_outbox, db_session, invitee, add_member):
    await invite(client, team)
    user, headers = invitee
    await add_member(team.id, user)  # joined another way in the meantime

    response = await client.post(f"{PUBLIC}/accept", headers=headers, json={"token": token_from(email_outbox[0])})

    assert response.status_code == 409
    assert response.json()["error"]["code"] == "already_member"
    count = len((await db_session.scalars(select(Membership).where(Membership.user_id == user.id))).all())
    assert count == 1


async def test_tokens_never_appear_in_logs(client, team, email_outbox, invitee, caplog):
    await invite(client, team)
    token = token_from(email_outbox[0])
    caplog.clear()
    caplog.set_level(logging.DEBUG)

    await client.post(f"{PUBLIC}/preview", json={"token": token})
    await client.post(f"{PUBLIC}/accept", headers=invitee[1], json={"token": token})

    assert token not in caplog.text


async def test_new_user_registers_then_accepts(client, team, email_outbox):
    """The usual flow: the invited person has no account yet."""
    await invite(client, team, email="fresh@example.com")
    token = token_from(email_outbox[0])
    assert (await client.post(f"{PUBLIC}/preview", json={"token": token})).json()["email"] == "fresh@example.com"

    await client.post(
        "/api/v1/auth/register",
        json={"email": "fresh@example.com", "password": "correct-horse-battery", "full_name": "Fresh"},
    )
    headers = bearer((await login(client, "fresh@example.com"))["access_token"])
    response = await client.post(f"{PUBLIC}/accept", headers=headers, json={"token": token})

    assert response.status_code == 200


# --- Inbox: /users/me/invitations (no link needed) --------------------------------------------

INBOX = "/api/v1/users/me/invitations"


async def test_inbox_shows_my_pending_invitations(client, team, email_outbox, invitee):
    await invite(client, team, role="admin")
    await invite(client, team, email="someone-else@example.com")

    response = await client.get(INBOX, headers=invitee[1])

    assert response.status_code == 200
    items = response.json()
    assert len(items) == 1  # only invitations for MY email
    assert items[0]["organization_name"] == "Acme"
    assert items[0]["role"] == "admin"
    assert items[0]["invited_by_name"] == "Owner"
    assert "token" not in items[0] and "email" not in items[0]


async def test_inbox_hides_expired_revoked_and_deleted(client, team, email_outbox, invitee, db_session):
    expired = await invite(client, team)
    await expire(db_session, expired["id"])
    other = await create_org(client, team.headers["outsider"], "Gone")
    await client.post(
        f"{ORGS}/{other['id']}/invitations", headers=team.headers["outsider"], json={"email": "new@example.com"}
    )
    await client.delete(f"{ORGS}/{other['id']}", headers=team.headers["outsider"])
    third = await create_org(client, team.headers["outsider"], "Revoked")
    revoked = (
        await client.post(
            f"{ORGS}/{third['id']}/invitations", headers=team.headers["outsider"], json={"email": "new@example.com"}
        )
    ).json()
    await client.delete(f"{ORGS}/{third['id']}/invitations/{revoked['id']}", headers=team.headers["outsider"])

    assert (await client.get(INBOX, headers=invitee[1])).json() == []


async def test_accept_from_inbox(client, team, email_outbox, invitee):
    invitation = await invite(client, team, role="admin")

    response = await client.post(f"{INBOX}/{invitation['id']}/accept", headers=invitee[1])

    assert response.status_code == 200
    assert response.json()["id"] == team.id
    assert response.json()["role"] == "admin"
    assert (await client.get(INBOX, headers=invitee[1])).json() == []
    # The emailed link no longer works either.
    again = await client.post(f"{PUBLIC}/accept", headers=invitee[1], json={"token": token_from(email_outbox[0])})
    assert again.status_code == 409


async def test_decline_from_inbox(client, team, email_outbox, invitee):
    invitation = await invite(client, team)

    response = await client.post(f"{INBOX}/{invitation['id']}/decline", headers=invitee[1])

    assert response.status_code == 204
    assert (await client.get(INBOX, headers=invitee[1])).json() == []
    assert (await client.get(f"{ORGS}/{team.id}", headers=invitee[1])).status_code == 404


async def test_cannot_accept_someone_elses_invitation_by_id(client, team, email_outbox):
    invitation = await invite(client, team)  # for new@example.com

    for action in ("accept", "decline"):
        response = await client.post(f"{INBOX}/{invitation['id']}/{action}", headers=team.headers["outsider"])
        assert response.status_code == 404, action
        assert response.json()["error"]["code"] == "invalid_invitation"


async def test_inbox_accept_of_an_expired_invitation(client, team, email_outbox, invitee, db_session):
    invitation = await invite(client, team)
    await expire(db_session, invitation["id"])

    response = await client.post(f"{INBOX}/{invitation['id']}/accept", headers=invitee[1])

    assert response.status_code == 410


async def test_inbox_requires_authentication(client):
    assert (await client.get(INBOX)).status_code == 401
