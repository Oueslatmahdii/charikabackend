"""The standard error format, for every kind of error."""

import pytest
from fastapi import FastAPI
from pydantic import BaseModel, Field

from app.core.errors import ConflictError, NotFoundError


@pytest.fixture
def app(app: FastAPI) -> FastAPI:
    """The real app plus a few routes that trigger each error type."""

    class Payload(BaseModel):
        name: str = Field(min_length=2)
        password: str

    @app.get("/test/not-found")
    async def not_found():
        raise NotFoundError("Organization not found.")

    @app.get("/test/conflict")
    async def conflict():
        raise ConflictError("Email already registered.")

    @app.post("/test/validate")
    async def validate(payload: Payload):
        return payload

    @app.get("/test/crash")
    async def crash():
        raise RuntimeError("secret internal detail: db password is hunter2")

    return app


def assert_error_shape(response, status_code: int, code: str):
    assert response.status_code == status_code
    error = response.json()["error"]
    assert error["code"] == code
    assert isinstance(error["message"], str)
    # The request ID is in the body and in the header, and they match.
    assert error["request_id"] == response.headers["X-Request-ID"]
    return error


async def test_app_error_not_found(client):
    error = assert_error_shape(await client.get("/test/not-found"), 404, "not_found")
    assert error["message"] == "Organization not found."


async def test_app_error_conflict(client):
    error = assert_error_shape(await client.get("/test/conflict"), 409, "conflict")
    assert error["message"] == "Email already registered."


async def test_unknown_route_uses_standard_format(client):
    assert_error_shape(await client.get("/api/v1/does-not-exist"), 404, "not_found")


async def test_wrong_method_uses_standard_format(client):
    assert_error_shape(await client.post("/api/v1/health"), 405, "method_not_allowed")


async def test_validation_error_lists_fields_without_echoing_input(client):
    response = await client.post("/test/validate", json={"name": "x", "password": 123456789})
    error = assert_error_shape(response, 422, "validation_error")

    fields = {d["field"] for d in error["details"]}
    assert fields == {"body.name", "body.password"}
    # Submitted values (could be passwords) are never echoed back.
    assert "123456789" not in response.text


async def test_unhandled_error_returns_generic_500_and_logs_details(client, caplog):
    response = await client.get("/test/crash")
    error = assert_error_shape(response, 500, "internal_error")

    assert error["message"] == "An unexpected error occurred."
    assert "hunter2" not in response.text  # nothing internal leaks
    # ...but the full error is in the server logs, tagged with the request ID.
    logged = [r for r in caplog.records if r.name == "app.core.errors"]
    assert logged and "hunter2" in logged[0].exc_text
    assert logged[0].request_id == error["request_id"]
