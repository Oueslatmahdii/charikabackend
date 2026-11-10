"""Migration safety checks — these catch the most common Alembic mistakes."""

from alembic import command
from alembic.config import Config


def test_models_and_migrations_are_in_sync(prepare_database, alembic_config: Config):
    # Fails if a model was changed without generating a migration.
    command.check(alembic_config)


def test_migrations_downgrade_and_upgrade_cleanly(prepare_database, alembic_config: Config):
    # Every migration must be reversible (needed to roll back a bad deploy).
    command.downgrade(alembic_config, "base")
    command.upgrade(alembic_config, "head")
