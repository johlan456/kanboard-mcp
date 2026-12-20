"""Shared fixtures."""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager

import pytest
from fastmcp.server import dependencies
from starlette.requests import Request

from kanboard_mcp import auth, config

OAUTH_ENV = {
    "KANBOARD_URL": "http://kanboard.test/jsonrpc.php",
    "GOOGLE_CLIENT_ID": "cid.apps.googleusercontent.com",
    "GOOGLE_CLIENT_SECRET": "gsecret",
    "PUBLIC_BASE_URL": "https://mcp.example.com/",
    "OAUTH_ALLOWED_DOMAINS": "Example.com, @other.org",
    "OAUTH_JWT_SIGNING_KEY": "j" * 40,
}


@contextmanager
def http_request(headers: dict[str, str]) -> Iterator[None]:
    """Simulate an in-flight HTTP request carrying ``headers``."""
    scope = {
        "type": "http",
        "http_version": "1.1",
        "method": "POST",
        "scheme": "http",
        "path": "/mcp",
        "raw_path": b"/mcp",
        "query_string": b"",
        "headers": [(k.lower().encode("latin-1"), v.encode("latin-1")) for k, v in headers.items()],
        "client": ("127.0.0.1", 12345),
        "server": ("127.0.0.1", 8000),
        "root_path": "",
    }
    token = dependencies._current_http_request.set(Request(scope))
    try:
        yield
    finally:
        dependencies._current_http_request.reset(token)


@pytest.fixture(autouse=True)
def fastmcp_home(monkeypatch, tmp_path):
    """Keep the OAuth proxy's state store out of the real home directory."""
    import fastmcp

    monkeypatch.setattr(fastmcp.settings, "home", tmp_path)


@pytest.fixture
def settings(monkeypatch):
    """Install settings for the test; returns a setter taking an env dict."""

    def install(env: dict[str, str]) -> config.Settings:
        s = config.load_settings(env)
        monkeypatch.setattr(auth, "get_settings", lambda: s)
        auth._resolver.cache_clear()
        return s

    yield install
    auth._resolver.cache_clear()
