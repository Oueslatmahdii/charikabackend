"""The last-owner rule under real concurrency.

Two owners demote each other at the same instant, on two separate database
connections. Without the organization lock, both requests would see "there is
another owner", both would succeed, and the organization would have NO owner.

Unlike the other tests, this one really commits (two connections can't share
one rolled-back transaction), so it cleans up after itself.
"""

import asyncio

import pytest
from sqlalchemy import delete, func, select

from app.core.errors import AppError
from app.db.session import SessionLocal
from app.models import Membership, MembershipRole, Organization, User
from app.services import members as member_service
from app.services import organizations as org_service


@pytest.fixture
async def two_owners(prepare_database):
    async with SessionLocal() as db:
        a = User(email="race-a@example.com", password_hash="x", full_name="A")
        b = User(email="race-b@example.com", password_hash="x", full_name="B")
        db.add_all([a, b])
        await db.flush()
        ctx = await org_service.create_organization(db, a, name="Race")
        mb = Membership(organization_id=ctx.organization.id, user_id=b.id, role=MembershipRole.OWNER)
        db.add(mb)
        await db.commit()
        ids = (ctx.organization.id, a.id, b.id, ctx.membership.id, mb.id)
    yield ids
    async with SessionLocal() as db:
        await db.execute(delete(Organization).where(Organization.id == ids[0]))
        await db.execute(delete(User).where(User.id.in_([ids[1], ids[2]])))
        await db.commit()


async def test_two_owners_demoting_each_other_keep_one_owner(two_owners, monkeypatch):
    org_id, a_id, b_id, ma_id, mb_id = two_owners

    # Widen the race window: pause right after the "is there another owner?" check.
    original = member_service._ensure_another_active_owner

    async def slow_check(db, target):
        await original(db, target)
        await asyncio.sleep(0.3)

    monkeypatch.setattr(member_service, "_ensure_another_active_owner", slow_check)

    async def demote(actor_id, target_membership_id):
        async with SessionLocal() as db:
            ctx = await org_service.get_context(db, user_id=actor_id, organization_id=org_id)
            try:
                await member_service.update_member(
                    db, ctx, target_membership_id, role=MembershipRole.EMPLOYEE, status=None
                )
                return "ok"
            except AppError as error:
                return error.code

    results = await asyncio.gather(demote(a_id, mb_id), demote(b_id, ma_id))

    async with SessionLocal() as db:
        owners = await db.scalar(
            select(func.count())
            .select_from(Membership)
            .where(Membership.organization_id == org_id, Membership.role == MembershipRole.OWNER)
        )
    assert results.count("ok") == 1  # exactly one succeeded...
    assert owners == 1  # ...and the organization still has an owner
