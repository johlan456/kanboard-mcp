# kanboard-mcp

A multi-tenant [MCP](https://modelcontextprotocol.io) server for **self-hosted
Kanboard**. One deployed instance serves a whole team: each request carries the
caller's own Kanboard credential, or a Google sign-in, so every action runs as
that user — with their permissions and their authorship. The server stores no
Kanboard tokens.

Built on the official [`kanboard`](https://github.com/kanboard/python-api-client)
API client and [FastMCP](https://gofastmcp.com).

## Why this exists

- The official `kanboard.io/api/mcp` is **cloud-only** — it can't talk to a
  self-hosted instance.
- Self-hosted Kanboard ships **no MCP endpoint**, only the JSON-RPC API.
- Existing community bridges are **single-tenant stdio** — one shared identity,
  not suitable for a team.

This server fills that gap: central, HTTP, per-user.

## How auth works

Every request must carry a Kanboard credential. Use each person's **personal API
token** (Kanboard → your profile → *API*) with their real username, so actions
respect that user's permissions. Three accepted schemes:

| Scheme | Header(s) |
|---|---|
| Explicit | `X-Kanboard-Username: <user>` + `X-Kanboard-Token: <token>` |
| HTTP Basic | `Authorization: Basic base64("<user>:<token>")` |
| Bearer | `Authorization: Bearer <user>:<token>` |

> The app-wide `jsonrpc` token works too but is admin-level and bypasses
> per-user permissions — don't hand it to end users.

### Google sign-in (optional)

For clients that want a **Connect** button instead of a pasted token —
claude.ai organisation connectors, Claude Desktop, Claude Duet — the server can
sign people in with Google. Set `GOOGLE_CLIENT_ID` (and the rest of the
[sign-in settings](#configuration)) and install the
[McpAuth Kanboard plugin](kanboard-plugin/McpAuth/README.md).

Use the **same Google OAuth client as Kanboard's own Google sign-in**: add
`<PUBLIC_BASE_URL>/auth/callback` to its authorised redirect URIs and give this
server its ID and secret. Then the plugin needs no configuration.

1. The client finds the server's OAuth metadata, registers itself, and sends
   the person to Google (through FastMCP's OAuth proxy and its consent page).
2. On each tool call the server checks the Google account (verified email, in
   `OAUTH_ALLOWED_DOMAINS`) and forwards **the person's own Google access
   token** to Kanboard.
3. Kanboard's McpAuth plugin asks Google about that token. It must be live,
   issued to Kanboard's Google client, with a verified email in Kanboard's
   allowed Google domains. The token's owner is the active Kanboard user whose
   `google_id` is that Google account — the link Kanboard's own Google sign-in
   makes, so **each person signs in to Kanboard with Google once** before
   connecting. (Matching by email is an opt-in plugin setting; see its README.)
4. The call runs as that user, with their permissions. The token works on the
   JSON-RPC API only, never on Kanboard's login page.

So this server holds no secret that lets it act as anyone it likes: it can act
only as people who connected it. It keeps their Google refresh tokens, so that
lasts until they revoke its access in their Google account (myaccount.google.com
→ Security → third-party access) or its stored state is deleted. Disconnecting
in an MCP client only drops that client's own token.

The header schemes keep working alongside: a request that carries one skips
the OAuth check and behaves exactly as before.

Limits and trade-offs:

- **Users with Kanboard 2FA** can't use Google sign-in: for them Kanboard's API
  accepts personal API tokens only. The plugin refuses them up front, with a
  message saying so, and they keep using a token.
- **Only Google Workspace accounts** in `OAUTH_ALLOWED_DOMAINS` (Google's `hd`
  claim), not consumer Google accounts that happen to use such an address.
- **MCP client redirect URIs** are limited to Claude's connector callback and
  `localhost`/`127.0.0.1` unless `OAUTH_ALLOWED_REDIRECT_URIS` says otherwise.
  A client using another callback (check Claude Duet when adding it) fails at
  sign-in until its URL is added there.
- **The sign-in prompt is not a lock.** A request with no credential gets a
  401 so that clients know to sign in, but any header credential, even a
  made-up one, goes straight through, as it always has. So the tool list is
  public, and each person's access is checked by Kanboard when a tool runs.
- The server keeps OAuth client registrations and the connected people's
  Google tokens (encrypted, keyed from `OAUTH_JWT_SIGNING_KEY`) under
  `FASTMCP_HOME`. Put it on a volume, or everyone signs in again after a
  restart. Someone who stole that volume *and* the key could act as the people
  who connected, until they disconnect or revoke access at Google.
- Kanboard calls Google's tokeninfo once per token per five minutes (cached
  in Kanboard's cache directory, by hash; the token itself is not stored), so
  Kanboard needs outbound HTTPS to `oauth2.googleapis.com`.

## Run locally

```bash
uv sync
cp .env.example .env        # set KANBOARD_URL
uv run kanboard-mcp         # serves http://127.0.0.1:8000/mcp
```

## Run with Docker

```bash
docker build -t kanboard-mcp .
docker run --rm -p 8000:8000 -e KANBOARD_URL=https://kanboard.example.com/jsonrpc.php kanboard-mcp
```

With Google sign-in, add the sign-in variables (e.g. `--env-file .env`) and a
volume for the OAuth state: `-v kanboard-mcp-data:/data` (the image sets
`FASTMCP_HOME=/data`).

Front it with TLS (reverse proxy or tunnel); keep the container bound to the
proxy only. The container ships a Docker `HEALTHCHECK` against `GET /health`
(unauthenticated liveness probe — returns `{"status": "ok", ...}`).

### Cloudflare Tunnel

Publish the container through `cloudflared` so nothing is exposed directly;
credentials in headers then always travel over TLS to Cloudflare's edge:

```yaml
# cloudflared config.yml ingress entry
- hostname: kanboard-mcp.example.com
  service: http://127.0.0.1:8000
```

Bind the published port to loopback (`-p 127.0.0.1:8000:8000`) so only the
tunnel can reach it.

## Connect a client

**Claude Code**

```bash
claude mcp add --transport http kanboard https://kanboard-mcp.example.com/mcp \
  --header "Authorization: Bearer <your-username>:<your-personal-token>"
```

**Claude Desktop** — add a remote MCP server with the same URL and header.

**claude.ai / Claude Desktop / Claude Duet with Google sign-in** — an
organisation owner adds a custom connector with the URL
`https://kanboard-mcp.example.com/mcp` and no headers. Each person then clicks
*Connect* and signs in with Google. Claude Code can do the same:
`claude mcp add --transport http kanboard https://kanboard-mcp.example.com/mcp`,
then `/mcp` to sign in.

Verify with the `whoami` tool — it should return *your* Kanboard user.

## Configuration

| Env var | Required | Default | Description |
|---|---|---|---|
| `KANBOARD_URL` | ✅ | — | Kanboard JSON-RPC endpoint (`.../jsonrpc.php`) |
| `HOST` | | `127.0.0.1` | Bind address |
| `PORT` | | `8000` | Bind port |
| `KANBOARD_TIMEOUT` | | `30` | Per-request timeout (s) |
| `LOG_LEVEL` | | `INFO` | `DEBUG`/`INFO`/`WARNING`/`ERROR` |

Google sign-in (all required together, except where a default is shown):

| Env var | Default | Description |
|---|---|---|
| `GOOGLE_CLIENT_ID` | — | Google OAuth client ID — preferably Kanboard's own (see above). Setting it turns sign-in on |
| `GOOGLE_CLIENT_SECRET` | — | Its secret |
| `PUBLIC_BASE_URL` | — | Public URL of this server, without `/mcp` (e.g. `https://kanboard-mcp.example.com`). Register `<PUBLIC_BASE_URL>/auth/callback` as the client's redirect URI at Google |
| `OAUTH_ALLOWED_DOMAINS` | — | Comma-separated email domains allowed to sign in |
| `OAUTH_JWT_SIGNING_KEY` | — | At least 32 characters (`openssl rand -hex 32`). Signs the tokens this server issues and keys the encryption of its OAuth state; changing it signs everyone out |
| `OAUTH_ALLOWED_REDIRECT_URIS` | Claude's callback + localhost | Comma-separated MCP client redirect URI patterns (wildcards allowed); `*` allows any, behind the consent screen |
| `FASTMCP_HOME` | `/data` in the image | Where the OAuth state is kept |

No Kanboard token is ever read from the environment — those are per-request only.

## Usage log

Each tool call writes one INFO line on the `kanboard_mcp.calls` logger:

```
tool_call user=alice auth=token tool=get_board result=ok ms=84 client=claude-code/2.1.3
tool_call user=- tool=get_task result=AuthError ms=0 client=claude-ai reason="No Kanboard credential found. ..."
```

- `user` — the Kanboard username (`-` if none was found; the Google email if
  sign-in worked but matched no Kanboard user)
- `auth` — `token` (header credential) or `oauth` (Google sign-in)
- `result` — `ok`, or the error class (`AuthError`, `ClientError`, `ToolError`, ...)
- `client` — the MCP client's name/version, else its `User-Agent`
- `reason` — only for failed authentication

With Google sign-in, a request the OAuth check turns away gets
`auth_rejected reason=missing` (no token: normal once per connection, it is
how clients learn to sign in) or `reason=invalid` (expired or foreign token).
Query strings are stripped from the access log, since the OAuth callback's
carries Google authorization codes.

Never logged: Kanboard or Google tokens, the `Authorization` header, tool arguments or
results (cards can hold client data). Count distinct users per day with e.g.
`docker logs kanboard-mcp 2>&1 | grep tool_call | grep -o 'user=[^ ]*' | sort -u`.

## Tools

36 tools covering day-to-day task management, always as the calling user:

- **Me** — `whoami`, `get_my_dashboard`, `get_my_overdue_tasks`
- **Projects** — `list_my_projects`, `create_project`, `get_project`,
  `get_board`, `get_assignable_users`, `get_project_activity`
- **Board structure** — `add_column`, `update_column`, `add_swimlane`
- **Tasks** — `get_task`, `search_tasks`, `get_task_files`, `get_task_colors`,
  `create_task`, `update_task`, `move_task`, `close_task`, `open_task`,
  `move_task_to_project`, `duplicate_task_to_project`
- **Tags & categories** — `get_project_tags`, `get_task_tags`, `set_task_tags`,
  `get_all_categories`, `create_category`
- **Subtasks** — `get_task_subtasks`, `create_subtask`, `update_subtask`
- **Comments** — `get_task_comments`, `add_comment`, `update_comment`
- **Task links** — `list_link_types`, `get_task_links`, `create_task_link`

Deliberate omissions: no `remove*`/delete tools, and no binary file transfer
(attachments can be listed, not uploaded or downloaded). Adding more is a few
lines each — the underlying client exposes every Kanboard API method by
dynamic dispatch. See `src/kanboard_mcp/tools.py`.

## Development

```bash
uv sync --extra dev
uv run pytest
uv run ruff check
```

## License

MIT
