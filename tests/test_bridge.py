"""The MCP side of the Kanboard McpAuth plugin protocol.

The password prefix and the resolve request body are shared with the PHP
side (kanboard-plugin/McpAuth/GoogleToken.php, McpResolveController.php):
change both together.
"""

from __future__ import annotations

import io
import json
import urllib.error

import pytest

from kanboard_mcp import bridge
from kanboard_mcp.bridge import BridgeError, Resolver, kanboard_password


def test_password_carries_the_google_token():
    assert kanboard_password("ya29.abc") == "mcp-google.ya29.abc"


def test_resolver_url():
    r = Resolver("http://kanboard/")
    assert r.url == "http://kanboard/?controller=McpResolveController&action=resolve&plugin=McpAuth"


class _Response(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


def test_fetch_posts_only_the_token(monkeypatch):
    sent = {}

    def urlopen(req, timeout):
        sent["url"], sent["body"] = req.full_url, json.loads(req.data)
        return _Response(b'{"username": "alice"}')

    monkeypatch.setattr(bridge.urllib.request, "urlopen", urlopen)
    assert Resolver("http://kanboard/")._fetch("a@example.com", "ya29.tok") == "alice"
    assert sent["body"] == {"access_token": "ya29.tok"}
    assert "ya29.tok" not in sent["url"]


@pytest.mark.parametrize(
    "code, message",
    [
        (401, "did not accept"),
        (403, "two-factor"),
        (404, "Sign in to Kanboard with Google once"),
        (409, "More than one"),
        (500, "HTTP 500"),
    ],
)
def test_fetch_errors_are_readable(monkeypatch, code, message):
    def urlopen(req, timeout):
        raise urllib.error.HTTPError(req.full_url, code, "x", {}, None)

    monkeypatch.setattr(bridge.urllib.request, "urlopen", urlopen)
    with pytest.raises(BridgeError, match=message) as info:
        Resolver("http://kanboard/")._fetch("a@example.com", "ya29.tok")
    assert "ya29.tok" not in str(info.value)


@pytest.mark.anyio
async def test_resolver_caches_per_google_account(monkeypatch):
    calls = []

    def fake_fetch(self, email, token):
        calls.append(token)
        return "alice"

    monkeypatch.setattr(Resolver, "_fetch", fake_fetch)
    r = Resolver("http://kanboard/")
    assert await r.username("sub-1", "a@example.com", "t1") == "alice"
    assert await r.username("sub-1", "a@example.com", "t2") == "alice"
    assert await r.username("sub-2", "b@example.com", "t3") == "alice"
    assert calls == ["t1", "t3"]


@pytest.mark.anyio
async def test_resolver_does_not_cache_failures(monkeypatch):
    calls = []

    def failing(self, email, token):
        calls.append(token)
        raise BridgeError("nope")

    monkeypatch.setattr(Resolver, "_fetch", failing)
    r = Resolver("http://kanboard/")
    for _ in range(2):
        with pytest.raises(BridgeError):
            await r.username("s", "a@example.com", "t")
    assert len(calls) == 2


def test_forget_drops_cache_entry():
    r = Resolver("http://kanboard/")
    r._cache["s"] = (float("inf"), "alice")
    r.forget("s")
    r.forget("missing")
    assert r._cache == {}
