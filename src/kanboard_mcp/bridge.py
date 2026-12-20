"""The MCP side of the Kanboard ``McpAuth`` plugin (``kanboard-plugin/McpAuth``).

With Google sign-in the caller has no Kanboard token. Instead this server
forwards the caller's own Google access token, and **Kanboard checks it with
Google itself**: the token must be live, issued to Kanboard's allowed Google
OAuth client, with a verified email. So this server holds nothing that lets
it act as a user who hasn't signed in.

1. **Resolve.** ``POST <kanboard>/?controller=McpResolveController&action=resolve
   &plugin=McpAuth`` with ``{"access_token": ...}``. The plugin answers with the
   token owner's Kanboard username: the active user whose ``google_id`` is that
   Google account (or, only if the plugin's email fallback is on, the one
   active user with that email). Cached here for a
   few minutes per Google account (a cache hit grants nothing: step 2 is
   checked by Kanboard every time).
2. **Call.** Each JSON-RPC call authenticates as ``username`` with password
   ``mcp-google.<access token>``. The plugin accepts it (API calls only) when
   the token's owner is that user.
"""

from __future__ import annotations

import json
import time
import urllib.error
import urllib.request
from dataclasses import dataclass
from threading import Lock

import anyio

PASSWORD_PREFIX = "mcp-google."
RESOLVE_CACHE_TTL = 300
"""Seconds a Google account → username answer is reused."""


class BridgeError(Exception):
    """The plugin refused, or could not be reached. The message is user-safe."""


def kanboard_password(google_access_token: str) -> str:
    """The JSON-RPC password that carries the caller's Google token."""
    return PASSWORD_PREFIX + google_access_token


@dataclass
class Resolver:
    """Maps a Google token to its owner's Kanboard username via the plugin."""

    base_url: str
    timeout: int = 10

    def __post_init__(self) -> None:
        self._cache: dict[str, tuple[float, str]] = {}
        self._lock = Lock()

    @property
    def url(self) -> str:
        return (
            self.base_url.rstrip("/")
            + "/?controller=McpResolveController&action=resolve&plugin=McpAuth"
        )

    async def username(self, sub: str, email: str, access_token: str) -> str:
        """``sub`` keys the cache; ``access_token`` is what Kanboard checks."""
        with self._lock:
            hit = self._cache.get(sub)
        if hit and hit[0] > time.monotonic():
            return hit[1]
        name = await anyio.to_thread.run_sync(self._fetch, email, access_token)
        with self._lock:
            self._cache[sub] = (time.monotonic() + RESOLVE_CACHE_TTL, name)
        return name

    def forget(self, sub: str) -> None:
        """Drop a cached answer, e.g. after Kanboard refused a call with it."""
        with self._lock:
            self._cache.pop(sub, None)

    def _fetch(self, email: str, access_token: str) -> str:
        req = urllib.request.Request(
            self.url,
            data=json.dumps({"access_token": access_token}).encode(),
            method="POST",
            headers={"Content-Type": "application/json", "User-Agent": "kanboard-mcp"},
        )
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                data = json.loads(resp.read() or b"{}")
        except urllib.error.HTTPError as exc:
            messages = {
                401: (
                    "Kanboard did not accept your Google sign-in: the token must be "
                    "issued to a Google OAuth client its McpAuth plugin allows, with a "
                    "verified email in an allowed domain."
                ),
                403: (
                    "Your Kanboard account uses two-factor authentication, so Kanboard "
                    "only accepts a personal API token for it. Connect with your "
                    "username and token instead of Google sign-in."
                ),
                404: (
                    f"No active Kanboard user is linked to the Google account {email}. "
                    "Sign in to Kanboard with Google once to link it, then try again."
                ),
                409: (
                    f"More than one active Kanboard user is linked to the Google "
                    f"account {email}; a Kanboard admin needs to unlink all but one."
                ),
            }
            raise BridgeError(
                messages.get(
                    exc.code,
                    f"Kanboard refused the sign-in lookup (HTTP {exc.code}). Is the "
                    "McpAuth plugin installed?",
                )
            ) from None
        except (urllib.error.URLError, OSError, ValueError) as exc:
            raise BridgeError(f"Could not reach Kanboard for the sign-in lookup: {exc}") from None

        username = data.get("username") if isinstance(data, dict) else None
        if not isinstance(username, str) or not username:
            raise BridgeError(
                "Kanboard's sign-in lookup gave no username. Is the McpAuth plugin installed?"
            )
        return username
