"""One usage line per tool call: who, what, how it went, from which client.

Example (``key=value``, so ``grep``/Loki can count users per day)::

    tool_call user=alice auth=token tool=get_board result=ok ms=84 client=claude-code/2.1.3

Never logged: the token or pass, the ``Authorization`` header, tool arguments
and results (cards can hold client data). ``reason`` is set only for failed
authentication, and holds this server's own message, which never contains a
credential.
"""

from __future__ import annotations

import json
import logging
import re
import time

import kanboard
from fastmcp.exceptions import ToolError
from fastmcp.server.middleware import Middleware, MiddlewareContext

from .auth import AuthError, _call_record, is_unauthorized, request_headers

logger = logging.getLogger("kanboard_mcp.calls")

_BARE = re.compile(r"^[A-Za-z0-9._@:/+\-]{1,200}$")


def _value(v: object) -> str:
    """Render one value: bare if safe, else JSON-quoted (escapes newlines/quotes)."""
    s = str(v)
    if _BARE.match(s):
        return s
    return json.dumps(s[:200])


def format_line(event: str, **fields: object) -> str:
    """``event k=v k=v`` with ``None`` fields dropped."""
    parts = [event]
    parts += [f"{k}={_value(v)}" for k, v in fields.items() if v is not None]
    return " ".join(parts)


def _client(context: MiddlewareContext) -> str | None:
    """The MCP client: ``initialize`` clientInfo if the session has it, else User-Agent.

    Stateless HTTP starts a fresh session per request, so a tool call usually
    has no clientInfo and the User-Agent is what's left.
    """
    ctx = context.fastmcp_context
    try:
        params = ctx.session.client_params if ctx is not None else None
    except (RuntimeError, AttributeError):
        params = None
    info = getattr(params, "client_info", None)
    if info is not None and getattr(info, "name", None):
        return f"{info.name}/{info.version}" if info.version else info.name
    return request_headers().get("user-agent")


def _failure(exc: BaseException) -> tuple[str, str | None]:
    """``(error class, reason)`` for a failed call; FastMCP may wrap the original."""
    root = exc
    if isinstance(exc, ToolError) and exc.__cause__ is not None:
        root = exc.__cause__
    if isinstance(root, AuthError):
        reason = str(root)
    elif isinstance(root, kanboard.ClientError) and is_unauthorized(root):
        reason = "Kanboard refused the credential"
    else:
        reason = None
    return type(root).__name__, reason


class ToolCallLog(Middleware):
    """Writes :func:`format_line` ``tool_call`` lines at INFO, one per tool call."""

    async def on_call_tool(self, context: MiddlewareContext, call_next):
        record: dict[str, str] = {}
        token = _call_record.set(record)
        start = time.perf_counter()
        result, reason = "ok", None
        try:
            outcome = await call_next(context)
            if getattr(outcome, "is_error", False):
                result = "error"
            return outcome
        except Exception as exc:
            result, reason = _failure(exc)
            raise
        finally:
            _call_record.reset(token)
            logger.info(
                format_line(
                    "tool_call",
                    user=record.get("user", "-"),
                    auth=record.get("auth"),
                    tool=getattr(context.message, "name", None),
                    result=result,
                    ms=round((time.perf_counter() - start) * 1000),
                    client=_client(context),
                    reason=reason,
                )
            )


def log_rejected_request(scope) -> None:
    """An ``auth_rejected`` line for a request the OAuth guard answered with 401.

    ``reason=missing`` is normal once per connection (that's how a client
    learns it must sign in); ``reason=invalid`` means a token was sent and
    refused (expired, revoked, or not ours).
    """
    headers = {k.decode("latin-1").lower(): v.decode("latin-1") for k, v in scope.get("headers", [])}
    has_bearer = headers.get("authorization", "")[:7].lower() == "bearer "
    logger.info(
        format_line(
            "auth_rejected",
            reason="invalid" if has_bearer else "missing",
            client=headers.get("user-agent"),
        )
    )
