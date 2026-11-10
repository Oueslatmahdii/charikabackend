"""Phase 5 — Roles and permissions (RBAC).

Unit tests for the permission table, then ONE matrix test that calls every
organization endpoint as every role and checks the answer. If someone changes
a permission by accident, this table shows exactly what changed.
"""

import pytest

from app.core.permissions import (
    ROLE_PERMISSIONS,
    Permission,
    assignable_roles,
    can_manage_role,
    has_permission,
    permissions_for,
)
from app.models import MembershipRole
from tests.helpers import ORGS

OWNER, ADMIN, EMPLOYEE = MembershipRole.OWNER, MembershipRole.ADMIN, MembershipRole.EMPLOYEE


# --- The permission table ------------------------------------------------------------------


def test_owner_has_every_permission():
    assert ROLE_PERMISSIONS[OWNER] == frozenset(Permission)


def test_every_role_has_a_permission_set():
    assert set(ROLE_PERMISSIONS) == set(MembershipRole)


def test_permissions_only_grow_with_the_role():
    # employee ⊂ admin ⊂ owner
    assert ROLE_PERMISSIONS[EMPLOYEE] < ROLE_PERMISSIONS[ADMIN] < ROLE_PERMISSIONS[OWNER]


@pytest.mark.parametrize(
    ("permission", "owner", "admin", "employee"),
    [
        (Permission.ORG_READ, True, True, True),
        (Permission.ORG_UPDATE, True, True, False),
        (Permission.ORG_DELETE, True, False, False),
        (Permission.MEMBERS_READ, True, True, True),
        (Permission.MEMBERS_MANAGE, True, True, False),
        (Permission.MEMBERS_CHANGE_ROLE, True, False, False),
        (Permission.INVITATIONS_MANAGE, True, True, False),
        (Permission.DOCUMENTS_READ, True, True, True),
        (Permission.DOCUMENTS_UPLOAD, True, True, True),
        (Permission.DOCUMENTS_MANAGE, True, True, False),
        (Permission.BILLING_READ, True, True, False),
        (Permission.BILLING_MANAGE, True, False, False),
        (Permission.AUDIT_READ, True, False, False),
    ],
)
def test_permission_matrix(permission, owner, admin, employee):
    assert has_permission(OWNER, permission) is owner
    assert has_permission(ADMIN, permission) is admin
    assert has_permission(EMPLOYEE, permission) is employee


@pytest.mark.parametrize(
    ("actor", "target", "allowed"),
    [
        (OWNER, OWNER, True),
        (OWNER, ADMIN, True),
        (OWNER, EMPLOYEE, True),
        (ADMIN, OWNER, False),
        (ADMIN, ADMIN, False),
        (ADMIN, EMPLOYEE, True),
        (EMPLOYEE, OWNER, False),
        (EMPLOYEE, ADMIN, False),
        (EMPLOYEE, EMPLOYEE, False),
    ],
)
def test_role_hierarchy(actor, target, allowed):
    assert can_manage_role(actor, target) is allowed


def test_assignable_roles():
    assert assignable_roles(OWNER) == {OWNER, ADMIN, EMPLOYEE}
    assert assignable_roles(ADMIN) == {EMPLOYEE}
    assert assignable_roles(EMPLOYEE) == set()


def test_permissions_for_is_sorted_and_accepts_strings():
    assert permissions_for("employee") == [
        "documents:read",
        "documents:upload",
        "members:read",
        "org:read",
    ]


# --- The API returns each member's permissions ------------------------------------------------


@pytest.mark.parametrize("who", ["owner", "admin", "employee"])
async def test_organization_response_lists_my_permissions(client, team, who):
    body = (await client.get(f"{ORGS}/{team.id}", headers=team.headers[who])).json()

    assert body["role"] == who
    assert body["permissions"] == permissions_for(who)


# --- Every endpoint × every role -----------------------------------------------------------------

# (method, path under /organizations/{id}, json body, expected status per role)
MATRIX = [
    ("GET", "", None, {"owner": 200, "admin": 200, "employee": 200, "outsider": 404}),
    ("PATCH", "", {"name": "Renamed"}, {"owner": 200, "admin": 200, "employee": 403, "outsider": 404}),
    ("GET", "/members", None, {"owner": 200, "admin": 200, "employee": 200, "outsider": 404}),
    ("PATCH", "/members/{employee}", {"status": "suspended"}, {"owner": 200, "admin": 200, "employee": 403, "outsider": 404}),
    ("PATCH", "/members/{employee}", {"role": "admin"}, {"owner": 200, "admin": 403, "employee": 403, "outsider": 404}),
    ("DELETE", "/members/{employee}", None, {"owner": 204, "admin": 204, "employee": 403, "outsider": 404}),
    ("DELETE", "/members/{admin}", None, {"owner": 204, "admin": 400, "employee": 403, "outsider": 404}),
    ("GET", "/invitations", None, {"owner": 200, "admin": 200, "employee": 403, "outsider": 404}),
    ("POST", "/invitations", {"email": "x@example.com"}, {"owner": 201, "admin": 201, "employee": 403, "outsider": 404}),
    ("POST", "/invitations", {"email": "x@example.com", "role": "admin"}, {"owner": 201, "admin": 403, "employee": 403, "outsider": 404}),
    ("GET", "/audit-logs", None, {"owner": 200, "admin": 403, "employee": 403, "outsider": 404}),
    ("GET", "/billing", None, {"owner": 200, "admin": 200, "employee": 403, "outsider": 404}),
    ("POST", "/billing/checkout", {"plan": "pro"}, {"owner": 200, "admin": 403, "employee": 403, "outsider": 404}),
    ("DELETE", "", None, {"owner": 204, "admin": 403, "employee": 403, "outsider": 404}),
]


@pytest.mark.parametrize("who", ["owner", "admin", "employee", "outsider"])
@pytest.mark.parametrize(
    ("method", "path", "body", "expected"),
    MATRIX,
    ids=[f"{m} {p or '/'} {b or ''}" for m, p, b, _ in MATRIX],
)
async def test_access_matrix(client, team, email_outbox, who, method, path, body, expected):
    url = f"{ORGS}/{team.id}" + path.format(**{k: v for k, v in team.members.items()})

    response = await client.request(method, url, headers=team.headers[who], json=body)

    assert response.status_code == expected[who], response.text
