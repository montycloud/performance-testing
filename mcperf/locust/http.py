"""Sign-in, GET and JSON-RPC POST helpers for Locust's HttpSession (they rely
on catch_response=True).

Request names are prefixed with a section tag such as "[Auth]" or "[Inventory]";
mcperf.reporting groups report rows by that prefix.
"""

from __future__ import annotations

import json
import logging
from typing import Any

from mcperf.core.credentials import password_for
from mcperf.core.redact import redact_headers

_default_logger = logging.getLogger(__name__)


def signin(
    client,
    creds: dict[str, str],
    mc_debug_mode: bool,
    timeout: int,
    log: logging.Logger | None = None,
    auth_prefix: str = "[Auth]",
) -> tuple[str | None, str]:
    """POST /auth/signin then GET /auth/user. Returns (token, organization_id).

    token is None on failure; organization_id is "" if it could not be
    determined (either signin failed, or /auth/user didn't return one).
    """
    log = log or _default_logger
    email = creds.get("Email", "")

    with client.post(
        "/auth/signin",
        json={"Username": email, "Password": password_for(creds), "MC_DEBUG_MODE": mc_debug_mode},
        name=f"{auth_prefix} /auth/signin",
        catch_response=True,
        timeout=timeout,
    ) as resp:
        if resp.status_code != 200:
            resp.failure(f"HTTP {resp.status_code}")
            log.error("[%s] signin failed: HTTP %d — %s", email, resp.status_code, resp.text[:300])
            return None, ""
        try:
            data = resp.json() or {}
        except Exception:
            resp.failure("Signin response is not valid JSON")
            log.error("[%s] signin response is not JSON", email)
            return None, ""

        token = data.get("Token", "")
        if not token:
            resp.failure("Signin response missing Token")
            log.error("[%s] signin response missing 'Token' field", email)
            return None, ""

        resp.success()
        log.info("[%s] signed in successfully", email)

    body: dict[str, Any] = {}
    with client.get(
        "/auth/user",
        headers={"authorization": token},
        name=f"{auth_prefix} /auth/user",
        catch_response=True,
        timeout=timeout,
    ) as resp:
        if resp.status_code != 200:
            resp.failure(f"HTTP {resp.status_code}")
            log.error("[%s] GET /auth/user failed: HTTP %d", email, resp.status_code)
            return token, ""
        try:
            body = resp.json() or {}
            resp.success()
        except Exception:
            resp.failure("GET /auth/user response is not valid JSON")
            return token, ""

    org_id = body.get("OrganizationId", "")
    if not org_id:
        log.warning("[%s] GET /auth/user returned no OrganizationId", email)
    else:
        log.info("[%s] OrganizationId = %s", email, org_id)
    return token, org_id


def authenticated_get(
    client,
    token: str | None,
    path: str,
    name: str,
    timeout: int,
    log: logging.Logger | None = None,
    params: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """GET with the session token. Returns the parsed JSON body, or {} on error."""
    log = log or _default_logger
    headers: dict[str, str] = {"authorization": token} if token else {}

    body: dict[str, Any] = {}
    with client.get(
        path, headers=headers, params=params, name=name, catch_response=True, timeout=timeout,
    ) as resp:
        if resp.status_code >= 400:
            resp.failure(f"HTTP {resp.status_code}")
            log.warning("FAIL  %-60s  →  HTTP %d", name, resp.status_code)
        else:
            try:
                body = resp.json() or {}
                resp.success()
            except Exception:
                resp.failure("Response is not valid JSON")
                body = {}
    return body


def authenticated_post(
    client,
    token: str | None,
    path: str,
    name: str,
    timeout: int,
    log: logging.Logger | None = None,
    json_body: Any | None = None,
    bearer: bool = True,
) -> dict[str, Any]:
    """POST with the session token. Returns the parsed JSON body, or {} on error.

    *bearer* controls the auth header scheme: True (default) sends the standard
    "Bearer <token>" scheme (confirmed via curl for MSP Ops export). Some POST
    endpoints instead expect the same raw-token header as every GET call (e.g.
    Resource Drilldown's /org/resourcetags, /org/resourcetags_count — read-only
    "getTagList" queries that just can't fit their filters in a query string) —
    pass bearer=False for those.
    """
    log = log or _default_logger
    headers: dict[str, str] = {}
    if token:
        headers["authorization"] = f"Bearer {token}" if bearer else token

    body: dict[str, Any] = {}
    with client.post(
        path, json=json_body, headers=headers, name=name, catch_response=True, timeout=timeout,
    ) as resp:
        if resp.status_code >= 400:
            resp.failure(f"HTTP {resp.status_code}")
            log.warning("FAIL  %-60s  →  HTTP %d", name, resp.status_code)
        else:
            try:
                body = resp.json() or {}
                resp.success()
            except Exception:
                resp.failure("Response is not valid JSON")
                body = {}
    return body


def raw_header_get(
    client,
    headers: dict[str, str],
    path: str,
    name: str,
    timeout: int,
    log: logging.Logger | None = None,
    params: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """GET with caller-supplied headers (no session token), e.g. Day2SDK's x-api-key.

    On failure, logs the URL, params, redacted headers and a response snippet at
    WARNING so failures are debuggable from the log file, not just the stats CSV.
    """
    log = log or _default_logger
    body: dict[str, Any] = {}
    with client.get(
        path, headers=headers, params=params, name=name, catch_response=True, timeout=timeout,
    ) as resp:
        if resp.status_code >= 400:
            resp.failure(f"HTTP {resp.status_code}")
            log.warning(
                "FAIL  %-60s  →  HTTP %d\n"
                "    URL:      %s\n"
                "    Params:   %s\n"
                "    Headers:  %s\n"
                "    Response: %s",
                name, resp.status_code, resp.url, params or {},
                redact_headers(headers), resp.text[:1000],
            )
        else:
            try:
                body = resp.json() or {}
                resp.success()
            except Exception as exc:
                resp.failure(str(exc))
                if not resp.status_code:
                    # No HTTP response at all (connection reset/timeout). `path`
                    # has real IDs substituted, unlike `name`, which is a template.
                    log.warning(
                        "FAIL  %-60s  →  No HTTP response (connection/timeout error) — %s\n"
                        "    Path:   %s\n"
                        "    Params: %s",
                        name, exc, path, params or {},
                    )
                else:
                    log.warning(
                        "FAIL  %-60s  →  Response is not valid JSON (HTTP %d)\n"
                        "    URL:      %s\n"
                        "    Params:   %s\n"
                        "    Response: %s",
                        name, resp.status_code, resp.url, params or {}, resp.text[:1000],
                    )
                body = {}
    return body


def raw_header_post_jsonrpc(
    client,
    headers: dict[str, str],
    path: str,
    tool_name: str,
    arguments: dict[str, Any],
    name: str,
    timeout: int,
    request_id: int = 1,
    log: logging.Logger | None = None,
) -> dict[str, Any]:
    """POST a JSON-RPC 2.0 `tools/call` body (the MCP protocol) with
    caller-supplied headers (e.g. x-api-key/authorization, no session token).

    The server answers either a plain JSON body or a single-shot SSE body
    (`event: message` / `data: {...}`); both are parsed the same way (see
    `_parse_jsonrpc_envelope`). A top-level JSON-RPC `error`, or
    `result.isError: true`, counts as a Locust failure.

    Returns the parsed `result.structuredContent` dict, or {} on any failure.
    On failure, logs the URL, tool/arguments, redacted headers and a response
    snippet at WARNING, same style as raw_header_get.
    """
    log = log or _default_logger
    payload = {
        "jsonrpc": "2.0",
        "id": request_id,
        "method": "tools/call",
        "params": {"name": tool_name, "arguments": arguments},
    }
    post_headers = {**headers, "Accept": "application/json, text/event-stream"}

    body: dict[str, Any] = {}
    with client.post(
        path, json=payload, headers=post_headers, name=name, catch_response=True, timeout=timeout,
    ) as resp:
        if resp.status_code >= 400:
            resp.failure(f"HTTP {resp.status_code}")
            log.warning(
                "FAIL  %-60s  →  HTTP %d\n"
                "    URL:      %s\n"
                "    Tool:     %s %s\n"
                "    Headers:  %s\n"
                "    Response: %s",
                name, resp.status_code, resp.url, tool_name, arguments,
                redact_headers(post_headers), resp.text[:1000],
            )
            return body

        try:
            envelope = _parse_jsonrpc_envelope(resp.text, resp.headers.get("Content-Type", ""))
        except Exception as exc:
            resp.failure(f"Could not parse response: {exc}")
            log.warning(
                "FAIL  %-60s  →  Unparseable response (HTTP %d) — %s\n"
                "    URL:      %s\n"
                "    Response: %s",
                name, resp.status_code, exc, resp.url, resp.text[:1000],
            )
            return body

        error = envelope.get("error")
        result = envelope.get("result") or {}
        if error is not None:
            resp.failure(f"JSON-RPC error: {error}")
            log.warning("FAIL  %-60s  →  JSON-RPC error: %s", name, error)
            return body
        if result.get("isError"):
            resp.failure("JSON-RPC result.isError is true")
            log.warning("FAIL  %-60s  →  result.isError=true: %s", name, result)
            return body

        resp.success()
        body = result.get("structuredContent") or {}
    return body


def _parse_jsonrpc_envelope(text: str, content_type: str) -> dict[str, Any]:
    """Parse a JSON-RPC envelope from either a plain JSON body or a
    single-shot SSE body (`event: message` / `data: {...}` lines), returning
    the decoded `data:` payload. Not a streaming/long-lived SSE reader --
    MCP's tools/call answers with exactly one event per request.
    """
    is_sse = "text/event-stream" in content_type or text.lstrip().startswith(("event:", "data:"))
    if not is_sse:
        return json.loads(text)

    data_line: str | None = None
    for line in text.splitlines():
        if line.startswith("data:"):
            data_line = line[len("data:"):].strip()
    if data_line is None:
        raise ValueError("SSE body has no 'data:' line")
    return json.loads(data_line)
