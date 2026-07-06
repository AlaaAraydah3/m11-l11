"""Tests for the observability layer — request-id, structured logging, metrics."""
import json
import logging

import pytest
from fastapi.testclient import TestClient
from prometheus_client import REGISTRY

from api.main import app

client = TestClient(app, raise_server_exceptions=False)


def test_request_id_header_is_set():
    """X-Request-ID header must be present and at least 8 characters long."""
    response = client.get("/healthz")
    assert "x-request-id" in response.headers
    assert len(response.headers["x-request-id"]) >= 8


def test_request_id_is_unique_across_requests():
    """Each request must receive a distinct request-id."""
    r1 = client.get("/healthz")
    r2 = client.get("/healthz")
    id1 = r1.headers["x-request-id"]
    id2 = r2.headers["x-request-id"]
    assert id1 != id2


def test_structured_log_contains_required_keys(caplog):
    """Structured log line must parse as JSON and contain the four required keys."""
    with caplog.at_level(logging.INFO, logger="m11.api"):
        client.get("/healthz")

    json_lines = []
    for record in caplog.records:
        try:
            parsed = json.loads(record.getMessage())
            json_lines.append(parsed)
        except (json.JSONDecodeError, ValueError):
            continue

    assert len(json_lines) >= 1, "No JSON log lines emitted"
    log = json_lines[-1]
    for key in ("request_id", "path", "status", "latency_ms"):
        assert key in log, f"Missing key '{key}' in log line"


def test_structured_log_request_id_matches_header(caplog):
    """The request_id in the log must match the X-Request-ID response header."""
    with caplog.at_level(logging.INFO, logger="m11.api"):
        response = client.get("/healthz")

    header_id = response.headers["x-request-id"]

    matched = any(
        json.loads(record.getMessage()).get("request_id") == header_id
        for record in caplog.records
        if _is_json(record.getMessage())
    )
    assert matched, f"No log line found with request_id matching header '{header_id}'"


def _is_json(s):
    try:
        json.loads(s)
        return True
    except (json.JSONDecodeError, ValueError):
        return False
def test_metrics_counter_increments():
    """requests_total counter must increment after a request."""
    from api.observability import requests_total

    before = requests_total.labels(path="/healthz", status="200")._value.get()
    client.get("/healthz")
    after = requests_total.labels(path="/healthz", status="200")._value.get()
    assert after > before, "requests_total did not increment after request"