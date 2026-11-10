"""Multi-tenancy building blocks (see README → "Multi-tenancy").

Model: ONE shared database; every tenant-owned table has an `organization_id`
column. Tenant isolation therefore depends on one rule:

    Every query on a tenant-owned table is filtered by the organization
    resolved for the current request — never by an id taken from the body.

`TenantMixin` adds the column; `tenant_select()` builds a query that already
contains the filter, so forgetting it is harder than remembering it.
"""

import uuid
from typing import Any, TypeVar

from sqlalchemy import ForeignKey, Select, select
from sqlalchemy.orm import Mapped, mapped_column

M = TypeVar("M", bound="TenantMixin")


class TenantMixin:
    """Marks a table as owned by one organization.

    ondelete=CASCADE: if an organization row is ever hard-deleted (e.g. a GDPR
    erasure job), its data goes with it. index=True: every query filters on it.
    """

    organization_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("organizations.id", ondelete="CASCADE"), index=True
    )


def tenant_select(model: type[M], organization_id: uuid.UUID, *extra: Any) -> Select[tuple[M]]:
    """`SELECT model ... WHERE model.organization_id = :organization_id`.

    Use this as the starting point of every query on a tenant-owned table:

        stmt = tenant_select(Document, org.id).where(Document.status == "ready")
    """
    return select(model, *extra).where(model.organization_id == organization_id)
