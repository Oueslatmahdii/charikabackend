"""2.2 — Organization / Membership models: database rules and tenant scoping.

These tests talk to the database directly (no API): the constraints must hold
even if a bug or a manual SQL query bypasses the application code.
"""

import uuid

import pytest
from sqlalchemy import delete, func, select
from sqlalchemy.exc import IntegrityError

from app.db.tenancy import tenant_select
from app.models import Membership, MembershipRole, Organization, User
from app.services.organizations import create_organization


@pytest.fixture
async def org(db_session) -> Organization:
    organization = Organization(name="Acme")
    db_session.add(organization)
    await db_session.commit()
    return organization


async def _insert_fails(db_session, obj) -> None:
    db_session.add(obj)
    with pytest.raises(IntegrityError):
        await db_session.commit()
    await db_session.rollback()


async def test_duplicate_membership_is_rejected(db_session, org, user):
    db_session.add(Membership(organization_id=org.id, user_id=user.id, role=MembershipRole.OWNER))
    await db_session.commit()

    await _insert_fails(
        db_session,
        Membership(organization_id=org.id, user_id=user.id, role=MembershipRole.EMPLOYEE),
    )


@pytest.mark.parametrize(
    "fields", [{"role": "superuser"}, {"role": "employee", "status": "invited"}]
)
async def test_invalid_role_or_status_is_rejected(db_session, org, user, fields):
    await _insert_fails(db_session, Membership(organization_id=org.id, user_id=user.id, **fields))


async def test_blank_organization_name_is_rejected(db_session):
    await _insert_fails(db_session, Organization(name="   "))


async def test_membership_requires_existing_user_and_organization(db_session, org, user):
    # Read the ids first: a rollback expires loaded objects, and async
    # SQLAlchemy cannot lazily reload them afterwards.
    org_id, user_id = org.id, user.id
    await _insert_fails(
        db_session, Membership(organization_id=uuid.uuid4(), user_id=user_id, role="owner")
    )
    await _insert_fails(
        db_session, Membership(organization_id=org_id, user_id=uuid.uuid4(), role="owner")
    )


async def test_deleting_a_user_deletes_their_memberships(db_session, org, user):
    db_session.add(Membership(organization_id=org.id, user_id=user.id, role="owner"))
    await db_session.commit()

    await db_session.execute(delete(User).where(User.id == user.id))
    await db_session.commit()

    count = await db_session.scalar(select(func.count()).select_from(Membership))
    assert count == 0


async def test_create_organization_is_all_or_nothing(db_session):
    # A user that does not exist in the database: the membership INSERT fails
    # (foreign key), so the organization INSERT must be rolled back too.
    ghost = User(id=uuid.uuid4(), email="ghost@example.com", full_name="Ghost")

    with pytest.raises(IntegrityError):
        await create_organization(db_session, ghost, name="Ghost Org")
    await db_session.rollback()

    count = await db_session.scalar(
        select(func.count()).select_from(Organization).where(Organization.name == "Ghost Org")
    )
    assert count == 0


async def test_tenant_select_only_returns_rows_of_that_organization(db_session, make_user):
    alice, bob = await make_user(), await make_user()
    org_a, org_b = Organization(name="A"), Organization(name="B")
    db_session.add_all([org_a, org_b])
    await db_session.flush()
    db_session.add_all(
        [
            Membership(organization_id=org_a.id, user_id=alice.id, role="owner"),
            Membership(organization_id=org_b.id, user_id=bob.id, role="owner"),
            Membership(organization_id=org_b.id, user_id=alice.id, role="employee"),
        ]
    )
    await db_session.commit()

    rows = (await db_session.scalars(tenant_select(Membership, org_a.id))).all()

    assert [(m.organization_id, m.user_id) for m in rows] == [(org_a.id, alice.id)]
