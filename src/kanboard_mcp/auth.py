"""Per-request authentication — the heart of the multi-tenant design.

Every tool call runs as the *calling employee*, never as a shared identity. The
caller's Kanboard credential arrives on each HTTP request; we parse it, build a
short-lived :class:`kanboard.Client` bound to that credential, and let Kanboard
enforce that user's permissions. Nothing is persisted and the token is never
logged.

Accepted credential schemes (checked in this order):

1. Explicit headers::

       X-Kanboard-Username: <kanboard username>
       X-Kanboard-Token:    <that user's personal API token>

2. HTTP Basic::

       Authorization: Basic base64("<username>:<token>")

3. Bearer carrying "username:token"::

       Authorization: Bearer <username>:<token>

For per-user identity use the employee's **personal** API token (Kanboard →
profile → API) with their real username. The app-wide ``jsonrpc`` token also
works but is admin-level and bypasses per-user permissions — avoid it here.

4. Google sign-in (only when configured, see :mod:`kanboard_mcp.config`)::

       Authorization: Bearer <token this server issued after Google sign-in>

   FastMCP's OAuth proxy has already verified that token before a tool runs.
   Each Kanboard call then carries the user's own Google access token, which
   Kanboard's McpAuth plugin checks with Google before running the call as
   the token's owner (see :mod:`kanboard_mcp.bridge`). Schemes 1–3 win when
   present, so existing header setups behave exactly as before.
"""

from __future__ import annotations

import base64
import binascii
from contextvars import ContextVar
from functools import lru_cache

import anyio
import kanboard
from fastmcp.server.dependencies import get_access_token, get_http_headers

from .bridge import BridgeError, Resolver, kanboard_password
from .config import OAuthSettings, get_settings

# Per-tool-call record that the usage log (``logs.ToolCallLog``) reads after
# the call: which Kanboard user it ran as, and how they authenticated. A dict
# (mutated, never re-set) so writes made deeper in the call are visible to the
# middleware that created it, across task and thread boundaries alike.
_call_record: ContextVar[dict | None] = ContextVar("kanboard_mcp_call_record", default=None)


def note_call(**fields: str) -> None:
    """Add ``fields`` to the current tool call's log record, if there is one."""
    record = _call_record.get()
    if record is not None:
        record.update(fields)


class AuthError(Exception):
    """Raised when a request carries no usable Kanboard credential."""


def request_headers() -> dict[str, str]:
    """Headers of the current HTTP request, *including* ``Authorization``.

    FastMCP's ``get_http_headers()`` strips ``Authorization`` by default (it is
    built for safe forwarding to downstream services). Here the Authorization
    header *is* the credential for the Basic and Bearer schemes, so it must be
    kept. All tools read headers through this function.
    """
    return get_http_headers(include={"authorization"})


def parse_credentials(headers: dict[str, str]) -> tuple[str, str]:
    """Extract ``(username, token)`` from request headers.

    ``headers`` keys are treated case-insensitively. Pure function — no I/O — so
    it is unit-testable without a live request.

    Raises:
        AuthError: if no recognised, well-formed credential is present.
    """
    h = {k.lower(): v for k, v in headers.items()}

    # 1. Explicit X-Kanboard-* headers.
    username = (h.get("x-kanboard-username") or "").strip()
    token = (h.get("x-kanboard-token") or "").strip()
    if username and token:
        return username, token

    # 2 & 3. Authorization header.
    authz = (h.get("authorization") or "").strip()
    if authz:
        scheme, _, value = authz.partition(" ")
        scheme = scheme.lower()
        value = value.strip()

        if scheme == "basic":
            try:
                decoded = base64.b64decode(value, validate=True).decode("utf-8")
            except (binascii.Error, UnicodeDecodeError) as exc:
                raise AuthError("Malformed HTTP Basic Authorization header.") from exc
            user, sep, tok = decoded.partition(":")
            if sep and user and tok:
                return user, tok
            raise AuthError('HTTP Basic credential must be "username:token".')

        if scheme == "bearer":
            user, sep, tok = value.partition(":")
            if sep and user and tok:
                return user, tok
            raise AuthError('Bearer credential must be "username:token".')

    raise AuthError(
        "No Kanboard credential found. Provide X-Kanboard-Username + X-Kanboard-Token, "
        "or an Authorization header (Basic base64(user:token), or Bearer user:token)."
    )


@lru_cache(maxsize=1)
def _resolver() -> Resolver:
    settings = get_settings()
    assert settings.oauth is not None
    return Resolver(base_url=settings.kanboard_base_url, timeout=settings.request_timeout)


def _verified_google_email(claims: dict, oauth: OAuthSettings) -> str:
    """The signed-in user's email, if verified and in an allowed domain."""
    email = (claims.get("email") or "").strip()
    verified = claims.get("email_verified") in (True, "true", "True")
    if not email or not verified:
        raise AuthError("Your Google account has no verified email address.")
    domain = email.rpartition("@")[2].lower()
    # hd is the Google Workspace that manages the account; a consumer Google
    # account can carry a verified address in a Workspace domain without it.
    profile = claims.get("google_user_data")
    if domain in oauth.allowed_domains and not profile:
        # FastMCP fetches it once per token and caches the token for 5 min
        # even if Google's userinfo call failed: say so, don't blame the user.
        raise AuthError("Couldn't read your Google Workspace domain from Google. Try again shortly.")
    hd = ((profile or {}).get("hd") or "").lower()
    if domain not in oauth.allowed_domains or hd not in oauth.allowed_domains:
        raise AuthError(
            f"{email} is not a Google Workspace account in a domain allowed to use this server."
        )
    return email


async def resolve_credentials(headers: dict[str, str]) -> tuple[str, str]:
    """``(username, password)`` for Kanboard: a header credential, else Google sign-in.

    Raises:
        AuthError: no usable credential, or the signed-in Google account maps
            to no Kanboard user.
    """
    username, password, _ = await _resolve(headers)
    return username, password


async def _resolve(headers: dict[str, str]) -> tuple[str, str, str | None]:
    """``(username, password, google sub or None)``; see :func:`resolve_credentials`."""
    try:
        username, token = parse_credentials(headers)
    except AuthError:
        oauth = get_settings().oauth
        access = get_access_token() if oauth is not None else None
        if access is None:
            raise
    else:
        note_call(user=username, auth="token")
        return username, token, None

    claims = access.claims or {}
    email = _verified_google_email(claims, oauth)
    note_call(user=email, auth="oauth")
    sub = str(claims.get("sub") or access.subject or "")
    try:
        username = await _resolver().username(sub, email, access.token)
    except BridgeError as exc:
        raise AuthError(str(exc)) from None
    note_call(user=username)
    # access.token is the live upstream Google access token (FastMCP refreshes
    # it); Kanboard verifies it with Google on every call.
    return username, kanboard_password(access.token), sub


def is_unauthorized(exc: Exception) -> bool:
    """True for the kanboard client's error on an HTTP 401 from Kanboard."""
    return str(exc).startswith("HTTP Error 401")


def make_client(username: str, password: str) -> kanboard.Client:
    """A short-lived :class:`kanboard.Client` acting as ``username``."""
    settings = get_settings()
    return kanboard.Client(
        url=settings.kanboard_url,
        username=username,
        password=password,
        timeout=settings.request_timeout,
        user_agent="kanboard-mcp",
    )


def client_from_headers(headers: dict[str, str]) -> kanboard.Client:
    """Build a per-request :class:`kanboard.Client` from header credentials."""
    return make_client(*parse_credentials(headers))


async def run(headers: dict[str, str], method: str, /, **params):
    """Call a Kanboard API ``method`` as the caller, off the event loop.

    Reads the credential from ``headers`` (already captured in the request
    context by the caller) or the verified Google sign-in, then runs the blocking JSON-RPC request in a worker
    thread so the async server stays responsive.

    Example:
        ``await run(headers, "create_task", project_id=1, title="Hi")``
    """
    username, password, sub = await _resolve(headers)
    client = make_client(username, password)

    def _call():
        with client:
            return getattr(client, method)(**params)

    try:
        return await anyio.to_thread.run_sync(_call)
    except kanboard.ClientError as exc:
        if sub is not None and is_unauthorized(exc):
            # A stale username mapping would otherwise keep failing (and count
            # towards Kanboard's login lockout) until the cache expires.
            _resolver().forget(sub)
        raise
