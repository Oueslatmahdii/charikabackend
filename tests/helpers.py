"""Small helpers shared by tests (import them; fixtures live in conftest.py)."""

from httpx import AsyncClient

TEST_PASSWORD = "correct-horse-battery"


async def login(client: AsyncClient, email: str, password: str = TEST_PASSWORD) -> dict:
    """Log in through the API and return the token response (asserts success)."""
    response = await client.post("/api/v1/auth/login", json={"email": email, "password": password})
    assert response.status_code == 200, response.text
    return response.json()


def bearer(access_token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {access_token}"}


ORGS = "/api/v1/organizations"


async def create_org(client: AsyncClient, headers: dict[str, str], name: str = "Acme") -> dict:
    """Create an organization through the API and return it (asserts success)."""
    response = await client.post(ORGS, headers=headers, json={"name": name})
    assert response.status_code == 201, response.text
    return response.json()
