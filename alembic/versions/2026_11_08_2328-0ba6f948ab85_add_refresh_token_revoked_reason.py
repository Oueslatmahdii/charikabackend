"""add refresh token revoked reason

Revision ID: 0ba6f948ab85
Revises: 980a5f07c282
Create Date: 2026-11-08 23:28:59.663239

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = '0ba6f948ab85'
down_revision: Union[str, Sequence[str], None] = '980a5f07c282'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Record WHY a refresh token was revoked (theft detection needs it)."""
    op.add_column('refresh_tokens', sa.Column('revoked_reason', sa.String(length=20), nullable=True))

    # Data migration: rows revoked before this column existed get a neutral
    # reason, otherwise the consistency constraint below would reject them.
    op.execute("UPDATE refresh_tokens SET revoked_reason = 'logout' WHERE revoked_at IS NOT NULL")

    # Added by hand: Alembic autogenerate does not detect CHECK constraints
    # on existing tables.
    op.create_check_constraint(
        op.f('ck_refresh_tokens_revoked_reason_valid'),
        'refresh_tokens',
        "revoked_reason IS NULL OR revoked_reason IN "
        "('rotated', 'logout', 'password_change', 'password_reset', 'reuse_detected')",
    )
    op.create_check_constraint(
        op.f('ck_refresh_tokens_revoked_fields_consistent'),
        'refresh_tokens',
        "(revoked_at IS NULL) = (revoked_reason IS NULL)",
    )


def downgrade() -> None:
    op.drop_constraint(op.f('ck_refresh_tokens_revoked_fields_consistent'), 'refresh_tokens', type_='check')
    op.drop_constraint(op.f('ck_refresh_tokens_revoked_reason_valid'), 'refresh_tokens', type_='check')
    op.drop_column('refresh_tokens', 'revoked_reason')
