"""The /mcp endpoint with Google sign-in on: header credentials bypass the
OAuth guard, everything else goes through it.

Like test_request_headers, this leans on FastMCP internals (the guarded /mcp
Route): build_app raises if they move, and these tests say so loudly.
"""

from __future__ import annotations

import base64

import pytest
from conftest import OAUTH_ENV
from fastmcp.server.auth.middleware import RequireAuthMiddleware
from starlette.routing import Route

from kanboard_mcp.config import load_settings
from kanboard_mcp.server import MCP_PATH, HeaderCredentialBypass, build_app, has_header_credentials


def _scope(headers: dict[str, str]) -> dict:
    return {
        "type": "http",
        "headers": [(k.lower().encode(), v.encode()) for k, v in headers.items()],
    }


def _mcp_route(app) -> Route:
    return next(r for r in app.router.routes if isinstance(r, Route) and r.path == MCP_PATH)


def test_oauth_app_wraps_mcp_route():
    app = build_app(load_settings(OAUTH_ENV))
    endpoint = _mcp_route(app).app
    assert isinstance(endpoint, HeaderCredentialBypass)
    assert isinstance(endpoint.guarded, RequireAuthMiddleware)
    paths = {getattr(r, "path", None) for r in app.router.routes}
    assert {"/health", "/authorize", "/token", "/register", "/auth/callback"} <= paths


def test_plain_app_has_no_oauth():
    app = build_app(load_settings({"KANBOARD_URL": "http://k/jsonrpc.php"}))
    assert not isinstance(_mcp_route(app).app, HeaderCredentialBypass | RequireAuthMiddleware)
    assert "/authorize" not in {getattr(r, "path", None) for r in app.router.routes}


@pytest.mark.parametrize(
    "headers, expected",
    [
        ({"X-Kanboard-Username": "a", "X-Kanboard-Token": "t"}, True),
        ({"Authorization": "Basic " + base64.b64encode(b"a:t").decode()}, True),
        ({"Authorization": "Bearer a:t"}, True),
        ({"Authorization": "Bearer eyJhbGciOi.eyJzdWIiOi.sig"}, False),  # OAuth token
        ({"X-Kanboard-Username": "a"}, False),
        ({}, False),
    ],
)
def test_has_header_credentials(headers, expected):
    assert has_header_credentials(_scope(headers)) is expected


@pytest.mark.anyio
@pytest.mark.parametrize(
    "headers, route",
    [
        ({"X-Kanboard-Username": "a", "X-Kanboard-Token": "t"}, "unguarded"),
        ({"Authorization": "Bearer a:t"}, "unguarded"),
        ({"Authorization": "Bearer oauth-token"}, "guarded"),
        ({}, "guarded"),
    ],
)
async def test_bypass_dispatch(headers, route):
    hits = []

    async def unguarded(scope, receive, send):
        hits.append("unguarded")

    class Guard(RequireAuthMiddleware):
        async def __call__(self, scope, receive, send):
            hits.append("guarded")

    bypass = HeaderCredentialBypass(Guard(unguarded, []))
    await bypass(_scope(headers), None, None)
    assert hits == [route]


# --- The real app over HTTP --------------------------------------------------

LIST_TOOLS = {"jsonrpc": "2.0", "id": 1, "method": "tools/list"}
MCP_HEADERS = {"Accept": "application/json, text/event-stream"}


def _client(env):
    from starlette.testclient import TestClient

    return TestClient(build_app(load_settings(env)))


def test_http_no_credential_gets_oauth_challenge(caplog):
    import logging

    caplog.set_level(logging.INFO)
    with _client(OAUTH_ENV) as client:
        r = client.post(MCP_PATH, json=LIST_TOOLS, headers=MCP_HEADERS)
    assert r.status_code == 401
    assert 'resource_metadata="https://mcp.example.com/.well-known/oauth-protected-resource/mcp"' in (
        r.headers["www-authenticate"]
    )
    assert any("auth_rejected reason=missing" in m for m in caplog.messages)


def test_http_invalid_bearer_rejected(caplog):
    import logging

    caplog.set_level(logging.INFO)
    with _client(OAUTH_ENV) as client:
        r = client.post(
            MCP_PATH, json=LIST_TOOLS, headers={**MCP_HEADERS, "Authorization": "Bearer not.a.jwt"}
        )
    assert r.status_code == 401
    assert "invalid_token" in r.headers["www-authenticate"]
    assert any("auth_rejected reason=invalid" in m for m in caplog.messages)


@pytest.mark.parametrize(
    "creds",
    [
        {"X-Kanboard-Username": "a", "X-Kanboard-Token": "t"},
        {"Authorization": "Basic " + base64.b64encode(b"a:t").decode()},
        {"Authorization": "Bearer a:t"},
    ],
)
def test_http_header_credentials_bypass_oauth(creds):
    with _client(OAUTH_ENV) as client:
        r = client.post(MCP_PATH, json=LIST_TOOLS, headers={**MCP_HEADERS, **creds})
    assert r.status_code == 200
    assert "whoami" in r.text


def test_http_crafted_traceparent_is_fast():
    """CVE-2026-126360: opentelemetry-api < 1.45.2 matched ``traceparent`` with
    a regex that backtracks quadratically, and the MCP SDK parses ``_meta``'s
    on every request. Any ``Bearer user:token`` reaches it without a real
    credential, so 200 KB stalled the whole server for minutes."""
    import time

    traceparent = "00-" + "a" * 32 + "-" + "b" * 16 + "-01-" + " " * 200_000 + "\nx"
    body = {**LIST_TOOLS, "params": {"_meta": {"traceparent": traceparent}}}
    with _client(OAUTH_ENV) as client:
        start = time.perf_counter()
        r = client.post(MCP_PATH, json=body, headers={**MCP_HEADERS, "Authorization": "Bearer a:t"})
        elapsed = time.perf_counter() - start
    assert r.status_code == 200
    assert elapsed < 5, f"crafted traceparent took {elapsed:.1f}s"


def test_http_without_oauth_is_open_as_before():
    with _client({"KANBOARD_URL": "http://k/jsonrpc.php"}) as client:
        r = client.post(MCP_PATH, json=LIST_TOOLS, headers=MCP_HEADERS)
        assert client.get("/authorize").status_code == 404
    assert r.status_code == 200


def test_access_log_query_strings_redacted():
    import logging

    from kanboard_mcp.server import redact_query_strings

    record = logging.LogRecord(
        "uvicorn.access", logging.INFO, "", 0, '%s - "%s %s HTTP/%s" %d',
        ("1.2.3.4:5", "GET", "/auth/callback?code=SECRET&state=x", "1.1", 302), None,
    )
    assert redact_query_strings(record)
    assert "SECRET" not in record.getMessage()
    assert "/auth/callback" in record.getMessage()
