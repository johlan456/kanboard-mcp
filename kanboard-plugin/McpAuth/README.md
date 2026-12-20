# McpAuth — Kanboard plugin for kanboard-mcp's Google sign-in

Lets the [kanboard-mcp](../../README.md) server act as a person who signed in
to it with Google, so each call runs as that Kanboard user, with their
permissions and authorship.

The MCP server forwards the person's **own Google access token**, and
Kanboard checks it with Google itself. There is no shared secret: the MCP
server can act only as people who connected it (until they disconnect or
revoke its access at Google), never as anyone it chooses.

Tested on Kanboard v1.2.58 and v1.2.59.

## What it adds

- **A password provider for the JSON-RPC API only.** It accepts the password
  `mcp-google.<Google access token>` for a username when Google confirms the
  token belongs to that user. The web login page never accepts it.
- **A lookup**, `POST /?controller=McpResolveController&action=resolve&plugin=McpAuth`
  with `{"access_token": "..."}`, which returns the token owner's username. It
  only ever reveals the username of whoever holds the token.

A token is accepted when Google's tokeninfo says:

- it is live;
- it was issued to an allowed Google OAuth client (`aud`);
- its email is verified;
- its email is in an allowed domain.

Its owner is the active Kanboard user whose `google_id` is that Google
account: the link Kanboard's own Google sign-in makes (and the only thing it
matches on too). So each person signs in to Kanboard with Google once before
connecting the MCP server. Users with 2FA are refused (HTTP 403, see Limits).

Before asking Google, the plugin refuses what can't succeed, so that
requests from anyone on the internet don't each cost a call to Google:

- a token that isn't shaped like an OAuth access token (letters, digits,
  `-._~+/`, trailing `=`, at most 4096 characters). This also keeps line
  breaks out of the request to Google.
- on JSON-RPC: a username that isn't an active user, a user with 2FA, or
  (unless the email fallback is on) a user with no `google_id`.

The tokeninfo answer is cached for up to 5 minutes in `CACHE_DIR/mcp-auth/`,
keyed by a hash of the token. The token itself is not stored.

## Install

1. Copy this `McpAuth` folder into Kanboard's `plugins/` directory. In the
   official Docker image that is `/var/www/app/plugins/McpAuth`, usually a
   volume.
2. Point the MCP server at **the same Google OAuth client Kanboard's Google
   sign-in uses**. Add `<MCP server URL>/auth/callback` to that client's
   authorised redirect URIs. The plugin then needs no settings: it reads
   Kanboard's Google client ID and allowed domains.
3. Check *Settings → Plugins* lists McpAuth.

Kanboard needs outbound HTTPS to `oauth2.googleapis.com`.

## Optional settings (`config.php`)

| Constant | Default | Meaning |
|---|---|---|
| `MCP_AUTH_GOOGLE_CLIENT_IDS` | Kanboard's Google client ID (`GOOGLE_CLIENT_ID` or the Google plugin's setting) | Comma-separated client IDs whose tokens are accepted; set it if the MCP server uses a different Google client |
| `MCP_AUTH_EMAIL_DOMAINS` | the Google plugin's *allowed domains* setting | Comma-separated email domains; empty allows any |
| `MCP_AUTH_EMAIL_FALLBACK` | off | `true`: a Google account linked to no user may also match the one active user with that email (case-insensitive) who has no `google_id` yet (any other active user with that email, linked or not, blocks the match). **Only where users can't edit their own email**: Kanboard lets them, and emails needn't be unique, so otherwise anyone could set a colleague's address on their own account and receive that colleague's sign-in |
| `MCP_AUTH_TOKENINFO_URL` | `https://oauth2.googleapis.com/tokeninfo` | For tests only |

With no client ID configured at all, the plugin accepts nothing and the
lookup answers 503.

The official image's PHP-FPM passes only listed environment variables to PHP,
so use `define()` in `config.php`, not `docker run -e`.

## Limits

- **2FA users:** Kanboard's API middleware accepts only personal API tokens
  for users with two-factor authentication, so this provider never runs for
  them, and each refused call counts towards Kanboard's login lockout. The
  lookup therefore refuses them (403) before any call is made. They keep
  using a personal token with the MCP server.
- With Kanboard's `DEBUG` on, its HTTP client logs request headers, which
  here include `Authorization: Bearer <Google token>`. Keep `DEBUG` off.
- The lookup is public, so anyone with a well-formed string can make Kanboard
  query Google's tokeninfo; answers are cached and old cache files pruned, but
  there is no rate limit. If the MCP server reaches Kanboard on an internal
  address, block `controller=McpResolveController` at your public proxy.
- Within the 5-minute cache, a token Google has just revoked can still work.
