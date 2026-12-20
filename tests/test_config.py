"""Settings, especially the Google sign-in block."""

from __future__ import annotations

import pytest
from conftest import OAUTH_ENV

from kanboard_mcp.config import DEFAULT_REDIRECT_URIS, load_settings


def test_oauth_off_by_default():
    s = load_settings({"KANBOARD_URL": "http://k/jsonrpc.php"})
    assert s.oauth is None


def test_oauth_settings_parsed():
    s = load_settings(OAUTH_ENV)
    assert s.oauth is not None
    assert s.oauth.allowed_domains == ("example.com", "other.org")
    assert s.oauth.public_base_url == "https://mcp.example.com"
    assert s.oauth.allowed_redirect_uris == DEFAULT_REDIRECT_URIS
    assert "gsecret" not in repr(s)  # secrets stay out of reprs/tracebacks
    assert "j" * 40 not in repr(s)


@pytest.mark.parametrize(
    "missing",
    ["GOOGLE_CLIENT_SECRET", "PUBLIC_BASE_URL", "OAUTH_ALLOWED_DOMAINS", "OAUTH_JWT_SIGNING_KEY"],
)
def test_half_configured_oauth_fails_fast(missing):
    env = {k: v for k, v in OAUTH_ENV.items() if k != missing}
    with pytest.raises(ValueError, match=missing):
        load_settings(env)


def test_short_signing_key_rejected():
    with pytest.raises(ValueError, match="at least 32"):
        load_settings({**OAUTH_ENV, "OAUTH_JWT_SIGNING_KEY": "short"})


def test_any_redirect_only_when_asked():
    assert load_settings({**OAUTH_ENV, "OAUTH_ALLOWED_REDIRECT_URIS": "*"}).oauth.allowed_redirect_uris is None


def test_default_redirects_are_claude_and_loopback():
    assert all(
        u.startswith(("https://claude.ai/", "https://claude.com/", "http://localhost:", "http://127.0.0.1:"))
        for u in DEFAULT_REDIRECT_URIS
    )


def test_redirect_allowlist():
    s = load_settings({**OAUTH_ENV, "OAUTH_ALLOWED_REDIRECT_URIS": "https://claude.ai/*, http://localhost:*"})
    assert s.oauth.allowed_redirect_uris == ("https://claude.ai/*", "http://localhost:*")


@pytest.mark.parametrize(
    "url, base",
    [
        ("http://kanboard/jsonrpc.php", "http://kanboard/"),
        ("https://k.example.com/kb/jsonrpc.php", "https://k.example.com/kb/"),
        ("https://k.example.com/", "https://k.example.com/"),
    ],
)
def test_kanboard_base_url(url, base):
    assert load_settings({"KANBOARD_URL": url}).kanboard_base_url == base
