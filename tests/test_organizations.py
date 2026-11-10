"""2.3 — Organization operations: /api/v1/organizations"""

import uuid

import pytest
from sqlalchemy import select

from app.models import Membership, MembershipRole, MembershipStatus, Organization, User, UserStatus
from tests.helpers import ORGS, create_org

ADMIN, EMPLOYEE, OWNER = MembershipRole.ADMIN, MembershipRole.EMPLOYEE, MembershipRole.OWNER


def org_url(org_id) -> str:
    return f"{ORGS}/{org_id}"


def error_without_request_id(response) -> dict:
    return {k: v for k, v in response.json()["error"].items() if k != "request_id"}


@pytest.fixture
async def org(client, auth_headers) -> dict:
    """An organization owned by `user` (alice)."""
    return await create_org(client, auth_headers, "Acme")


@pytest.fixture
async def outsider(make_user) -> User:
    return await make_user(email="mallory@example.com")


# --- Create ---------------------------------------------------------------------------


async def test_create_organization(client, auth_headers, user, db_session):
    response = await client.post(ORGS, headers=auth_headers, json={"name": "  Acme Corp "})

    assert response.status_code == 201
    body = response.json()
    assert body["name"] == "Acme Corp"
    assert body["role"] == "owner"
    assert set(body) == {"id", "name", "role", "permissions", "created_at", "updated_at"}
    assert "org:delete" in body["permissions"]

    membership = await db_session.scalar(
        select(Membership).where(Membership.organization_id == uuid.UUID(body["id"]))
    )
    assert membership.user_id == user.id
    assert membership.role == "owner"
    assert membership.status == "active"


@pytest.mark.parametrize("payload", [{}, {"name": ""}, {"name": "   "}, {"name": "x" * 101}])
async def test_create_rejects_invalid_name(client, auth_headers, payload):
    response = await client.post(ORGS, headers=auth_headers, json=payload)

    assert response.status_code == 422
    assert response.json()["error"]["code"] == "validation_error"


@pytest.mark.parametrize(
    "extra", [{"id": str(uuid.uuid4())}, {"role": "employee"}, {"deleted_at": None}]
)
async def test_create_rejects_unknown_fields(client, auth_headers, extra):
    response = await client.post(ORGS, headers=auth_headers, json={"name": "Acme", **extra})

    assert response.status_code == 422


async def test_same_name_is_allowed_for_different_organizations(client, auth_headers):
    first = await create_org(client, auth_headers, "Acme")
    second = await create_org(client, auth_headers, "Acme")

    assert first["id"] != second["id"]


async def test_create_requires_authentication(client):
    response = await client.post(ORGS, json={"name": "Acme"})

    assert response.status_code == 401


# --- List -------------------------------------------------------------------------------


async def test_list_returns_only_my_organizations_sorted_by_name(
    client, auth_headers, user, outsider, headers_for, add_member
):
    await create_org(client, auth_headers, "Zeta")
    await create_org(client, auth_headers, "Alpha")
    theirs = await create_org(client, await headers_for(outsider), "Mallory Inc")
    await create_org(client, await headers_for(outsider), "Not Alice's")
    await add_member(theirs["id"], user, EMPLOYEE)

    body = (await client.get(ORGS, headers=auth_headers)).json()

    assert [(o["name"], o["role"]) for o in body["items"]] == [
        ("Alpha", "owner"),
        ("Mallory Inc", "employee"),
        ("Zeta", "owner"),
    ]
    assert body["total"] == 3


async def test_list_is_empty_for_a_new_user(client, auth_headers):
    body = (await client.get(ORGS, headers=auth_headers)).json()

    assert body == {"items": [], "total": 0, "limit": 20, "offset": 0}


async def test_list_is_paginated(client, auth_headers):
    for name in ["A", "B", "C"]:
        await create_org(client, auth_headers, name)

    body = (await client.get(f"{ORGS}?limit=2&offset=2", headers=auth_headers)).json()

    assert [o["name"] for o in body["items"]] == ["C"]
    assert body["total"] == 3


async def test_list_hides_deleted_organizations_and_suspended_memberships(
    client, auth_headers, user, outsider, headers_for, add_member
):
    kept = await create_org(client, auth_headers, "Kept")
    deleted = await create_org(client, auth_headers, "Deleted")
    await client.delete(org_url(deleted["id"]), headers=auth_headers)
    theirs = await create_org(client, await headers_for(outsider), "Suspended Here")
    await add_member(theirs["id"], user, EMPLOYEE, MembershipStatus.SUSPENDED)

    body = (await client.get(ORGS, headers=auth_headers)).json()

    assert [o["id"] for o in body["items"]] == [kept["id"]]
    assert body["total"] == 1


async def test_list_requires_authentication(client):
    assert (await client.get(ORGS)).status_code == 401


# --- Read --------------------------------------------------------------------------------


@pytest.mark.parametrize("role", [OWNER, ADMIN, EMPLOYEE])
async def test_every_member_can_read(client, org, outsider, headers_for, add_member, role):
    await add_member(org["id"], outsider, role)

    response = await client.get(org_url(org["id"]), headers=await headers_for(outsider))

    assert response.status_code == 200
    assert response.json()["name"] == "Acme"
    assert response.json()["role"] == role


async def test_non_member_gets_the_same_404_as_a_missing_organization(
    client, org, outsider, headers_for
):
    headers = await headers_for(outsider)

    existing = await client.get(org_url(org["id"]), headers=headers)
    missing = await client.get(org_url(uuid.uuid4()), headers=headers)

    assert existing.status_code == missing.status_code == 404
    assert error_without_request_id(existing) == error_without_request_id(missing) == {
        "code": "not_found",
        "message": "Organization not found.",
    }


async def test_suspended_member_cannot_read(client, org, outsider, headers_for, add_member):
    await add_member(org["id"], outsider, ADMIN, MembershipStatus.SUSPENDED)

    response = await client.get(org_url(org["id"]), headers=await headers_for(outsider))

    assert response.status_code == 404


async def test_invalid_organization_id_is_rejected(client, auth_headers):
    response = await client.get(org_url("not-a-uuid"), headers=auth_headers)

    assert response.status_code == 422


async def test_read_requires_authentication(client, org):
    assert (await client.get(org_url(org["id"]))).status_code == 401


# --- Update ----------------------------------------------------------------------------


@pytest.mark.parametrize("role", [OWNER, ADMIN])
async def test_owner_and_admin_can_rename(client, org, outsider, headers_for, add_member, role):
    await add_member(org["id"], outsider, role)
    headers = await headers_for(outsider)

    response = await client.patch(org_url(org["id"]), headers=headers, json={"name": " New Name "})

    assert response.status_code == 200
    assert response.json()["name"] == "New Name"
    assert (await client.get(org_url(org["id"]), headers=headers)).json()["name"] == "New Name"


async def test_employee_cannot_rename(client, org, outsider, headers_for, add_member, auth_headers):
    await add_member(org["id"], outsider, EMPLOYEE)

    response = await client.patch(
        org_url(org["id"]), headers=await headers_for(outsider), json={"name": "Hacked"}
    )

    assert response.status_code == 403
    assert response.json()["error"]["code"] == "permission_denied"
    assert (await client.get(org_url(org["id"]), headers=auth_headers)).json()["name"] == "Acme"


async def test_non_member_cannot_rename(client, org, outsider, headers_for):
    response = await client.patch(
        org_url(org["id"]), headers=await headers_for(outsider), json={"name": "Hacked"}
    )

    assert response.status_code == 404


async def test_empty_update_changes_nothing(client, org, auth_headers):
    response = await client.patch(org_url(org["id"]), headers=auth_headers, json={})

    assert response.status_code == 200
    assert response.json()["name"] == "Acme"


@pytest.mark.parametrize(
    "payload", [{"name": ""}, {"name": "x" * 101}, {"deleted_at": None}, {"role": "owner"}]
)
async def test_invalid_update_rejected(client, org, auth_headers, payload):
    response = await client.patch(org_url(org["id"]), headers=auth_headers, json=payload)

    assert response.status_code == 422


# --- Delete ------------------------------------------------------------------------------


async def test_owner_deletes_organization_for_everyone(
    client, org, auth_headers, outsider, headers_for, add_member, db_session
):
    await add_member(org["id"], outsider, ADMIN)
    admin_headers = await headers_for(outsider)

    response = await client.delete(org_url(org["id"]), headers=auth_headers)

    assert response.status_code == 204
    assert response.content == b""
    for headers in (auth_headers, admin_headers):
        assert (await client.get(org_url(org["id"]), headers=headers)).status_code == 404
        assert (await client.get(ORGS, headers=headers)).json()["total"] == 0
    # Soft delete: the row is still there, only marked.
    row = await db_session.get(Organization, uuid.UUID(org["id"]))
    assert row.deleted_at is not None


@pytest.mark.parametrize("role", [ADMIN, EMPLOYEE])
async def test_only_owner_can_delete(client, org, outsider, headers_for, add_member, role):
    await add_member(org["id"], outsider, role)

    response = await client.delete(org_url(org["id"]), headers=await headers_for(outsider))

    assert response.status_code == 403


async def test_non_member_cannot_delete(client, org, outsider, headers_for):
    response = await client.delete(org_url(org["id"]), headers=await headers_for(outsider))

    assert response.status_code == 404


async def test_deleted_organization_cannot_be_changed_or_deleted_again(client, org, auth_headers):
    await client.delete(org_url(org["id"]), headers=auth_headers)

    patch = await client.patch(org_url(org["id"]), headers=auth_headers, json={"name": "Back"})
    delete = await client.delete(org_url(org["id"]), headers=auth_headers)

    assert patch.status_code == delete.status_code == 404


# --- Tenant isolation ------------------------------------------------------------------


async def test_members_of_one_organization_cannot_touch_another(
    client, auth_headers, outsider, headers_for
):
    mine = await create_org(client, auth_headers, "Alice Org")
    theirs = await create_org(client, await headers_for(outsider), "Mallory Org")

    for method, kwargs in [("GET", {}), ("PATCH", {"json": {"name": "x"}}), ("DELETE", {})]:
        response = await client.request(method, org_url(theirs["id"]), headers=auth_headers, **kwargs)
        assert response.status_code == 404, method
    # Being an owner of ANOTHER organization gives no rights here.
    assert (await client.get(org_url(mine["id"]), headers=auth_headers)).status_code == 200


async def test_role_is_per_organization(client, auth_headers, user, outsider, headers_for, add_member):
    mine = await create_org(client, auth_headers, "Alice Org")
    theirs = await create_org(client, await headers_for(outsider), "Mallory Org")
    await add_member(theirs["id"], user, EMPLOYEE)

    assert (await client.get(org_url(mine["id"]), headers=auth_headers)).json()["role"] == "owner"
    their_view = await client.get(org_url(theirs["id"]), headers=auth_headers)
    assert their_view.json()["role"] == "employee"
    # Owner in her own organization, but only an employee in Mallory's:
    response = await client.patch(org_url(theirs["id"]), headers=auth_headers, json={"name": "x"})
    assert response.status_code == 403


async def test_suspended_account_loses_access_immediately(
    client, org, auth_headers, user, db_session
):
    user.status = UserStatus.SUSPENDED
    await db_session.commit()

    response = await client.get(org_url(org["id"]), headers=auth_headers)

    assert response.status_code == 401
