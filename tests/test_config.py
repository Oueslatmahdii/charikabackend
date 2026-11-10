import pytest
from pydantic import ValidationError

from app.core.config import Settings

REQUIRED = {
    "POSTGRES_USER": "user",
    "POSTGRES_PASSWORD": "secret",
    "POSTGRES_DB": "db",
    "JWT_SECRET_KEY": "k" * 40,
}


@pytest.fixture
def clean_env(monkeypatch):
    """Remove real settings from the environment so each test controls its input."""
    for key in [*REQUIRED, "POSTGRES_HOST", "POSTGRES_PORT", "ENVIRONMENT", "LOG_LEVEL"]:
        monkeypatch.delenv(key, raising=False)
    return monkeypatch


def make_settings(**overrides) -> Settings:
    # _env_file=None: ignore the real .env file so tests are predictable
    return Settings(_env_file=None, **overrides)


def test_loads_values_from_environment(clean_env):
    for key, value in REQUIRED.items():
        clean_env.setenv(key, value)
    clean_env.setenv("POSTGRES_PORT", "5555")

    s = make_settings()

    assert s.postgres_user == "user"
    assert s.postgres_port == 5555  # converted from text to int
    assert s.environment == "local"  # default


def test_missing_credentials_fail_fast(clean_env):
    with pytest.raises(ValidationError) as exc:
        make_settings()
    missing = {err["loc"][0] for err in exc.value.errors()}
    assert missing == {"postgres_user", "postgres_password", "postgres_db", "jwt_secret_key"}


def test_invalid_values_are_rejected(clean_env):
    for key, value in REQUIRED.items():
        clean_env.setenv(key, value)

    with pytest.raises(ValidationError):
        make_settings(environment="staging")
    with pytest.raises(ValidationError):
        make_settings(postgres_port="not-a-number")
    with pytest.raises(ValidationError):
        make_settings(jwt_secret_key="too-short")  # < 32 chars is guessable


def test_password_is_hidden_when_printed(clean_env):
    for key, value in REQUIRED.items():
        clean_env.setenv(key, value)

    s = make_settings(postgres_password="hunter2-pg-pass")

    assert "hunter2-pg-pass" not in repr(s)
    assert "k" * 40 not in repr(s)  # JWT secret hidden too
    assert "hunter2-pg-pass" not in str(s.database_url)  # SQLAlchemy masks it as ***


def test_database_url_uses_asyncpg_and_escapes_password(clean_env):
    for key, value in REQUIRED.items():
        clean_env.setenv(key, value)

    s = make_settings(postgres_password="p@ss:w/rd")
    url = s.database_url

    assert url.drivername == "postgresql+asyncpg"
    assert url.password == "p@ss:w/rd"  # stored exactly, special chars safe
    assert "p%40ss%3Aw%2Frd" in url.render_as_string(hide_password=False)


def test_production_refuses_development_defaults(clean_env):
    for key, value in REQUIRED.items():
        clean_env.setenv(key, value)
    with pytest.raises(ValidationError) as exc:
        make_settings(environment="production")
    message = str(exc.value)
    for problem in ("BILLING_WEBHOOK_SECRET", "FRONTEND_URL", "EMAIL_BACKEND", "LOG_FORMAT"):
        assert problem in message


def test_production_settings_accepted_when_safe(clean_env):
    for key, value in REQUIRED.items():
        clean_env.setenv(key, value)
    s = make_settings(
        environment="production",
        billing_webhook_secret="w" * 40,
        frontend_url="https://app.example.com",
        email_backend="smtp",
        log_format="json",
    )
    assert s.environment == "production"
