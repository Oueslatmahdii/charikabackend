"""enable pgvector

Revision ID: f7e23fe2e6a7
Revises: f5a45a4e284d
Create Date: 2026-11-10 03:39:52.310376

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = 'f7e23fe2e6a7'
down_revision: Union[str, Sequence[str], None] = 'f5a45a4e284d'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Phase 8: the pgvector extension (vector column type + similarity search).

    Requires the pgvector/pgvector Docker image locally (AWS RDS supports it too).
    Tables using it arrive in Phase 9.
    """
    op.execute("CREATE EXTENSION IF NOT EXISTS vector")


def downgrade() -> None:
    op.execute("DROP EXTENSION IF EXISTS vector")
