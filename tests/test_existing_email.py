"""Tests for the two-step existing-email module (offline only).

No network, no browser, no pool file touched: the IMAP reader is
tested through extract/looks_like on raw bytes, and pool helpers
through a temp pool file.
"""

import json

import pytest

from gmail_farm.existing_email import (
    CockLiCodeReader,
    extract_google_code,
    looks_like_google_verification,
    lookup_password,
    pop_pool_inbox,
)

GOOGLE_MAIL = b"""From: Google <no-reply@accounts.google.com>\r
Subject: Verify your email address\r
Message-ID: <838007.123456@accounts.google.com>\r
Content-Type: text/plain; charset="utf-8"\r
\r
Hi,\r
Your verification code is G-482910.\r
Enter it to verify your email address.\r
"""

GOOGLE_MAIL_LABELLED = b"""From: no-reply@accounts.google.com\r
Subject: Verify your email address\r
Content-Type: text/html; charset="utf-8"\r
\r
<html><body><p>Your verification code is <b>135792</b>.</p></body></html>\r
"""

META_MAIL = b"""From: security@account.meta.com\r
Subject: Confirm your email for your new Meta account\r
Content-Type: text/plain; charset="utf-8"\r
\r
Confirmation code 121641\r
"""


def test_extract_prefers_g_code_over_header_digits():
    # Message-ID header holds 838007 / 123456 — the code must come
    # from the body (G-482910), never from a header artifact.
    assert extract_google_code(GOOGLE_MAIL) == "482910"


def test_extract_labelled_code_from_html():
    assert extract_google_code(GOOGLE_MAIL_LABELLED) == "135792"


def test_extract_none_without_code():
    assert extract_google_code(
        b"From: a@b.com\r\nSubject: hi\r\n\r\nno digits here\r\n") is None


def test_looks_like_google_verification():
    assert looks_like_google_verification(GOOGLE_MAIL) is True
    assert looks_like_google_verification(GOOGLE_MAIL_LABELLED) is True
    assert looks_like_google_verification(META_MAIL) is False


def test_lookup_password(tmp_path):
    pool = tmp_path / "pool.json"
    pool.write_text(json.dumps([
        {"email": "a@airmail.cc", "password": "pw-a", "used": True},
        {"email": "b@airmail.cc", "password": "pw-b", "used": False},
    ]))
    assert lookup_password(str(pool), "b@airmail.cc") == "pw-b"
    assert lookup_password(str(pool), "nope@airmail.cc") is None
    assert lookup_password(str(tmp_path / "missing.json"),
                           "a@airmail.cc") is None


def test_pop_pool_inbox_skips_google_spent(tmp_path):
    pool = tmp_path / "pool.json"
    pool.write_text(json.dumps([
        {"email": "a@airmail.cc", "password": "pw-a", "used": True,
         "google_account": "2026-12-04T00:00:00Z"},
        {"email": "b@airmail.cc", "password": "pw-b", "used": True},
    ]))
    email, password = pop_pool_inbox(str(pool))
    assert (email, password) == ("b@airmail.cc", "pw-b")
    saved = json.loads(pool.read_text())
    assert saved[1].get("google_account")
    # Second pop: exhausted.
    with pytest.raises(RuntimeError, match="pool exhausted"):
        pop_pool_inbox(str(pool))


def test_reader_holds_credentials():
    reader = CockLiCodeReader("x@airmail.cc", "secret")
    assert reader.address == "x@airmail.cc"
    assert reader.password == "secret"
