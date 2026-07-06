"""Observability layer for the M10 backend — M11 Lab implementation."""
import json
import logging
import time
import uuid
from contextvars import ContextVar

from prometheus_client import Counter, Gauge, Histogram
from starlette.types import ASGIApp, Receive, Scope, Send

# ---------------------------------------------------------------------------
# Metric declarations — module scope (declared once at import time).
# ---------------------------------------------------------------------------

requests_total = Counter(
    "requests_total",
    "Total HTTP requests by path and status.",
    ["path", "status"],
)

request_latency_seconds = Histogram(
    "request_latency_seconds",
    "HTTP request latency in seconds by path.",
    ["path"],
)

inflight_requests = Gauge(
    "inflight_requests",
    "Number of HTTP requests currently being processed.",
)

# ---------------------------------------------------------------------------
# ContextVar — lets the logging middleware read the request-id set by the
# request-id middleware without passing it through function arguments.
# ---------------------------------------------------------------------------

request_id_var: ContextVar[str] = ContextVar("request_id_var", default="")

_logger = logging.getLogger("m11.api")


# ---------------------------------------------------------------------------
# Middleware implementations
# ---------------------------------------------------------------------------

class RequestIdMiddleware:
    """Outermost middleware — generates a UUID per request and sets
    X-Request-ID on the response."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] not in ("http", "websocket"):
            await self.app(scope, receive, send)
            return

        request_id = uuid.uuid4().hex
        token = request_id_var.set(request_id)

        async def send_with_header(message):
            if message["type"] == "http.response.start":
                headers = list(message.get("headers", []))
                headers.append(
                    (b"x-request-id", request_id.encode())
                )
                message = {**message, "headers": headers}
            await send(message)

        try:
            await self.app(scope, receive, send_with_header)
        finally:
            request_id_var.reset(token)


class StructuredLoggingMiddleware:
    """Middle middleware — emits one JSON log line per response with
    keys: request_id, path, status, latency_ms."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        path = scope.get("path", "")
        start = time.perf_counter()
        status_code = 0

        async def capture_status(message):
            nonlocal status_code
            if message["type"] == "http.response.start":
                status_code = message.get("status", 0)
            await send(message)

        try:
            await self.app(scope, receive, capture_status)
        finally:
            latency_ms = (time.perf_counter() - start) * 1000
            log_line = json.dumps({
                "request_id": request_id_var.get(),
                "path": path,
                "status": status_code,
                "latency_ms": round(latency_ms, 3),
            })
            _logger.info(log_line)


class MetricsMiddleware:
    """Innermost middleware — tracks inflight requests, latency histogram,
    and request counter."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        path = scope.get("path", "")
        inflight_requests.inc()
        start = time.perf_counter()
        status_code = 0

        async def capture_status(message):
            nonlocal status_code
            if message["type"] == "http.response.start":
                status_code = message.get("status", 0)
            await send(message)

        try:
            await self.app(scope, receive, capture_status)
        finally:
            elapsed = time.perf_counter() - start
            inflight_requests.dec()
            requests_total.labels(path=path, status=str(status_code)).inc()
            request_latency_seconds.labels(path=path).observe(elapsed)