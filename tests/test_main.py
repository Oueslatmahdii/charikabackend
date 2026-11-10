from httpx import ASGITransport, AsyncClient

from app.core.config import settings
from app.main import create_app


async def test_app_serves_docs_and_schema(client):
    assert (await client.get("/docs")).status_code == 200

    schema = (await client.get("/openapi.json")).json()
    assert schema["info"]["title"] == settings.app_name
    assert "/api/v1/health" in schema["paths"]


async def test_docs_disabled_in_production(monkeypatch, prepare_database):
    monkeypatch.setattr(settings, "environment", "production")
    app = create_app()

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        assert (await client.get("/docs")).status_code == 404
        assert (await client.get("/openapi.json")).status_code == 404
