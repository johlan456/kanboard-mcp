"""FastMCP server entry point.

Serves the Kanboard tools over streamable HTTP so many clients (Claude Code,
Claude Desktop, claude.ai connectors) can share one deployed instance. Each
request authenticates as its own user — by header credential, or by Google
sign-in when configured. See :mod:`kanboard_mcp.auth`.
"""

from __future__ import annotations

import logging

import uvicorn
from fastmcp import FastMCP
from fastmcp.server.auth.middleware import RequireAuthMiddleware
from fastmcp.server.auth.providers.google import GoogleProvider
from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.routing import Route
from starlette.types import ASGIApp, Receive, Scope, Send

from . import __version__
from .auth import AuthError, parse_credentials
from .config import OAuthSettings, Settings, get_settings
from .logs import ToolCallLog, log_rejected_request
from .tools import register_tools

logger = logging.getLogger("kanboard_mcp")

MCP_PATH = "/mcp"

INSTRUCTIONS = """\
Tools to read and manage a self-hosted Kanboard instance. Every call runs as the
authenticated user, so results and permissions are scoped to that person. Use
`whoami` to confirm identity, `list_my_projects`/`get_board` to orient (or
`get_my_dashboard` for the user's own tasks), then the task, subtask, comment,
tag, and link tools. Column and swimlane ids for `move_task` come from
`get_board` (swimlane is optional there — omit it to keep the card's current
lane); card colours for `create_task`/`update_task` come from
`get_task_colors`. Resolve people to ids with `get_assignable_users`. Closing a task
(`close_task`) is separate from moving it to the Done column. Team-project
creation and some board-structure changes may require a manager/admin role —
Kanboard enforces this server-side.
"""


def build_auth(oauth: OAuthSettings) -> GoogleProvider:
    """FastMCP's OAuth proxy in front of Google, for the "Connect" button.

    MCP clients register with this server (dynamic client registration) and
    are sent to Google to sign in; the server then issues them its own token.
    Client registrations and upstream tokens are kept, encrypted, under
    ``FASTMCP_HOME`` — mount it on a volume so restarts don't sign people out.
    """
    extra = {"hd": oauth.allowed_domains[0]} if len(oauth.allowed_domains) == 1 else None
    # GoogleProvider's own defaults (offline access, consent prompt) are kept:
    # merged under ours.
    return GoogleProvider(
        client_id=oauth.google_client_id,
        client_secret=oauth.google_client_secret,
        base_url=oauth.public_base_url,
        required_scopes=["openid", "email"],
        jwt_signing_key=oauth.jwt_signing_key,
        allowed_client_redirect_uris=(
            list(oauth.allowed_redirect_uris) if oauth.allowed_redirect_uris else None
        ),
        # Google's tokeninfo is called on every request otherwise.
        cache_ttl_seconds=300,
        # Refresh the Google token a minute early, so Kanboard (which checks it
        # with Google again) never sees one that expired in between.
        token_expiry_threshold_seconds=60,
        # Only shows that domain's accounts in Google's chooser. Cosmetic: the
        # domain is enforced on every tool call (auth._verified_google_email).
        extra_authorize_params=extra,
    )


def build_server(settings: Settings | None = None) -> FastMCP:
    """Construct the FastMCP server with all tools registered."""
    oauth = settings.oauth if settings is not None else None
    mcp = FastMCP(
        name="kanboard-mcp",
        instructions=INSTRUCTIONS,
        auth=build_auth(oauth) if oauth is not None else None,
    )
    mcp.add_middleware(ToolCallLog())
    register_tools(mcp)

    @mcp.custom_route("/health", methods=["GET"])
    async def health(request: Request) -> JSONResponse:
        """Liveness probe for Docker HEALTHCHECK / tunnel monitoring.

        Unauthenticated and does not touch Kanboard: it answers "is the MCP
        server process up", nothing more.
        """
        return JSONResponse({"status": "ok", "service": "kanboard-mcp", "version": __version__})

    return mcp


def has_header_credentials(scope: Scope) -> bool:
    """True if the request carries a credential :func:`parse_credentials` accepts."""
    headers = {k.decode("latin-1"): v.decode("latin-1") for k, v in scope.get("headers", [])}
    try:
        parse_credentials(headers)
    except AuthError:
        return False
    return True


class HeaderCredentialBypass:
    """The ``/mcp`` endpoint when Google sign-in is on.

    FastMCP guards ``/mcp`` with ``RequireAuthMiddleware``, which only knows
    OAuth bearer tokens and would answer 401 to every header-credential
    client. Requests that carry a header credential (X-Kanboard-*, Basic, or
    ``Bearer user:token``) go straight to the MCP app instead, exactly as
    without OAuth: Kanboard checks that credential on every call. Everything
    else, including requests with no credential (which is how a client
    discovers it must sign in), goes through the OAuth guard.

    Safe because a tool call only falls back to the signed-in identity when
    no header credential parses (``auth.resolve_credentials``), and this class
    sends exactly those requests through the guard.
    """

    def __init__(self, guarded: RequireAuthMiddleware) -> None:
        self.guarded = guarded
        self.unguarded: ASGIApp = guarded.app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] == "http" and has_header_credentials(scope):
            await self.unguarded(scope, receive, send)
            return

        async def send_and_log(message) -> None:
            if message["type"] == "http.response.start" and message["status"] == 401:
                log_rejected_request(scope)
            await send(message)

        await self.guarded(scope, receive, send_and_log)


def build_app(settings: Settings):
    """The ASGI app: MCP at ``/mcp``, ``/health``, and OAuth routes if enabled."""
    mcp = build_server(settings)
    # Stateless: no MCP session state is kept between requests (credentials
    # arrive per request), so nothing can accumulate server-side.
    app = mcp.http_app(path=MCP_PATH, stateless_http=True)
    if settings.oauth is not None:
        for route in app.router.routes:
            if (
                isinstance(route, Route)
                and route.path == MCP_PATH
                and isinstance(route.app, RequireAuthMiddleware)
            ):
                route.app = HeaderCredentialBypass(route.app)
                break
        else:  # FastMCP changed how it guards /mcp: re-check this seam.
            raise RuntimeError(f"No OAuth-guarded {MCP_PATH} route found to adapt")
    return app


def redact_query_strings(record: logging.LogRecord) -> bool:
    """Drop query strings from uvicorn access lines: the OAuth callback's
    carries Google authorization codes."""
    args = record.args
    if isinstance(args, tuple) and len(args) >= 3 and isinstance(args[2], str):
        path = args[2].split("?", 1)[0]
        record.args = (*args[:2], path, *args[3:])
    return True


def main() -> None:
    """Console-script entry point: validate config, then serve over HTTP."""
    settings = get_settings()  # raises if KANBOARD_URL is unset — fail fast.
    logging.basicConfig(
        level=settings.log_level,
        format="%(asctime)s %(levelname)s %(name)s %(message)s",
    )
    logger.info(
        "Starting kanboard-mcp %s on http://%s:%s%s (Kanboard: %s, Google sign-in: %s)",
        __version__,
        settings.host,
        settings.port,
        MCP_PATH,
        settings.kanboard_url,
        "on" if settings.oauth else "off",
    )
    logging.getLogger("uvicorn.access").addFilter(redact_query_strings)
    uvicorn.run(
        build_app(settings),
        host=settings.host,
        port=settings.port,
        log_level=settings.log_level.lower(),
        lifespan="on",
        timeout_graceful_shutdown=2,
    )


if __name__ == "__main__":
    main()
