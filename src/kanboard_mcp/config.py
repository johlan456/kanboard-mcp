"""Server configuration — read once at startup from the environment.

Deliberately holds NO Kanboard credentials. Credentials are per-user and arrive
on each request (see :mod:`kanboard_mcp.auth`). The only Kanboard-related value
here is the URL of the JSON-RPC endpoint, which is the same for everyone.

Optional Google sign-in (``GOOGLE_CLIENT_ID`` set) adds the OAuth settings.
Those hold no Kanboard credential either: Kanboard checks each signed-in
user's own Google token itself (see :mod:`kanboard_mcp.bridge`).
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from functools import lru_cache

MIN_KEY_LENGTH = 32

DEFAULT_REDIRECT_URIS = (
    "https://claude.ai/api/mcp/auth_callback",
    "https://claude.com/api/mcp/auth_callback",
    "http://localhost:*",
    "http://127.0.0.1:*",
)
"""MCP client redirect URIs allowed when OAUTH_ALLOWED_REDIRECT_URIS is unset:
Claude's connector callback and local clients (Claude Code). Open dynamic
client registration plus any redirect would let anyone who tricks a teammate
through the consent screens receive a token that acts as them."""


@dataclass(frozen=True)
class OAuthSettings:
    """Google sign-in settings. Present only when ``GOOGLE_CLIENT_ID`` is set."""

    google_client_id: str
    google_client_secret: str = field(repr=False)
    public_base_url: str
    """Public URL of this server without ``/mcp``, e.g. ``https://mcp.example.com``."""

    allowed_domains: tuple[str, ...]
    """Email domains allowed to sign in, lower-case, e.g. ``("example.com",)``."""

    jwt_signing_key: str = field(repr=False)
    """Signs the tokens this server issues to MCP clients, and (derived) encrypts
    the OAuth state on disk. Required: FastMCP's default derives it from the
    Google client secret, which Kanboard's config also holds."""

    allowed_redirect_uris: tuple[str, ...] | None = DEFAULT_REDIRECT_URIS
    """MCP client redirect URI patterns (wildcards allowed). ``None`` (from
    ``OAUTH_ALLOWED_REDIRECT_URIS=*``): any, behind the consent screen."""


@dataclass(frozen=True)
class Settings:
    """Process-wide settings resolved from environment variables."""

    kanboard_url: str
    """Kanboard JSON-RPC endpoint, e.g. ``https://kanboard.example.com/jsonrpc.php``."""

    host: str
    port: int
    log_level: str
    request_timeout: int
    """Per-request timeout (seconds) for calls to Kanboard."""

    oauth: OAuthSettings | None = None
    """Google sign-in, or ``None`` for header credentials only."""

    @property
    def kanboard_base_url(self) -> str:
        """Kanboard's web root, derived from the JSON-RPC URL."""
        url = self.kanboard_url
        url = url.removesuffix("jsonrpc.php")
        return url.rstrip("/") + "/"


def _load_oauth(e) -> OAuthSettings | None:
    client_id = (e.get("GOOGLE_CLIENT_ID") or "").strip()
    if not client_id:
        return None

    def required(name: str) -> str:
        value = (e.get(name) or "").strip()
        if not value:
            raise ValueError(f"{name} is required when GOOGLE_CLIENT_ID is set (Google sign-in)")
        return value

    domains = tuple(
        d.strip().lower().lstrip("@")
        for d in required("OAUTH_ALLOWED_DOMAINS").split(",")
        if d.strip()
    )
    if not domains:
        raise ValueError("OAUTH_ALLOWED_DOMAINS must list at least one email domain")

    redirects = tuple(
        u.strip() for u in (e.get("OAUTH_ALLOWED_REDIRECT_URIS") or "").split(",") if u.strip()
    )
    signing_key = required("OAUTH_JWT_SIGNING_KEY")
    if len(signing_key) < MIN_KEY_LENGTH:
        raise ValueError(f"OAUTH_JWT_SIGNING_KEY must be at least {MIN_KEY_LENGTH} characters")

    return OAuthSettings(
        google_client_id=client_id,
        google_client_secret=required("GOOGLE_CLIENT_SECRET"),
        public_base_url=required("PUBLIC_BASE_URL").rstrip("/"),
        allowed_domains=domains,
        jwt_signing_key=signing_key,
        allowed_redirect_uris=(
            None if redirects == ("*",) else (redirects or DEFAULT_REDIRECT_URIS)
        ),
    )


def load_settings(env: dict[str, str] | None = None) -> Settings:
    """Build :class:`Settings` from ``env`` (defaults to ``os.environ``).

    Raises:
        ValueError: if ``KANBOARD_URL`` is missing, or Google sign-in is
            half-configured. Everything else has a default.
    """
    e = os.environ if env is None else env

    url = (e.get("KANBOARD_URL") or "").strip()
    if not url:
        raise ValueError(
            "KANBOARD_URL is required — set it to your Kanboard JSON-RPC endpoint, "
            "e.g. https://kanboard.example.com/jsonrpc.php"
        )

    return Settings(
        kanboard_url=url,
        host=e.get("HOST", "127.0.0.1"),
        port=int(e.get("PORT", "8000")),
        log_level=e.get("LOG_LEVEL", "INFO").upper(),
        request_timeout=int(e.get("KANBOARD_TIMEOUT", "30")),
        oauth=_load_oauth(e),
    )


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """Return process-wide settings, resolved once from ``os.environ``."""
    return load_settings()
