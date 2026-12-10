"""Unit tests for mcperf.locust.http's JSON-RPC/SSE POST helper.

Uses a minimal fake client/response (no real Locust HttpSession or network)
to exercise the SSE-vs-plain-JSON parsing branch and the error/isError
failure paths, mirroring mcperf.api.chat's classify_frame() precedent of
testing protocol logic without I/O.
"""

from __future__ import annotations

import contextlib

from mcperf.locust.http import _parse_jsonrpc_envelope, raw_header_post_jsonrpc

SAMPLE_TENANTS_SSE = (
    "event: message\n"
    'data: {"jsonrpc":"2.0","id":1,"result":{"content":[{"type":"text","text":"{}"}],'
    '"structuredContent":{"tenants":[{"id":"t-1","name":"Perf Test Tenant 1"}],'
    '"next_page_token":null},"isError":false}}\n'
)


class _FakeResponse:
    def __init__(self, status_code: int, text: str, headers: dict[str, str] | None = None):
        self.status_code = status_code
        self.text = text
        self.headers = headers or {}
        self.url = "https://stg1-api.montycloud.com/mcp"
        self.failure_reason: str | None = None
        self.succeeded = False

    def failure(self, reason: str) -> None:
        self.failure_reason = reason

    def success(self) -> None:
        self.succeeded = True


class _FakeClient:
    def __init__(self, response: _FakeResponse):
        self._response = response
        self.last_call: tuple[str, dict] | None = None

    def post(self, path, **kwargs):
        self.last_call = (path, kwargs)
        return contextlib.nullcontext(self._response)


def _call(response: _FakeResponse) -> tuple[dict, _FakeResponse]:
    client = _FakeClient(response)
    body = raw_header_post_jsonrpc(
        client, {"x-api-key": "k", "authorization": "s"}, "/mcp",
        "list_tenants", {"page_size": 10}, "[MCP] list_tenants", 40,
    )
    return body, response


def test_parse_envelope_handles_sse_body():
    envelope = _parse_jsonrpc_envelope(SAMPLE_TENANTS_SSE, "text/event-stream")
    assert envelope["result"]["structuredContent"]["tenants"][0]["id"] == "t-1"


def test_parse_envelope_handles_plain_json_body():
    plain = '{"jsonrpc":"2.0","id":1,"result":{"structuredContent":{"ok":true},"isError":false}}'
    envelope = _parse_jsonrpc_envelope(plain, "application/json")
    assert envelope["result"]["structuredContent"] == {"ok": True}


def test_parse_envelope_sse_detected_from_body_even_without_content_type_header():
    envelope = _parse_jsonrpc_envelope(SAMPLE_TENANTS_SSE, "")
    assert envelope["result"]["structuredContent"]["tenants"][0]["id"] == "t-1"


def test_raw_header_post_jsonrpc_success_sse():
    body, resp = _call(_FakeResponse(200, SAMPLE_TENANTS_SSE, {"Content-Type": "text/event-stream"}))
    assert body == {"tenants": [{"id": "t-1", "name": "Perf Test Tenant 1"}], "next_page_token": None}
    assert resp.succeeded and resp.failure_reason is None


def test_raw_header_post_jsonrpc_http_error():
    body, resp = _call(_FakeResponse(500, "boom"))
    assert body == {}
    assert resp.failure_reason == "HTTP 500"


def test_raw_header_post_jsonrpc_jsonrpc_error_field():
    text = '{"jsonrpc":"2.0","id":1,"error":{"code":-32000,"message":"boom"}}'
    body, resp = _call(_FakeResponse(200, text, {"Content-Type": "application/json"}))
    assert body == {}
    assert resp.failure_reason is not None and "JSON-RPC error" in resp.failure_reason


def test_raw_header_post_jsonrpc_result_is_error_true():
    text = '{"jsonrpc":"2.0","id":1,"result":{"structuredContent":{},"isError":true}}'
    body, resp = _call(_FakeResponse(200, text, {"Content-Type": "application/json"}))
    assert body == {}
    assert resp.failure_reason is not None and "isError" in resp.failure_reason


def test_raw_header_post_jsonrpc_unparseable_body_does_not_raise():
    body, resp = _call(_FakeResponse(200, "not json and not sse", {"Content-Type": "application/json"}))
    assert body == {}
    assert resp.failure_reason is not None
