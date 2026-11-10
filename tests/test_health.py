from sqlalchemy.exc import OperationalError

from app.db.session import get_db


async def test_liveness(client):
    response = await client.get("/api/v1/health")

    assert response.status_code == 200
    assert response.json() == {"status": "ok"}


async def test_readiness_with_database_up(client):
    response = await client.get("/api/v1/health/ready")

    assert response.status_code == 200
    assert response.json() == {"status": "ok", "database": "ok"}


class _BrokenSession:
    """Simulates a database that cannot be reached."""

    async def execute(self, *args, **kwargs):
        raise OperationalError("SELECT 1", {}, Exception("connection refused to 10.0.0.5"))


async def test_readiness_with_database_down_returns_503(app, client):
    async def broken_db():
        yield _BrokenSession()

    app.dependency_overrides[get_db] = broken_db

    response = await client.get("/api/v1/health/ready")

    assert response.status_code == 503
    assert response.json() == {"status": "unavailable", "database": "unavailable"}
    # Internal error details must not leak to the client.
    assert "10.0.0.5" not in response.text
