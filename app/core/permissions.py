"""Role-Based Access Control (RBAC) for organizations.

Two questions are answered here, in ONE place:

1. "May this role do X at all?"  → role → permission mapping (`has_permission`).
   Routes ask for a *permission* (`members:manage`), never for a role. To change
   what admins may do, edit the table below — no route changes.

2. "May this member act on THAT member?" → role hierarchy (`can_manage_role`).
   An admin may remove employees, but not another admin or an owner.

Permission matrix (✓ = allowed):

| Permission          | owner | admin | employee |
|---------------------|:-----:|:-----:|:--------:|
| org:read            |   ✓   |   ✓   |    ✓     |
| org:update          |   ✓   |   ✓   |          |
| org:delete          |   ✓   |       |          |
| members:read        |   ✓   |   ✓   |    ✓     |
| members:manage      |   ✓   |   ✓   |          |  remove / suspend (hierarchy applies)
| members:change_role |   ✓   |       |          |
| invitations:manage  |   ✓   |   ✓   |          |  invite / list / revoke / resend
| documents:read      |   ✓   |   ✓   |    ✓     |  list / view / download
| documents:upload    |   ✓   |   ✓   |    ✓     |  uploader may also edit/delete OWN documents
| documents:manage    |   ✓   |   ✓   |          |  edit / delete ANY document
| billing:read        |   ✓   |   ✓   |          |  plan, usage, invoices
| billing:manage      |   ✓   |       |          |  upgrade, cancel, resume
| audit:read          |   ✓   |       |          |  activity log (who did what)
"""

from enum import StrEnum

from app.models.organization import MembershipRole


class Permission(StrEnum):
    ORG_READ = "org:read"
    ORG_UPDATE = "org:update"
    ORG_DELETE = "org:delete"
    MEMBERS_READ = "members:read"
    MEMBERS_MANAGE = "members:manage"
    MEMBERS_CHANGE_ROLE = "members:change_role"
    INVITATIONS_MANAGE = "invitations:manage"
    DOCUMENTS_READ = "documents:read"
    DOCUMENTS_UPLOAD = "documents:upload"
    DOCUMENTS_MANAGE = "documents:manage"
    BILLING_READ = "billing:read"
    BILLING_MANAGE = "billing:manage"
    AUDIT_READ = "audit:read"


ROLE_PERMISSIONS: dict[MembershipRole, frozenset[Permission]] = {
    MembershipRole.OWNER: frozenset(Permission),
    MembershipRole.ADMIN: frozenset(
        {
            Permission.ORG_READ,
            Permission.ORG_UPDATE,
            Permission.MEMBERS_READ,
            Permission.MEMBERS_MANAGE,
            Permission.INVITATIONS_MANAGE,
            Permission.DOCUMENTS_READ,
            Permission.DOCUMENTS_UPLOAD,
            Permission.DOCUMENTS_MANAGE,
            Permission.BILLING_READ,
        }
    ),
    MembershipRole.EMPLOYEE: frozenset(
        {
            Permission.ORG_READ,
            Permission.MEMBERS_READ,
            Permission.DOCUMENTS_READ,
            Permission.DOCUMENTS_UPLOAD,
        }
    ),
}


def has_permission(role: MembershipRole | str, permission: Permission) -> bool:
    return permission in ROLE_PERMISSIONS[MembershipRole(role)]


def permissions_for(role: MembershipRole | str) -> list[Permission]:
    """Sorted, for API responses (the frontend shows/hides actions with it)."""
    return sorted(ROLE_PERMISSIONS[MembershipRole(role)])


def can_manage_role(actor: MembershipRole | str, target: MembershipRole | str) -> bool:
    """May a member with role `actor` remove/suspend a member with role `target`?

    Owners manage everyone (including other owners: they are peers).
    Admins manage employees only. Employees manage nobody.
    """
    actor, target = MembershipRole(actor), MembershipRole(target)
    if actor == MembershipRole.OWNER:
        return True
    if actor == MembershipRole.ADMIN:
        return target == MembershipRole.EMPLOYEE
    return False


def assignable_roles(actor: MembershipRole | str) -> frozenset[MembershipRole]:
    """Roles `actor` may give to someone (when inviting).

    Nobody can hand out more power than they have, and admins can't create
    peers: an admin invites employees; an owner invites anyone.
    """
    actor = MembershipRole(actor)
    if actor == MembershipRole.OWNER:
        return frozenset(MembershipRole)
    if actor == MembershipRole.ADMIN:
        return frozenset({MembershipRole.EMPLOYEE})
    return frozenset()
