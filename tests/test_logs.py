"""Usage log: one line per tool call, never a credential or argument."""

from __future__ import annotations

import logging

import pytest
from conftest import http_request
from fastmcp import Client, FastMCP

from kanboard_mcp import auth, tools
from kanboard_mcp.logs import ToolCallLog, format_line

TOKEN = "TOKEN-MUST-NOT-LEAK"
ARG = "CLIENT-DATA-MUST-NOT-LEAK"


class FakeKanboard:
    """Stands in for kanboard.Client; remembers nothing it is given."""

    def __init__(self, username: str, password: str) -> None:
        self.username = username

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def get_me(self):
        return {"id": 1, "username": self.username}

    def create_task(self, **params):
        return 7

    def create_comment(self, **params):
        return 8


def _server() -> FastMCP:
    mcp = FastMCP("test")
    mcp.add_middleware(ToolCallLog())
    tools.register_tools(mcp)
    return mcp


def _lines(caplog) -> list[str]:
    return [r.getMessage() for r in caplog.records if r.name == "kanboard_mcp.calls"]


@pytest.fixture
def kanboard(monkeypatch, settings):
    settings({"KANBOARD_URL": "http://kanboard.test/jsonrpc.php"})
    monkeypatch.setattr(auth, "make_client", FakeKanboard)


@pytest.mark.anyio
async def test_one_line_per_call_without_secrets(kanboard, caplog):
    caplog.set_level(logging.DEBUG)
    headers = {
        "X-Kanboard-Username": "alice",
        "X-Kanboard-Token": TOKEN,
        "Authorization": f"Basic {TOKEN}",
        "User-Agent": "claude-code/9.9",
    }
    with http_request(headers):
        async with Client(_server()) as client:
            await client.call_tool("create_task", {"project_id": 1, "title": ARG, "description": ARG})
            # add_comment makes two Kanboard calls (get_me + create_comment) — still one line.
            await client.call_tool("add_comment", {"task_id": 7, "content": ARG})

    lines = _lines(caplog)
    assert len(lines) == 2
    assert lines[0].startswith("tool_call user=alice auth=token tool=create_task result=ok ms=")
    assert lines[1].startswith("tool_call user=alice auth=token tool=add_comment result=ok ms=")
    everything = "\n".join(r.getMessage() for r in caplog.records)
    assert TOKEN not in everything
    assert ARG not in everything


@pytest.mark.anyio
async def test_failed_auth_logged_with_reason(kanboard, caplog):
    caplog.set_level(logging.INFO)
    with http_request({"X-Kanboard-Username": "alice"}):  # token missing
        async with Client(_server()) as client:
            with pytest.raises(Exception, match="No Kanboard credential"):
                await client.call_tool("get_task", {"task_id": 1})

    (line,) = _lines(caplog)
    assert "user=- " in line
    assert "tool=get_task result=AuthError" in line
    assert 'reason="No Kanboard credential found.' in line


@pytest.mark.anyio
async def test_kanboard_error_logged_by_class(monkeypatch, settings, caplog):
    import kanboard

    settings({"KANBOARD_URL": "http://kanboard.test/jsonrpc.php"})

    class Refusing(FakeKanboard):
        def get_me(self):
            raise kanboard.ClientError("HTTP Error 401: Unauthorized")

    monkeypatch.setattr(auth, "make_client", Refusing)
    caplog.set_level(logging.INFO)
    with http_request({"Authorization": f"Bearer bob:{TOKEN}"}):
        async with Client(_server()) as client:
            with pytest.raises(Exception, match="401"):
                await client.call_tool("whoami", {})
    (line,) = _lines(caplog)
    assert "user=bob auth=token tool=whoami result=ClientError" in line
    assert 'reason="Kanboard refused the credential"' in line
    assert TOKEN not in line


def test_format_line_quotes_unsafe_values():
    line = format_line("e", a="plain", b="two words", c='x"\ny', d=None)
    assert line == 'e a=plain b="two words" c="x\\"\\ny"'


@pytest.mark.anyio
async def test_google_token_never_logged(monkeypatch, settings, caplog):
    from conftest import OAUTH_ENV
    from fastmcp.server.auth.auth import AccessToken

    google_token = "ya29.GOOGLE-TOKEN-MUST-NOT-LEAK"
    settings(OAUTH_ENV)
    monkeypatch.setattr(auth, "make_client", FakeKanboard)

    async def username(self, sub, email, access_token):
        return "alice"

    monkeypatch.setattr(auth.Resolver, "username", username)
    monkeypatch.setattr(
        auth,
        "get_access_token",
        lambda: AccessToken(
            token=google_token,
            client_id="g",
            scopes=[],
            claims={
                "sub": "g",
                "email": "alice@example.com",
                "email_verified": True,
                "google_user_data": {"hd": "example.com"},
            },
        ),
    )
    caplog.set_level(logging.DEBUG)
    with http_request({"Authorization": "Bearer eyJ.fastmcp.jwt"}):
        async with Client(_server()) as client:
            await client.call_tool("create_task", {"project_id": 1, "title": ARG})

    (line,) = _lines(caplog)
    assert line.startswith("tool_call user=alice auth=oauth tool=create_task result=ok")
    everything = "\n".join(r.getMessage() for r in caplog.records)
    assert google_token not in everything
    assert "mcp-google." not in everything
    assert ARG not in everything
