"""Declarative base class for all database models.

Every table (User, Organization, ...) will inherit from `Base`. SQLAlchemy
collects all of them in `Base.metadata`, which Alembic reads to generate
migrations.
"""

from sqlalchemy import MetaData
from sqlalchemy.orm import DeclarativeBase

# Predictable names for indexes and constraints.
# Without this, PostgreSQL generates random-looking names, and Alembic cannot
# reliably find (or drop) a constraint in a later migration.
NAMING_CONVENTION = {
    "ix": "ix_%(column_0_label)s",
    "uq": "uq_%(table_name)s_%(column_0_name)s",
    "ck": "ck_%(table_name)s_%(constraint_name)s",
    "fk": "fk_%(table_name)s_%(column_0_name)s_%(referred_table_name)s",
    "pk": "pk_%(table_name)s",
}


class Base(DeclarativeBase):
    metadata = MetaData(naming_convention=NAMING_CONVENTION)
