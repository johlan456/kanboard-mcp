"""Regression tests for header retrieval from the live request context.

FastMCP's ``get_http_headers()`` strips the ``Authorization`` header by default,
which silently broke the Basic and Bearer credential schemes (the parser never
saw the header). These tests exercise the real seam: a Starlette ``Request`` is
placed into FastMCP's request contextvar — exactly what the HTTP transport does
— and we assert that :func:`kanboard_mcp.auth.request_headers` still exposes the
credential to :func:`kanboard_mcp.auth.parse_credentials`.
"""

from __future__ import annotations

import base64

import pytest
from conftest import http_request

from kanboard_mcp.auth import parse_credentials, request_headers


def test_authorization_header_survives_retrieval():
    """The regression: Authorization must NOT be stripped from request headers."""
    with http_request({"Authorization": "Bearer alice:tok123"}):
        headers = request_headers()
    assert headers.get("authorization") == "Bearer alice:tok123"


def test_bearer_credentials_end_to_end():
    with http_request({"Authorization": "Bearer alice:tok123"}):
        assert parse_credentials(request_headers()) == ("alice", "tok123")


def test_basic_credentials_end_to_end():
    basic = "Basic " + base64.b64encode(b"bob:sekret").decode()
    with http_request({"Authorization": basic}):
        assert parse_credentials(request_headers()) == ("bob", "sekret")


def test_explicit_headers_end_to_end():
    with http_request({"X-Kanboard-Username": "carol", "X-Kanboard-Token": "t0k"}):
        assert parse_credentials(request_headers()) == ("carol", "t0k")


def test_no_request_context_yields_no_credentials():
    """Outside an HTTP request, header retrieval is empty and parsing fails."""
    from kanboard_mcp.auth import AuthError

    assert request_headers() == {}
    with pytest.raises(AuthError):
        parse_credentials(request_headers())
