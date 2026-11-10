import json
import logging

from app.core.logging import JsonFormatter, RequestIdFilter, request_id_var


async def test_every_response_has_a_request_id(client):
    response = await client.get("/api/v1/health")

    request_id = response.headers["X-Request-ID"]
    assert len(request_id) == 32  # uuid4 hex


async def test_valid_incoming_request_id_is_reused(client):
    response = await client.get("/api/v1/health", headers={"X-Request-ID": "abc-123"})

    assert response.headers["X-Request-ID"] == "abc-123"


async def test_malicious_incoming_request_id_is_replaced(client):
    fake = "x\nFAKE LOG LINE level=CRITICAL"
    response = await client.get("/api/v1/health", headers={"X-Request-ID": fake.replace("\n", " ")})

    assert response.headers["X-Request-ID"] != fake.replace("\n", " ")
    assert len(response.headers["X-Request-ID"]) == 32


async def test_each_request_is_logged_with_status_and_duration(client, caplog):
    caplog.set_level(logging.INFO, logger="app.request")

    response = await client.get("/api/v1/health")

    records = [r for r in caplog.records if r.name == "app.request"]
    assert len(records) == 1
    record = records[0]
    assert record.method == "GET"
    assert record.path == "/api/v1/health"
    assert record.status_code == 200
    assert record.duration_ms >= 0
    assert record.request_id == response.headers["X-Request-ID"]


def test_json_formatter_outputs_structured_fields():
    record = logging.makeLogRecord(
        {"name": "app.test", "levelname": "INFO", "msg": "User %s registered", "args": ("42",)}
    )
    record.user_id = "42"  # as passed with extra={"user_id": "42"}
    token = request_id_var.set("req-1")
    try:
        RequestIdFilter().filter(record)
    finally:
        request_id_var.reset(token)

    data = json.loads(JsonFormatter().format(record))

    assert data["message"] == "User 42 registered"
    assert data["level"] == "INFO"
    assert data["request_id"] == "req-1"
    assert data["user_id"] == "42"
    assert "timestamp" in data
