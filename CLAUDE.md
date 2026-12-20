# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## Commands

```bash
uv sync --extra dev          # install with dev deps
uv run pytest                # run all tests
uv run pytest tests/test_auth.py::test_bearer_user_token   # run a single test
uv run ruff check            # lint
uv run kanboard-mcp          # run the server (requires KANBOARD_URL, e.g. via .env)
```

Local smoke test without a real Kanboard: set `KANBOARD_URL` to a dead port
(`http://127.0.0.1:59999/jsonrpc.php`) — an authenticated tool call returning
"Connection refused" proves the credential made it through parsing and
forwarding. `GET /health` is an unauthenticated liveness probe.

## Architecture

Multi-tenant MCP server (FastMCP, streamable HTTP at `/mcp`) bridging MCP
clients to a self-hosted Kanboard JSON-RPC API. The core invariant: **the
server can only act as a user who gave it their own credential** — every
Kanboard call runs as the calling user so Kanboard enforces permissions and
records authorship, and nothing on the server lets it pick another user. The
caller's credential is their username + personal API token in headers (never
stored), or (optional) Google sign-in: then the server keeps that person's
Google tokens (encrypted, under `FASTMCP_HOME`) and forwards the access token,
which Kanboard's `kanboard-plugin/McpAuth` plugin checks with Google itself.
There is deliberately no shared secret or admin token.

Request flow, spanning the three modules:

1. `tools.py` — each MCP tool calls `request_headers()` and passes the raw
   header dict to `auth.run(headers, "<kanboard_method>", **params)`.
2. `auth.py` — `resolve_credentials()`: `parse_credentials()` extracts
   `(username, token)` from one of three schemes (`X-Kanboard-Username`/
   `X-Kanboard-Token`, HTTP Basic, or `Bearer user:token`); if none parses and
   Google sign-in is on, the verified Google token (`get_access_token()`) is
   checked (verified email, Workspace `hd` and email in an allowed domain),
   mapped to a username, and the user's own Google access token is forwarded
   as the password (`bridge.py`). A Kanboard 401 drops the cached mapping. Then a short-lived `kanboard.Client` runs the
   blocking JSON-RPC call in a worker thread (`anyio.to_thread`).
3. `bridge.py` — the MCP half of the McpAuth plugin protocol: resolve the
   caller's Google access token to their username (cached 5 min per Google
   account), and the JSON-RPC password `mcp-google.<Google access token>`.
   Kanboard checks the token with Google every time; there is no shared
   secret, so the MCP can't act as anyone who hasn't connected. Must match
   `kanboard-plugin/McpAuth/GoogleToken.php`. The plugin maps by `google_id`
   only (email matching is opt-in: Kanboard users can edit their own email),
   and refuses 2FA users up front (their failed API calls would lock them out).
4. `logs.py` — `ToolCallLog` middleware: one `tool_call` line per call (user,
   auth, tool, result, ms, client). Never tokens, the Authorization header,
   arguments or results; `tests/test_logs.py` guards that.
5. `config.py` — env-only settings, resolved once (`lru_cache`). No Kanboard
   credentials; `KANBOARD_URL`, plus the optional Google sign-in block.
6. `server.py` — builds the app (`build_app`) and serves it with uvicorn.

### Load-bearing details

- **`auth.request_headers()` exists because FastMCP's `get_http_headers()`
  strips the `Authorization` header by default**, which silently breaks the
  Basic/Bearer schemes. All header reads must go through `request_headers()`,
  never `get_http_headers()` directly. `tests/test_request_headers.py` guards
  this seam by injecting a Starlette Request into FastMCP's request contextvar
  (a private attribute — expect that test to break loudly on FastMCP major
  bumps).
- `fastmcp` is pinned `>=4.1.5,<5` (on MCP SDK `mcp` 2.x) for the same
  reason — re-verify header behavior before any major bump. The 3→4 bump was
  checked: `get_http_headers(include=...)` is unchanged, the contextvar is
  still `fastmcp.server.dependencies._current_http_request`, and all three
  schemes pass the dead-port smoke test on both the 2025-era and the
  `2026-07-28` protocol. In 4.x, `get_http_request()` reads FastMCP's own
  request context first and only falls back to that contextvar, so the test
  seam exercises the fallback path; the smoke test covers the live path.
- The `kanboard` client resolves **any** snake_case method name via
  `__getattr__` → camelCase JSON-RPC (`get_me` → `getMe`), so adding a tool is
  just a new `@mcp.tool` wrapper in `tools.py` calling `auth.run()` with the
  Kanboard API method name — no client changes. Typos in method names fail at
  call time, not import time.
- All Kanboard failures (HTTP errors, bad auth, unreachable host) surface as
  `kanboard.ClientError` with a readable message; FastMCP forwards it as the
  tool error text.
- `parse_credentials()` is a pure function precisely so it stays unit-testable
  without a live request — keep it that way.
- **With Google sign-in, FastMCP guards `/mcp` with `RequireAuthMiddleware`**,
  which would 401 every header-credential client. `server.build_app` swaps that
  route's endpoint for `HeaderCredentialBypass`: requests whose headers
  `parse_credentials()` accepts go to the unguarded app, the rest through the
  guard. Safe only because `resolve_credentials()` uses the same parse first,
  so the OAuth identity is used only on guarded requests. `build_app` raises
  if the guarded route moves; `tests/test_server.py` covers it.
- The McpAuth plugin: tested against real Kanboard v1.2.58/v1.2.59 in Docker
  (`kanboard/kanboard` image, plugin mounted into `/var/www/app/plugins`,
  settings via `define()` appended to `config.php` — that image's PHP-FPM
  drops unlisted env vars). Google is replaced in tests by a fake tokeninfo
  server: `define('MCP_AUTH_TOKENINFO_URL', ...)`. Users with Kanboard 2FA
  can't sign in this way (Kanboard's API allows only personal tokens for them).

## Versioning

**Every change that ships bumps the version** — anything touching `src/`,
`Dockerfile`, `pyproject.toml` or `uv.lock`. Use `uv version --bump patch`
(fixes, dep updates), `minor` (new tools, behavior changes) or `major`
(breaking changes for MCP clients), in the same commit/PR as the change.
`pyproject.toml` is the single source; `__version__` (reported by `/health`)
reads it from package metadata. CI (`.github/workflows/ci.yml`) fails when a
version whose `v<version>` tag already exists has shipped-file changes, and
tags each new version on `main` automatically — never tag by hand.

## Deployment context

Runs in Docker behind a Cloudflare Tunnel; TLS terminates at Cloudflare's
edge and the container port is published loopback-only. `/health` backs the
Docker `HEALTHCHECK`. Without Google sign-in, anyone who can reach the
hostname can list tools — per-user auth happens only at tool-call time,
against Kanboard itself. With it, requests with neither a header credential
nor a valid sign-in get a 401 (that is how clients discover the OAuth flow),
and the OAuth state lives in the `/data` volume (`FASTMCP_HOME`). The 401 is
not an access control: any well-formed header credential, valid or not, skips
the OAuth guard (`HeaderCredentialBypass`), so the tool list stays public and
everything in the MCP request path is reachable without a real credential.
Kanboard checks the credential only when a tool runs.
