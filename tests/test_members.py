"""Phase 3 — Membership management (+ Phase 5 role changes):
/api/v1/organizations/{id}/members"""

import uuid

import pytest

from app.models import MembershipRole
from tests.helpers import ORGS, create_org


def members_url(team, membership_id=None) -> str:
    base = f"{ORGS}/{team.id}/members"
    return f"{base}/{membership_id}" if membership_id else base


async def can_read_org(client, team, who) -> bool:
    response = await client.get(f"{ORGS}/{team.id}", headers=team.headers[who])
    return response.status_code == 200


# --- List ---------------------------------------------------------------------------------


@pytest.mark.parametrize("who", ["owner", "admin", "employee"])
async def test_every_member_sees_the_team_owners_first(client, team, who):
    response = await client.get(members_url(team), headers=team.headers[who])

    assert response.status_code == 200
    body = response.json()
    assert body["total"] == 3
    assert [(m["email"], m["role"]) for m in body["items"]] == [
        ("owner@example.com", "owner"),
        ("admin@example.com", "admin"),
        ("employee@example.com", "employee"),
    ]
    first = body["items"][0]
    assert set(first) == {"id", "user_id", "email", "full_name", "role", "status", "joined_at"}
    assert first["id"] == str(team.members["owner"])


async def test_outsider_cannot_list_members(client, team):
    response = await client.get(members_url(team), headers=team.headers["outsider"])

    assert response.status_code == 404


async def test_members_list_is_paginated(client, team):
    body = (await client.get(f"{members_url(team)}?limit=1&offset=1", headers=team.headers["owner"])).json()

    assert [m["role"] for m in body["items"]] == ["admin"]
    assert body["total"] == 3


async def test_members_list_requires_authentication(client, team):
    assert (await client.get(members_url(team))).status_code == 401


# --- Remove -------------------------------------------------------------------------------


@pytest.mark.parametrize(("actor", "target"), [("owner", "admin"), ("owner", "employee"), ("admin", "employee")])
async def test_remove_member_within_hierarchy(client, team, actor, target):
    response = await client.delete(members_url(team, team.members[target]), headers=team.headers[actor])

    assert response.status_code == 204
    # The removed member loses access at once (next request).
    assert not await can_read_org(client, team, target)
    body = (await client.get(members_url(team), headers=team.headers["owner"])).json()
    assert body["total"] == 2


@pytest.mark.parametrize(
    ("actor", "target"),
    [("admin", "owner"), ("employee", "employee_other"), ("employee", "admin"), ("employee", "owner")],
)
async def test_remove_member_outside_hierarchy_is_forbidden(
    client, team, make_user, add_member, actor, target
):
    if target == "employee_other":
        other = await make_user(email="other@example.com")
        target_id = (await add_member(team.id, other, MembershipRole.EMPLOYEE)).id
    else:
        target_id = team.members[target]

    response = await client.delete(members_url(team, target_id), headers=team.headers[actor])

    assert response.status_code == 403
    assert response.json()["error"]["code"] == "permission_denied"


async def test_admin_cannot_remove_another_admin(client, team, make_user, add_member):
    other_admin = await make_user(email="admin2@example.com")
    membership = await add_member(team.id, other_admin, MembershipRole.ADMIN)

    response = await client.delete(members_url(team, membership.id), headers=team.headers["admin"])

    assert response.status_code == 403


async def test_cannot_remove_yourself(client, team):
    response = await client.delete(members_url(team, team.members["admin"]), headers=team.headers["admin"])

    assert response.status_code == 400
    assert response.json()["error"]["code"] == "cannot_modify_self"


async def test_remove_unknown_member_is_404(client, team):
    response = await client.delete(members_url(team, uuid.uuid4()), headers=team.headers["owner"])

    assert response.status_code == 404


async def test_membership_of_another_organization_is_not_found(client, team):
    # The outsider owns another organization; its owner membership id must not
    # be reachable through Acme's URL.
    await create_org(client, team.headers["outsider"], "Other")
    other_members = (await client.get(f"{ORGS}", headers=team.headers["outsider"])).json()
    other_id = other_members["items"][0]["id"]
    other_owner = (await client.get(f"{ORGS}/{other_id}/members", headers=team.headers["outsider"])).json()
    foreign_membership = other_owner["items"][0]["id"]

    for method in ("DELETE", "PATCH"):
        response = await client.request(
            method,
            members_url(team, foreign_membership),
            headers=team.headers["owner"],
            **({"json": {"status": "suspended"}} if method == "PATCH" else {}),
        )
        assert response.status_code == 404, method
    assert await can_read_org(client, team, "outsider") is False  # still not in Acme


async def test_an_owner_can_remove_another_owner(client, team, make_user, add_member):
    second = await make_user(email="owner2@example.com")
    membership = await add_member(team.id, second, MembershipRole.OWNER)

    response = await client.delete(members_url(team, membership.id), headers=team.headers["owner"])

    assert response.status_code == 204


# --- Leave ----------------------------------------------------------------------------------


@pytest.mark.parametrize("who", ["admin", "employee"])
async def test_member_can_leave(client, team, who):
    response = await client.delete(members_url(team, "me"), headers=team.headers[who])

    assert response.status_code == 204
    assert not await can_read_org(client, team, who)


async def test_last_owner_cannot_leave(client, team):
    response = await client.delete(members_url(team, "me"), headers=team.headers["owner"])

    assert response.status_code == 409
    assert response.json()["error"]["code"] == "last_owner"
    assert await can_read_org(client, team, "owner")


async def test_owner_can_leave_after_naming_another_owner(client, team):
    promote = await client.patch(
        members_url(team, team.members["admin"]), headers=team.headers["owner"], json={"role": "owner"}
    )
    assert promote.status_code == 200

    response = await client.delete(members_url(team, "me"), headers=team.headers["owner"])

    assert response.status_code == 204
    assert not await can_read_org(client, team, "owner")
    assert (await client.get(f"{ORGS}/{team.id}", headers=team.headers["admin"])).json()["role"] == "owner"


async def test_outsider_cannot_leave(client, team):
    response = await client.delete(members_url(team, "me"), headers=team.headers["outsider"])

    assert response.status_code == 404


# --- Suspend / reactivate --------------------------------------------------------------------


async def test_suspend_then_reactivate(client, team):
    url = members_url(team, team.members["employee"])

    suspended = await client.patch(url, headers=team.headers["admin"], json={"status": "suspended"})
    assert suspended.status_code == 200
    assert suspended.json()["status"] == "suspended"
    assert not await can_read_org(client, team, "employee")
    # Still listed (so admins can reactivate them).
    listed = (await client.get(members_url(team), headers=team.headers["owner"])).json()["items"]
    assert {m["email"]: m["status"] for m in listed}["employee@example.com"] == "suspended"

    reactivated = await client.patch(url, headers=team.headers["admin"], json={"status": "active"})
    assert reactivated.json()["status"] == "active"
    assert await can_read_org(client, team, "employee")


async def test_admin_cannot_suspend_owner(client, team):
    response = await client.patch(
        members_url(team, team.members["owner"]), headers=team.headers["admin"], json={"status": "suspended"}
    )

    assert response.status_code == 403


async def test_employee_cannot_suspend(client, team):
    response = await client.patch(
        members_url(team, team.members["employee"]), headers=team.headers["employee"], json={"status": "suspended"}
    )

    assert response.status_code == 403


async def test_cannot_suspend_yourself(client, team):
    response = await client.patch(
        members_url(team, team.members["owner"]), headers=team.headers["owner"], json={"status": "suspended"}
    )

    assert response.status_code == 400


async def test_suspended_owner_does_not_count_as_an_owner(client, team, make_user, add_member):
    """Owner B is suspended: owner A is the only ACTIVE owner and must stay one."""
    second = await make_user(email="owner2@example.com")
    b = await add_member(team.id, second, MembershipRole.OWNER)
    suspend = await client.patch(
        members_url(team, b.id), headers=team.headers["owner"], json={"status": "suspended"}
    )
    assert suspend.status_code == 200

    response = await client.delete(members_url(team, "me"), headers=team.headers["owner"])

    assert response.status_code == 409
    assert response.json()["error"]["code"] == "last_owner"


# --- Role changes (Phase 5) ------------------------------------------------------------------


async def test_owner_changes_roles(client, team):
    url = members_url(team, team.members["employee"])

    response = await client.patch(url, headers=team.headers["owner"], json={"role": "admin"})

    assert response.status_code == 200
    assert response.json()["role"] == "admin"
    org = (await client.get(f"{ORGS}/{team.id}", headers=team.headers["employee"])).json()
    assert org["role"] == "admin"
    assert "members:manage" in org["permissions"]


@pytest.mark.parametrize("who", ["admin", "employee"])
async def test_only_owners_change_roles(client, team, who):
    response = await client.patch(
        members_url(team, team.members["employee"]), headers=team.headers[who], json={"role": "admin"}
    )

    assert response.status_code == 403


async def test_owner_cannot_change_own_role(client, team):
    response = await client.patch(
        members_url(team, team.members["owner"]), headers=team.headers["owner"], json={"role": "admin"}
    )

    assert response.status_code == 400
    assert response.json()["error"]["code"] == "cannot_modify_self"


async def test_owner_can_demote_another_owner(client, team, make_user, add_member):
    second = await make_user(email="owner2@example.com")
    membership = await add_member(team.id, second, MembershipRole.OWNER)

    response = await client.patch(
        members_url(team, membership.id), headers=team.headers["owner"], json={"role": "employee"}
    )

    assert response.status_code == 200
    assert response.json()["role"] == "employee"


async def test_demoting_owners_never_leaves_the_organization_without_one(
    client, team, make_user, add_member, headers_for
):
    """Two owners: A demotes B (OK). B — now an employee — can't demote A back."""
    second = await make_user(email="owner2@example.com")
    b = await add_member(team.id, second, MembershipRole.OWNER)
    b_headers = await headers_for(second)

    assert (
        await client.patch(members_url(team, b.id), headers=team.headers["owner"], json={"role": "admin"})
    ).status_code == 200
    response = await client.patch(
        members_url(team, team.members["owner"]), headers=b_headers, json={"role": "admin"}
    )

    assert response.status_code == 403
    owners = [
        m
        for m in (await client.get(members_url(team), headers=team.headers["owner"])).json()["items"]
        if m["role"] == "owner"
    ]
    assert len(owners) == 1


@pytest.mark.parametrize("payload", [{"role": "superuser"}, {"status": "invited"}, {"user_id": str(uuid.uuid4())}])
async def test_invalid_member_update_rejected(client, team, payload):
    response = await client.patch(
        members_url(team, team.members["employee"]), headers=team.headers["owner"], json=payload
    )

    assert response.status_code == 422


async def test_empty_update_changes_nothing(client, team):
    response = await client.patch(
        members_url(team, team.members["employee"]), headers=team.headers["owner"], json={}
    )

    assert response.status_code == 200
    assert response.json()["role"] == "employee"
    assert response.json()["status"] == "active"


async def test_deleted_organization_hides_its_members(client, team):
    await client.delete(f"{ORGS}/{team.id}", headers=team.headers["owner"])

    for who in ("owner", "admin", "employee"):
        assert (await client.get(members_url(team), headers=team.headers[who])).status_code == 404
