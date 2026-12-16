"""Secret scrubbing also catches signed links and long tokens of no known shape (spacedive/scrub.py)."""
from __future__ import annotations

import pytest

from spacedive import scrub

S3 = ("https://bucket.s3.amazonaws.com/report.pdf?X-Amz-Algorithm=AWS4-HMAC-SHA256"
      "&X-Amz-Credential=AKIAEXAMPLE%2F20261216%2Fus-east-1%2Fs3%2Faws4_request&X-Amz-Date=20261216T090000Z"
      "&X-Amz-Expires=3600&X-Amz-Security-Token=IQoJb3JpZ2luX2VjEJr&X-Amz-SignedHeaders=host"
      "&X-Amz-Signature=3f9a1c0b8e7d6f5a4b3c2d1e0f9a8b7c6d5e4f3a2b1c0d9e8f7a6b5c4d3e2f1a")


def test_s3_presigned_link_keeps_the_link_hides_the_signature():
    out = scrub.text(S3)
    assert out.startswith("https://bucket.s3.amazonaws.com/report.pdf?X-Amz-Algorithm=AWS4-HMAC-SHA256")
    assert "3f9a1c0b8e7d" not in out and "AKIAEXAMPLE" not in out and "IQoJb3JpZ2lu" not in out
    assert "X-Amz-Signature=[signature hidden]" in out and "X-Amz-Expires=3600" in out


@pytest.mark.parametrize("url,gone", [
    ("https://acct.blob.core.windows.net/c/x.txt?sv=2022-11-02&se=2026-12-31&sp=r&sig=Ab12Cd34%2BEf56Gh78%3D", "Ab12Cd34"),
    ("https://storage.googleapis.com/b/o?X-Goog-Algorithm=GOOG4-RSA-SHA256&X-Goog-Credential=svc%40p.iam"
     "&X-Goog-Signature=0a1b2c3d4e5f60718293a4b5c6d7e8f9", "0a1b2c3d4e5f"),
    ("https://d111.cloudfront.net/v.mp4?Expires=1767225600&Signature=Qx7~abcDEF-ghi&Key-Pair-Id=K2JCJMDEHXQW5F", "Qx7~abcDEF"),
    ("https://d111.cloudfront.net/v.mp4?Policy=eyJTdGF0ZW1lbnQiOlt7&Signature=abcdefgh", "eyJTdGF0ZW1lbnQ"),
])
def test_other_signed_links(url, gone):
    out = scrub.text(url)
    assert gone not in out and scrub.SIGNED in out


def test_connection_string_and_sigv4_header():
    conn = ("DefaultEndpointsProtocol=https;AccountName=acme;"
            "AccountKey=Zm9vYmFyYmF6cXV4Zm9vYmFyYmF6cXV4Zm9vYmFyYmF6cXV4Zm9v+YmFy/YmF6==;EndpointSuffix=core.windows.net")
    out = scrub.text(conn)
    assert "Zm9vYmFy" not in out and "AccountName=acme" in out and "EndpointSuffix=core.windows.net" in out
    hdr = "Authorization: AWS4-HMAC-SHA256 Credential=AKIA/x, SignedHeaders=host, Signature=fe5f80f77d5fa3beca038a248ff027d0"
    assert "fe5f80f77d5f" not in scrub.text(hdr)


@pytest.mark.parametrize("token", [
    "A9fK2mQ7xZ4pL8vR3tW6yB1nC5hJ0dGs",
    "7Hq2LmP9xR4vT1kW8nB3yC6zD0fG5jK2",
    "Zm9vYmFyYmF6cXV4Zm9vYmFyYmF6cXV4Zm9vYmFyYmF6cXV4==",
    "pk-9fB2xQ7mZ4LwR8vT3kN6yC1hJ5dG0sPq",
])
def test_long_random_tokens_without_a_name(token):
    assert token not in scrub.text(f"the value is {token} ok")
    assert scrub.has_secret(token)


def test_half_masked_keys():
    assert scrub.text("key gsk_ab12****************wxyz was refused") == "key [key hidden] was refused"


@pytest.mark.parametrize("keep", [
    "commit 3f9a1c0b8e7d6f5a4b3c2d1e0f9a8b7c6d5e4f3a",
    "uuid 123e4567-e89b-12d3-a456-426614174000",
    "tracking 1Z999AA10123456784, order 2026-12-16",
    "request id: Ab3dE5fG7hI9jK1lM3nO5pQ7rS9tU1vW",
    "req_011CYabc123XYZdef456GHI789jkl",
    "~/Library/Application_Support/Spacedive/runs/2026-12-16T09-30-00",
    "ThisIsAVeryLongClassNameForTesting2024 ReportForQ3Testing2024Final",
    "SPACEDIVE_TALK_COMBO_ctrl_shift_space_and_more_words",
    "models google/gemini-3.8-flash and openai/gpt-6-luna-pro",
    "Spacedive is open source voice computer use for macOS",
])
def test_ordinary_text_is_left_alone(keep):
    assert scrub.text(keep) == keep


def test_a_link_keeps_its_words_and_loses_only_the_id():
    out = scrub.text("https://docs.google.com/document/d/1AbCdEfGh2IjKlMn3OpQrS4tUvWxYz05/edit")
    assert out == "https://docs.google.com/document/d/[key hidden]/edit"


def test_what_the_person_said_stays_visible():
    token = "A9fK2mQ7xZ4pL8vR3tW6yB1nC5hJ0dGs"
    assert scrub.text(f"field holds {token}", keep=f"type {token} into the box") == f"field holds {token}"
