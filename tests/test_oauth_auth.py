"""Credential resolution with Google sign-in on: headers first, then the token."""

from __future__ import annotations

import pytest
from conftest import OAUTH_ENV
from fastmcp.server.auth.auth import AccessToken

from kanboard_mcp import auth
from kanboard_mcp.auth import AuthError, resolve_credentials
from kanboard_mcp.bridge import BridgeError

GOOGLE_TOKEN = "ya29.google-access-token"


def _token(email="alice@example.com", verified=True, sub="g-1", hd="default") -> AccessToken:
    if hd == "default":
        hd = email.rpartition("@")[2]
    return AccessToken(
        token=GOOGLE_TOKEN,
        client_id=sub,
        scopes=[],
        subject=sub,
        claims={
            "sub": sub,
            "email": email,
            "email_verified": verified,
            "google_user_data": {"hd": hd} if hd else {},
        },
    )


@pytest.fixture
def oauth(settings, monkeypatch):
    settings(OAUTH_ENV)
    seen = []

    async def username(self, sub, email, access_token):
        seen.append((sub, email, access_token))
        if email.startswith("nobody"):
            raise BridgeError("No active Kanboard user is linked to nobody@example.com.")
        return "alice"

    monkeypatch.setattr(auth.Resolver, "username", username)

    def sign_in(token):
        monkeypatch.setattr(auth, "get_access_token", lambda: token)

    sign_in.seen = seen
    return sign_in


@pytest.mark.anyio
async def test_signed_in_user_forwards_own_google_token(oauth):
    oauth(_token())
    user, password = await resolve_credentials({})
    assert user == "alice"
    assert password == "mcp-google." + GOOGLE_TOKEN
    assert oauth.seen == [("g-1", "alice@example.com", GOOGLE_TOKEN)]


@pytest.mark.anyio
@pytest.mark.parametrize("verified", [True, "true"])
async def test_verified_flag_forms(oauth, verified):
    oauth(_token(verified=verified))
    assert (await resolve_credentials({}))[0] == "alice"


@pytest.mark.anyio
@pytest.mark.parametrize("verified", [False, "false", None])
async def test_unverified_email_refused(oauth, verified):
    oauth(_token(verified=verified))
    with pytest.raises(AuthError, match="verified"):
        await resolve_credentials({})
    assert oauth.seen == []


@pytest.mark.anyio
async def test_other_domain_refused(oauth):
    oauth(_token(email="alice@example.com.evil.net"))
    with pytest.raises(AuthError, match="domain allowed"):
        await resolve_credentials({})
    assert oauth.seen == []


@pytest.mark.anyio
@pytest.mark.parametrize("hd", [None, "gmail.com", "evil.net"])
async def test_workspace_domain_required(oauth, hd):
    """A consumer Google account can hold a verified address in our domain."""
    oauth(_token(email="alice@example.com", hd=hd))
    with pytest.raises(AuthError, match="Workspace"):
        await resolve_credentials({})
    assert oauth.seen == []


@pytest.mark.anyio
async def test_second_allowed_domain(oauth):
    oauth(_token(email="Bob@Other.ORG"))
    assert (await resolve_credentials({}))[0] == "alice"


@pytest.mark.anyio
async def test_unmapped_user_is_auth_error(oauth):
    oauth(_token(email="nobody@example.com"))
    with pytest.raises(AuthError, match="No active Kanboard user"):
        await resolve_credentials({})


@pytest.mark.anyio
async def test_header_credential_wins_over_sign_in(oauth):
    oauth(_token())
    creds = await resolve_credentials({"X-Kanboard-Username": "bob", "X-Kanboard-Token": "tok"})
    assert creds == ("bob", "tok")
    assert oauth.seen == []


@pytest.mark.anyio
async def test_no_credential_no_sign_in(oauth):
    oauth(None)
    with pytest.raises(AuthError, match="No Kanboard credential"):
        await resolve_credentials({})


@pytest.mark.anyio
async def test_sign_in_ignored_when_oauth_off(settings, monkeypatch):
    settings({"KANBOARD_URL": "http://kanboard.test/jsonrpc.php"})
    monkeypatch.setattr(auth, "get_access_token", lambda: _token())
    with pytest.raises(AuthError):
        await resolve_credentials({})


@pytest.mark.anyio
async def test_kanboard_401_forgets_cached_mapping(oauth, monkeypatch):
    import kanboard

    oauth(_token())
    forgotten = []
    monkeypatch.setattr(auth.Resolver, "forget", lambda self, sub: forgotten.append(sub))

    class Refusing:
        def __init__(self, username, password):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

        def get_me(self):
            raise kanboard.ClientError("HTTP Error 401: Unauthorized")

    monkeypatch.setattr(auth, "make_client", Refusing)
    with pytest.raises(kanboard.ClientError):
        await auth.run({}, "get_me")
    assert forgotten == ["g-1"]


@pytest.mark.anyio
async def test_header_401_forgets_nothing(oauth, monkeypatch):
    import kanboard

    forgotten = []
    monkeypatch.setattr(auth.Resolver, "forget", lambda self, sub: forgotten.append(sub))

    class Refusing:
        def __init__(self, username, password):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

        def get_me(self):
            raise kanboard.ClientError("HTTP Error 401: Unauthorized")

    monkeypatch.setattr(auth, "make_client", Refusing)
    with pytest.raises(kanboard.ClientError):
        await auth.run({"Authorization": "Bearer bob:tok"}, "get_me")
    assert forgotten == []


@pytest.mark.anyio
async def test_missing_google_profile_is_not_blamed_on_user(oauth):
    token = _token()
    token.claims["google_user_data"] = None
    oauth(token)
    with pytest.raises(AuthError, match="Try again"):
        await resolve_credentials({})
