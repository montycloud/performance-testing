"""A local stand-in for the MontyCloud API, just rich enough for every scenario's ID-capturing calls."""

from __future__ import annotations

import csv
import json
import subprocess
import sys
import threading
from collections import Counter
from collections.abc import Iterator
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlparse

import yaml

REPO = Path(__file__).resolve().parents[2]
TOKEN = "test-token"
DAY2_SECRET = "test-secret"
MCP_KEY = "AKIDMCPTEST"
MCP_SECRET = "mcp-test-secret"
MCP_TENANT_IDS = ("mcp-t1", "mcp-t2")
MCP_ASSESSMENT_ID = "mcp-a1"

# Response bodies for calls whose output feeds a later call. Everything else gets {}.
BODIES: dict[str, dict[str, Any]] = {
    "/war-assessment/workloads": {"WorkloadSummaries": [{"WorkloadId": "wl-1"}]},
    "/health/api/v1/events/events": {"HealthEvents": [{"Id": "ev-1"}]},
    "/day2/api/v1/tenants": {"Tenants": [{"ID": "t1"}, {"ID": "t2"}]},
    "/day2/api/v1/organizations": {"Organizations": [{"ID": "o1"}]},
    "/analytics/api/v1/customer/aggregated/tenants": {
        "total_count": 250, "offset": 0, "limit": 10,
        "rows": [{"tenant_id": "tenant-1", "parent_tenant_id": ""}],
    },
    "/analytics/api/v1/customer/accounts": {"total_count": 250, "offset": 0, "limit": 10, "rows": []},
    "/org/resources": {"Resources": [{"ResourceId": "res-1"}]},
    "/org/resource-governance-summary": {"Summary": {}},
    "/org/resources_paginated": {"Resources": [{"ResourceId": "res-1"}], "NextOffset": None},
}
SUFFIX_BODIES: dict[str, dict[str, Any]] = {
    "/assessments": {"Assessments": [{"ID": "a1"}]},
    "/accounts": {"Accounts": [{"AccountId": "acc-1"}]},
    "/security/services": {"Services": [{"ServiceId": "s1"}]},
}


class _Handler(BaseHTTPRequestHandler):
    hits: Counter = Counter()

    def _reply(self, status: int, body: dict[str, Any]) -> None:
        data = json.dumps(body).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def _reply_sse_jsonrpc(self, request_id: Any, result: dict[str, Any]) -> None:
        """Reply like the real MCP endpoint: a single SSE `event: message` /
        `data: {...}` frame wrapping a JSON-RPC envelope."""
        envelope = {"jsonrpc": "2.0", "id": request_id, "result": {**result, "isError": result.get("isError", False)}}
        text = f"event: message\ndata: {json.dumps(envelope)}\n"
        data = text.encode()
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def _handle_mcp(self, payload: dict[str, Any]) -> None:
        """Day2SDK-via-MCP tools/call: list_tenants -> list_assessments(tenant_id)
        -> tenant_resources_summary(tenant_id) -> list_resources_by_type(tenant_id)
        -> get_health_events_summary(tenant_id). Validates ids threaded from
        one call's response into the next call's arguments are real ones from
        this mock (a wrong/missing id answers with a JSON-RPC error, which
        fails the Locust request and thus the e2e test)."""
        authorized = self.headers.get("x-api-key") == MCP_KEY and self.headers.get("authorization") == MCP_SECRET
        request_id = payload.get("id")
        if not authorized:
            return self._reply_sse_jsonrpc(request_id, {
                "isError": True, "content": [{"type": "text", "text": "unauthorized"}],
            })

        params = payload.get("params") or {}
        tool_name = params.get("name")
        arguments = params.get("arguments") or {}

        if tool_name == "list_tenants":
            tenants = [{"id": tid, "name": f"Perf Test Tenant {tid}"} for tid in MCP_TENANT_IDS]
            structured = {"tenants": tenants, "next_page_token": None}
        elif tool_name == "list_assessments":
            if arguments.get("tenant_id") not in MCP_TENANT_IDS:
                return self._reply_sse_jsonrpc(request_id, {"isError": True, "content": [
                    {"type": "text", "text": f"unknown tenant_id {arguments.get('tenant_id')!r}"},
                ]})
            structured = {
                "assessments": [{"id": MCP_ASSESSMENT_ID, "name": "Stg WAFR", "status": "PENDING"}],
                "next_page_token": None,
            }
        elif tool_name in ("tenant_resources_summary", "list_resources_by_type", "get_health_events_summary"):
            if arguments.get("tenant_id") not in MCP_TENANT_IDS:
                return self._reply_sse_jsonrpc(request_id, {"isError": True, "content": [
                    {"type": "text", "text": f"unknown tenant_id {arguments.get('tenant_id')!r}"},
                ]})
            if tool_name == "tenant_resources_summary":
                structured = {"summary": {}}
            elif tool_name == "list_resources_by_type":
                structured = {"resources": [{"id": "res-1"}], "next_page_token": None}
            else:
                structured = {"events_summary": {}}
        else:
            return self._reply_sse_jsonrpc(request_id, {"isError": True, "content": [
                {"type": "text", "text": f"unknown tool {tool_name!r}"},
            ]})

        self._reply_sse_jsonrpc(request_id, {
            "content": [{"type": "text", "text": json.dumps(structured)}],
            "structuredContent": structured,
        })

    def do_POST(self):  # noqa: N802
        length = int(self.headers.get("Content-Length", 0))
        body = self.rfile.read(length)
        self.hits[("POST", self.path)] += 1
        if self.path == "/auth/signin":
            return self._reply(200, {"Token": TOKEN})
        if self.path.endswith("/export"):
            if self.headers.get("authorization") != f"Bearer {TOKEN}":
                return self._reply(401, {})
            return self._reply(200, {"ExportId": "exp-1", "Status": "PROCESSING"})
        if self.path == "/mcp":
            return self._handle_mcp(json.loads(body or b"{}"))
        if self.path in ("/org/resourcetags", "/org/resourcetags_count"):
            if self.headers.get("authorization") != TOKEN:
                return self._reply(401, {})
            if self.path == "/org/resourcetags":
                return self._reply(200, {"Tags": [{"Key": "Environment", "Values": ["prod"]}]})
            return self._reply(200, {"Count": 1})
        return self._reply(404, {})


    def do_GET(self):  # noqa: N802
        url = urlparse(self.path)
        path = url.path
        self.hits[("GET", path)] += 1
        if path.startswith("/day2/"):
            authorized = self.headers.get("authorization") == DAY2_SECRET and self.headers.get("x-api-key")
        else:
            authorized = self.headers.get("authorization") == TOKEN
        if not authorized:
            return self._reply(401, {})
        if path == "/auth/user":
            return self._reply(200, {"OrganizationId": "org-1"})
        if path == "/org/inventory-summary":
            return self._reply(200, {"SummaryType": parse_qs(url.query)["SummaryType"][0]})
        if path in BODIES:
            return self._reply(200, BODIES[path])
        for suffix, body in SUFFIX_BODIES.items():
            if path.endswith(suffix):
                return self._reply(200, body)
        return self._reply(200, {})

    def log_message(self, *_args):
        pass


class _Server(ThreadingHTTPServer):
    # Default TCP listen backlog (5) is too small for scenarios whose batches
    # fire a dozen+ truly parallel requests (e.g. MSP Ops' Overview bootstrap,
    # Inventory's Batch A firing 5 parallel GETs per user) — connections beyond
    # the backlog get reset, surfacing as random "Response is not valid JSON" /
    # BrokenPipeError failures unrelated to any scenario logic. Must be set as
    # a class attribute (not after construction) since TCPServer.__init__ calls
    # listen(request_queue_size) immediately. Scenarios only keep growing their
    # batch sizes, so give plenty of headroom.
    request_queue_size = 128


@contextmanager
def mock_api() -> Iterator[tuple[str, Counter]]:
    """Yields (base_url, hit counter keyed by (method, path))."""
    _Handler.hits = Counter()
    server = _Server(("127.0.0.1", 0), _Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        yield f"http://127.0.0.1:{server.server_address[1]}", _Handler.hits
    finally:
        server.shutdown()


def deep_merge(base: dict[str, Any], overrides: dict[str, Any]) -> dict[str, Any]:
    for key, value in overrides.items():
        if isinstance(value, dict) and isinstance(base.get(key), dict):
            deep_merge(base[key], value)
        else:
            base[key] = value
    return base


NO_THINK = {
    "think_time_min": 0, "think_time_max": 0, "batch_think_time_min": 0, "batch_think_time_max": 0,
}


def run_scenario(
    scenario: str, tmp_path: Path, base_url: str, overrides: dict[str, Any] | None = None,
    users: int = 1, env: dict[str, str] | None = None,
) -> tuple[subprocess.CompletedProcess, dict[str, dict[str, str]]]:
    """Run scenarios/api/<scenario>/locustfile.py headless with the shipped config plus *overrides*.

    Returns the finished process and the stats CSV rows keyed by request name.
    """
    locustfile = REPO / "scenarios" / "api" / scenario / "locustfile.py"
    users_csv = tmp_path / "users.csv"
    users_csv.write_text(
        "Email,Password,New Password\n" + "".join(f"u{i}@example.test,p,\n" for i in range(users)),
        encoding="utf-8",
    )
    cfg = yaml.safe_load((locustfile.parent / "config.yaml").read_text(encoding="utf-8"))
    cfg["api"] = {"base_url": base_url, "timeout_seconds": 10}
    deep_merge(cfg, {"load": {"users_csv": str(users_csv), "user_count": users, "iterations": 1, **NO_THINK}})
    deep_merge(cfg, overrides or {})
    config = tmp_path / "config.yaml"
    config.write_text(yaml.safe_dump(cfg), encoding="utf-8")

    proc = subprocess.run(
        [
            sys.executable, "-m", "locust", "-f", str(locustfile), "--headless",
            "--users", str(users), "--spawn-rate", str(users), "--run-time", "60s",
            "--csv", str(tmp_path / scenario), "--mc-config", str(config),
        ],
        capture_output=True, text=True, timeout=120, env={**_base_env(), **(env or {})},
    )
    stats = tmp_path / f"{scenario}_stats.csv"
    rows: dict[str, dict[str, str]] = {}
    if stats.exists():
        with open(stats, newline="", encoding="utf-8") as fh:
            rows = {r["Name"]: r for r in csv.DictReader(fh)}
    return proc, rows


def _base_env() -> dict[str, str]:
    import os

    # Keep the developer's own DAY2SDK_*/MCP_* keys out of test runs.
    return {k: v for k, v in os.environ.items() if not k.startswith(("DAY2SDK_", "MCP_"))}
