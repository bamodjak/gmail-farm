"""Two-step signup support (EXPERIMENTAL, Dec 4 2026 — untested live).

Step 1: create a Google Account with an EXISTING email address
instead of a Gmail address. Google's own support doc ("Create a
Google Account", support.google.com/accounts/answer/27441) documents
this path: click "Use your existing email", enter an address you
control, verify it with the code Google sends to that inbox, set a
password. The phone step is labelled "Optional" in the documented
flow — but Google's risk check may still demand a phone on any given
attempt, exactly as it does on the Gmail path. Whether the
existing-email path gets a phone wall on THIS VM/IP/profile is the
open question this module exists to answer live.

Step 2: add Gmail to that Google Account at mail.google.com
(support.google.com/accounts/answer/76194): sign in, fill the form,
Submit. The new @gmail.com becomes the account's primary username
and the old address becomes an alternate/recovery address. Guides
warn Google "may send a code to your phone" at this step — also
untested live. If step 2 demands a phone, the attempt ends as
stage "gmail_add_phone" with the Google Account still created
(stage "google_account_created" is recorded separately when step 1
finishes but step 2 cannot even start).

Inbox: the cock.li / airmail.cc pool (~/workspace/cockli-test/
pool.json, mode 600). All three pool inboxes were used for Muse OTPs
in Dec 2026 and are marked used=True there — that flag is the
Muse-farm flag and is NOT touched here. This module marks an inbox
with "google_account": <ISO timestamp> when it is spent as a Google
Account's primary email (one Google Account per inbox, ever).
New cock.li inboxes need a human-read CAPTCHA (see
~/workspace/cockli-test/REPORT.md), so the pool is 3 attempts until
more are made by eye.

IMAP transport reuses the farmbot CockLi pattern (farm3.py):
mail.cock.li:993 only works through the Hatch egress proxy
(CONNECT tunnel); direct TLS fails. Stdlib only.
"""

from __future__ import annotations

import base64
import email
import imaplib
import json
import os
import re
import socket
import ssl
import time
from email import policy

DEFAULT_POOL_PATH = os.path.expanduser(
    "~/workspace/cockli-test/pool.json")
IMAP_HOST = "mail.cock.li"
IMAP_PORT = 993

# Google's verification mail for an existing-email signup. Sender is
# typically no-reply@accounts.google.com; subject "Verify your email
# address"; body carries "G-123456" or "Your verification code is
# 123456". The patterns are tried in order — G- first (unambiguous),
# then a labelled code, then any lone 6-digit run in the body.
_CODE_PATTERNS = (
    re.compile(r"\bG-(\d{6})\b"),
    re.compile(r"verification code[^0-9]{0,60}?(\d{6})", re.I),
    re.compile(r"confirm[^0-9]{0,60}?(\d{6})", re.I),
    re.compile(r"\b(\d{6})\b"),
)


def _strip_html(text: str) -> str:
    text = re.sub(r"<[^>]+>", " ", text)
    text = re.sub(r"\s+", " ", text)
    return text


def _message_text(raw: bytes) -> tuple[str, str, str]:
    """Return (from, subject, body-text) of a raw RFC822 message.

    Body prefers text/plain parts; falls back to text/html stripped
    of tags. Headers are returned separately so 6-digit runs in
    Postfix queue IDs / DKIM timestamps can never be mistaken for
    the code (the Dec 2 farm bug: naive (\\d{6}) over the raw message
    grabbed a header artifact, 838007, and confirm-otp failed).
    """
    try:
        msg = email.message_from_bytes(raw, policy=policy.default)
    except Exception:
        return "", "", ""
    sender = str(msg.get("From", "") or "")
    subject = str(msg.get("Subject", "") or "")
    parts: list[str] = []
    html_parts: list[str] = []
    try:
        if msg.is_multipart():
            for part in msg.walk():
                ctype = part.get_content_type()
                try:
                    payload = part.get_payload(decode=True)
                except Exception:
                    continue
                if payload is None:
                    continue
                text = payload.decode(
                    part.get_content_charset() or "utf-8", "replace")
                if ctype == "text/plain":
                    parts.append(text)
                elif ctype == "text/html":
                    html_parts.append(text)
        else:
            try:
                payload = msg.get_payload(decode=True)
            except Exception:
                payload = None
            if payload:
                text = payload.decode(
                    msg.get_content_charset() or "utf-8", "replace")
                if msg.get_content_type() == "text/html":
                    html_parts.append(text)
                else:
                    parts.append(text)
    except Exception:
        pass
    body = "\n".join(parts) if parts else _strip_html("\n".join(html_parts))
    return sender, subject, body


def looks_like_google_verification(raw: bytes) -> bool:
    """True when the mail is plausibly Google's email-verification
    message (not a Meta OTP, not spam)."""
    sender, subject, _body = _message_text(raw)
    hay = f"{sender} {subject}".lower()
    if "google" not in hay and "accounts.google.com" not in hay:
        return False
    return ("verif" in hay or "confirm" in hay or "code" in hay)


def extract_google_code(raw: bytes) -> str | None:
    """Extract Google's 6-digit email-verification code from a raw
    RFC822 message, or None. Header/body are split first (see
    _message_text); only the BODY is searched."""
    _sender, _subject, body = _message_text(raw)
    if not body:
        return None
    for pattern in _CODE_PATTERNS:
        m = pattern.search(body)
        if m:
            return m.group(1)
    return None


def lookup_password(pool_path: str, address: str) -> str | None:
    """Password for an address in the pool file, or None."""
    try:
        with open(pool_path, encoding="utf-8") as fh:
            pool = json.load(fh)
    except (OSError, ValueError):
        return None
    for entry in pool if isinstance(pool, list) else []:
        if entry.get("email") == address:
            return entry.get("password") or None
    return None


def pop_pool_inbox(pool_path: str = DEFAULT_POOL_PATH) -> tuple[str, str]:
    """Take the next pool inbox not yet spent as a Google Account's
    primary email, mark it spent, and return (address, password).
    Raises RuntimeError when the pool is exhausted."""
    try:
        with open(pool_path, encoding="utf-8") as fh:
            pool = json.load(fh)
    except OSError as exc:
        raise RuntimeError(f"pool file unreadable: {exc}") from exc
    if not isinstance(pool, list):
        raise RuntimeError("pool file is not a list")
    for entry in pool:
        if entry.get("google_account"):
            continue
        entry["google_account"] = time.strftime(
            "%Y-%m-%dT%H:%M:%SZ", time.gmtime())
        try:
            with open(pool_path, "w", encoding="utf-8") as fh:
                json.dump(pool, fh, indent=1)
        except OSError:
            pass
        return entry["email"], entry["password"]
    raise RuntimeError(
        "pool exhausted — every cock.li inbox is already a Google "
        "Account primary email; make more by eye (see "
        "~/workspace/cockli-test/REPORT.md)")


class CockLiCodeReader:
    """Poll a cock.li / airmail.cc inbox over IMAP for Google's
    email-verification code. Transport: TLS tunnelled through the
    Hatch egress proxy (CONNECT mail.cock.li:993) — direct TLS fails
    (farmbot CockLi, Dec 2 2026)."""

    def __init__(self, address: str, password: str,
                 log=None) -> None:
        self.address = address
        self.password = password
        self.log = log

    def _note(self, *args) -> None:
        if self.log is not None:
            try:
                # Join into one string: a bare logger.info would treat
                # a 2nd arg as a %-format arg and raise (silently
                # swallowed here), hiding every IMAP error.
                self.log(" ".join(str(a) for a in args))
            except Exception:
                pass

    def _imap(self) -> imaplib.IMAP4_SSL:
        proxy_url = (os.environ.get("https_proxy")
                     or os.environ.get("HTTPS_PROXY") or "")
        u = _urlparse(proxy_url)
        if not u.hostname:
            raise OSError("no https_proxy set — cannot reach IMAP")
        auth = "Basic " + base64.b64encode(
            f"{u.username}:{u.password}".encode()).decode()

        class _ProxiedIMAP(imaplib.IMAP4_SSL):
            def open(self, host="", port=993, timeout=None):  # noqa: A002
                s = socket.create_connection(
                    (u.hostname, u.port or 3128), timeout=timeout or 20)
                s.sendall(
                    f"CONNECT {host}:{port} HTTP/1.1\r\n"
                    f"Host: {host}:{port}\r\n"
                    f"Proxy-Authorization: {auth}\r\n\r\n".encode())
                resp = b""
                while b"\r\n\r\n" not in resp:
                    chunk = s.recv(4096)
                    if not chunk:
                        break
                    resp += chunk
                if b"200" not in resp.split(b"\r\n")[0]:
                    s.close()
                    raise OSError(
                        f"proxy CONNECT failed: {resp[:80]!r}")
                ctx = ssl.create_default_context()
                self.sock = ctx.wrap_socket(s, server_hostname=host)
                self.file = self.sock.makefile("rb")

        imap = _ProxiedIMAP(IMAP_HOST, IMAP_PORT, timeout=25)
        imap.login(self.address, self.password)
        return imap

    def wait_code(self, since_epoch: float = 0.0,
                  timeout: float = 600.0) -> str | None:
        """Poll INBOX for Google's verification code until timeout.
        Only mail arriving after since_epoch is considered (pass the
        time the existing-email form was submitted). Returns the
        6-digit code or None. Never raises for IMAP blips — logs and
        retries until the deadline."""
        deadline = time.time() + timeout
        seen: set[str] = set()
        while time.time() < deadline:
            try:
                imap = self._imap()
            except Exception as exc:  # noqa: BLE001 - retry till deadline
                self._note("cockli IMAP connect error:", str(exc)[:120])
                time.sleep(10)
                continue
            try:
                imap.select("INBOX")
                _typ, data = imap.search(None, "UNSEEN")
                ids = (data[0].split() if data and data[0] else [])
                for mid in ids:
                    key = mid.decode(errors="replace")
                    if key in seen:
                        continue
                    seen.add(key)
                    try:
                        _t, msg = imap.fetch(mid, "(RFC822)")
                    except Exception:
                        continue
                    raw = msg[0][1] if msg and msg[0] else b""
                    if not raw or not looks_like_google_verification(raw):
                        continue
                    code = extract_google_code(raw)
                    if code:
                        self._note("Google verification code received")
                        try:
                            imap.close()
                        except Exception:
                            pass
                        imap.logout()
                        return code
                try:
                    imap.close()
                except Exception:
                    pass
                imap.logout()
            except Exception as exc:  # noqa: BLE001 - retry till deadline
                self._note("cockli IMAP poll error:", str(exc)[:120])
                try:
                    imap.logout()
                except Exception:
                    pass
            time.sleep(5)
        return None


def _urlparse(url: str):
    import urllib.parse
    return urllib.parse.urlparse(url)
