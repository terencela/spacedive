"""Credentials of any shape are hidden before text is logged or sent (spacedive/scrub.py): Authorization with any scheme,
user:password@ in links, ?key= in a query, quoted "api_key" fields. Plain words and hosts stay readable."""
from __future__ import annotations

import json
import time

import pytest

from spacedive import scrub

CRED = "abcdef1234567890secret"


@pytest.mark.parametrize("scheme", ["Basic", "Token", "ApiKey", "Digest", "OAuth", "CustomScheme", "Foo", "x"])
def test_authorization_with_any_scheme(scheme):
    out = scrub.text(f"upstream said Authorization: {scheme} {CRED} (401)")
    assert CRED not in out and f"Authorization: {scheme} " in out and "(401)" in out


def test_basic_auth_and_a_bare_value():
    assert "dXNlcjpwYXNzd29yZA==" not in scrub.text("Authorization: Basic dXNlcjpwYXNzd29yZA==")
    assert CRED not in scrub.text(f'"authorization": "{CRED}"')
    assert scrub.text("Authorization: Required") == "Authorization: Required"


@pytest.mark.parametrize("text,secret,kept", [
    ("InvalidProxy: socks5h://user:ab/synthetic-proxy-pass@127.0.0.1:9", "synthetic-proxy-pass", "127.0.0.1:9"),
    ("cannot connect to http://u:p@ss/synthetic-proxy-pass@proxy.example:3128 now", "synthetic-proxy-pass",
     "proxy.example:3128 now"),
    ("https://alice:hunter2pass@git.example.com/repo.git", "hunter2pass", "alice:"),
])
def test_passwords_in_links(text, secret, kept):
    out = scrub.text(text)
    assert secret not in out and kept in out


@pytest.mark.parametrize("text", ["ssh://git@github.com/x.git", "mailto:anna@example.com", "see https://example.com/a@b"])
def test_links_without_a_password_stay(text):
    assert scrub.text(text) == text


def test_query_keys_of_any_shape():
    out = scrub.text("GET /v1?key=q8Zr2kfPxyz&x=1 and /v2?q=hi&token=abc")
    assert "q8Zr2kfPxyz" not in out and "token=abc" not in out and "x=1" in out and "q=hi" in out


def test_quoted_api_key_fields():
    out = scrub.text(json.dumps({"api_key": "ab" * 6, "password": "hunter", "note": "hello"}))
    assert "abababababab" not in out and "hunter" not in out and '"note": "hello"' in out


def test_plain_text_is_left_alone():
    for t in ("model not found (404), retry later", "Token: Settings", "the key to the door"):
        assert scrub.text(t) == t


@pytest.mark.parametrize("unit", ["http://a/", "://", "a@", "http://u:p@h/ ", "Authorization: x ", "?key="])
def test_long_odd_text_stays_fast(unit):
    text = unit * (200_000 // len(unit))
    t0 = time.perf_counter()
    scrub.text(text)
    assert time.perf_counter() - t0 < 2.0
