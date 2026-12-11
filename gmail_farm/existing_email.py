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
import logging
import os
import re
import socket
import ssl
import tempfile
import time
from email import policy

_log = logging.getLogger(__name__)

DEFAULT_POOL_PATH = os.path.expanduser(
    "~/workspace/cockli-test/pool.json")
IMAP_HOST = "mail.cock.li"
IMAP_PORT = 993

# Folders polled for the code, in order (run 464): INBOX first
# (existing behaviour), then Spam — a code mail filed as spam used
# to read as "no code arrived". L1: also "Junk" (cock.li/airmail
# spam folder) and "[Gmail]/Spam" (Gmail IMAP name). A folder that
# does not exist on the server is skipped, not an error.
_SEARCH_FOLDERS = ("INBOX", "Spam", "Junk", "[Gmail]/Spam")

# F4 (Dec 11 audit): after this many completed polls with no code
# (~60 s live: 12 polls x ~5 s sleep), also SEARCH ALL in every
# search folder (INBOX, Spam, Junk, [Gmail]/Spam).
# wait_code SEARCHes UNSEEN only; another client that FETCHes the
# code mail without PEEK marks it SEEN and the UNSEEN search then
# never sees it (Dec 5 row-25 candidate: the code arrived, the
# reader still returned None, mechanism never proven). The fallback
# re-scans INBOX including SEEN mail, guarded by the same
# since_epoch Date check (120 s grace) and the per-instance UID
# seen set, so a stale code from an earlier attempt still cannot
# be submitted.
_ALL_SEARCH_AFTER_POLLS = 12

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


class CodeReadError(Exception):
    """wait_code failed in a way 'no code arrived' cannot describe.

    kind is 'imap_unreachable' (no IMAP connection ever succeeded),
    'imap_poll_unstable' (connected at least once, but no poll ever
    completed — every later connect or poll failed, i.e. the
    transport died mid-wait, not "Google never sent a code"), or
    'code_unparseable' (a Google verification mail arrived but no
    6-digit code could be extracted from it). Callers stage this as
    'error', not 'blocked: no code arrived'."""

    def __init__(self, kind: str, detail: str = "") -> None:
        super().__init__(detail or kind)
        self.kind = kind
        self.detail = detail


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


def _atomic_write_json(path: str, data) -> None:
    """Write JSON atomically: tmp file in the same dir + os.replace.

    A plain ``open(path, "w")`` truncates first, so a failure between
    truncate and dump (disk full, VM replacement, crash) leaves a
    0-byte pool file and every later pool operation fails (D2/D3,
    Dec 11 audit). With replace, the file is either fully replaced
    or untouched. Raises OSError on failure; the tmp file is removed.
    """
    directory = os.path.dirname(path) or "."
    fd, tmp = tempfile.mkstemp(dir=directory, prefix=".pool-",
                               suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(data, fh, indent=1)
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def pop_pool_inbox(pool_path: str = DEFAULT_POOL_PATH) -> tuple[str, str]:
    """Take the next pool inbox not yet spent as a Google Account's
    primary email, mark it spent, and return (address, password).
    Raises RuntimeError when the pool is exhausted. M5: a malformed
    entry (missing email/password) is skipped and logged instead of
    raising -- one bad entry used to block the whole pool even when
    later entries were usable."""
    try:
        with open(pool_path, encoding="utf-8") as fh:
            pool = json.load(fh)
    except (OSError, ValueError) as exc:
        raise RuntimeError(f"pool file unreadable: {exc}") from exc
    if not isinstance(pool, list):
        raise RuntimeError("pool file is not a list")
    for entry in pool:
        if entry.get("google_account"):
            continue
        if not entry.get("email") or not entry.get("password"):
            _log.warning(
                "pop_pool_inbox: skipping malformed pool entry "
                "(missing email/password): %r", entry)
            continue
        entry["google_account"] = time.strftime(
            "%Y-%m-%dT%H:%M:%SZ", time.gmtime())
        try:
            _atomic_write_json(pool_path, pool)
        except OSError as exc:
            raise RuntimeError(
                "pool mark not persisted — inbox NOT spent, fix the "
                f"pool file by hand: {exc}") from exc
        return entry["email"], entry["password"]
    raise RuntimeError(
        "pool exhausted — every cock.li inbox is already a Google "
        "Account primary email; make more by eye (see "
        "~/workspace/cockli-test/REPORT.md)")


def mark_pool_inbox(pool_path: str, address: str) -> bool:
    """Mark one pool inbox spent as a Google Account primary email
    (set ``google_account`` to the current UTC timestamp) and return
    True; False when the address is not in the pool or is already
    marked (file untouched in that case).

    Why this exists (Dec 11 2026, helper 505 gap G10):
    explicit-address mode (``--existing-email <address>``) looked
    the password up but never marked the inbox, so a later ``pool``
    run could pop the same inbox again and spend it twice. Pool
    mode marks at pop time (pop_pool_inbox); call this only when
    step 1 actually created the account (stage "created"), never
    on a failed attempt — a failed attempt leaves the inbox
    reusable. Unlike pop_pool_inbox, a write failure returns
    False instead of passing silently, so the caller can log it.
    """
    try:
        with open(pool_path, encoding="utf-8") as fh:
            pool = json.load(fh)
    except (OSError, ValueError):
        return False
    if not isinstance(pool, list):
        return False
    for entry in pool:
        if entry.get("email") != address:
            continue
        if entry.get("google_account"):
            return False
        entry["google_account"] = time.strftime(
            "%Y-%m-%dT%H:%M:%SZ", time.gmtime())
        try:
            _atomic_write_json(pool_path, pool)
        except OSError:
            return False
        return True
    return False


def release_pool_inbox(pool_path: str, address: str) -> bool:
    """Clear the ``google_account`` mark for one inbox and return
    True; False when the address is not in the pool or carries no
    mark (file untouched in that case).

    Why this exists (Dec 10 2026 audit, gap 1): ``pop_pool_inbox``
    marks an inbox spent at POP time, before any Google Account
    exists. Every run that then hits the phone wall at step 1 burns
    the inbox in bookkeeping even though no account was created —
    7 of the 8 pool inboxes carry a mark (musefarmjn2agg@airmail.cc
    is unmarked, the last fresh inbox — verified Dec 11 04:36 CET,
    pool.json mtime Dec 10 18:40 UTC), yet the Dec 7 04:42 anchor
    sign-in proved at least one of those accounts does not exist
    ("Google does not know this account"). The marks are therefore
    unreliable: an inbox whose step-1 claim was a false positive
    (run 84) or which died at the phone wall must be released back
    into the pool before a clean run, or ``pool`` mode pops nothing.
    Only call this when the account is PROVEN not to exist (anchor
    sign-in ``not_found``, or the run never passed the username
    step); never release an inbox that may hold a real Google
    Account — one inbox is one Google Account, ever. The Muse-farm
    ``used`` flag is untouched."""
    try:
        with open(pool_path, encoding="utf-8") as fh:
            pool = json.load(fh)
    except (OSError, ValueError):
        return False
    if not isinstance(pool, list):
        return False
    for entry in pool:
        if entry.get("email") != address:
            continue
        if not entry.get("google_account"):
            return False
        del entry["google_account"]
        try:
            _atomic_write_json(pool_path, pool)
        except OSError:
            return False
        return True
    return False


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
        # Per-instance seen set (run 152 §1.3, PEEK risk): the same
        # reader serves both the step-1 wait and the Gmail-add wait,
        # and BODY.PEEK[] leaves fetched mail UNSEEN, so a code mail
        # returned by the first wait would be re-read by the second.
        # Keys are folder-qualified IMAP UIDs ("INBOX:123", run 464):
        # UIDs are stable when another client expunges mail, while
        # sequence numbers shift — the old sequence-number keys
        # could re-read a stale code (or skip a fresh one) after an
        # expunge between the two waits.
        self._seen: set[str] = set()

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
        # D7 (run 522, Dec 11 2026): only send Proxy-Authorization
        # when the proxy URL carries credentials — a credential-less
        # https_proxy used to send "Basic None:None", which fails as
        # a confusing 407 instead of a clear error.
        auth = None
        if u.username:
            auth = "Basic " + base64.b64encode(
                f"{u.username}:{u.password or ''}".encode()).decode()

        class _ProxiedIMAP(imaplib.IMAP4_SSL):
            def open(self, host="", port=993, timeout=None):  # noqa: A002
                s = socket.create_connection(
                    (u.hostname, u.port or 3128), timeout=timeout or 20)
                request = (f"CONNECT {host}:{port} HTTP/1.1\r\n"
                           f"Host: {host}:{port}\r\n")
                if auth:
                    request += f"Proxy-Authorization: {auth}\r\n"
                request += "\r\n"
                s.sendall(request.encode())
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

    def _scan_uids(self, imap, folder: str, uids,
                   since_epoch: float,
                   unparseable: list[str]) -> str | None:
        """Scan UIDs newest-first for a Google verification code.

        Returns the code, or None. UIDs already in the per-instance
        seen set are skipped (never re-read). Google-looking mail
        with no extractable code is recorded in ``unparseable``
        (the caller raises code_unparseable at the deadline). Mail
        dated before since_epoch - 120 s is skipped as stale
        (run 68 guard); a missing/unparseable Date fails open.
        Shared by the UNSEEN pass and the F4 ALL fallback so the
        two searches cannot drift apart."""
        # Newest first (run 144): after a resubmit the inbox holds
        # two code mails and the older one is superseded — returning
        # it first submits a dead code and the one-shot guard ends
        # the attempt.
        for uid in reversed(uids):
            key = (f"{folder}:"
                   f"{uid.decode(errors='replace')}")
            if key in self._seen:
                continue
            self._seen.add(key)
            try:
                _t, msg = imap.uid(
                    "FETCH", uid, "(BODY.PEEK[])")
            except Exception:
                continue
            raw = msg[0][1] if msg and msg[0] else b""
            if not raw or not looks_like_google_verification(raw):
                continue
            # Parse subject/date once per mail, before the stale
            # check, and reuse in both branches below (run 152
            # §1.3 C4 gap fix: the stale-check block used to parse
            # only inside `if since_epoch:`). Subject/date only —
            # never body text — so no code or PII leaks into the log.
            _subject = ""
            _date = ""
            try:
                _parsed = email.message_from_bytes(
                    raw, policy=policy.default)
                _subject = _parsed.get("Subject", "") or ""
                _date = _parsed.get("Date", "") or ""
            except Exception:
                pass
            # since_epoch (run 68 bug fix): it was accepted and
            # ignored, so a stale UNSEEN code mail from an earlier
            # attempt in the same inbox would be submitted first
            # (expired -> rejection, and the single-attempt flag
            # then blocks any retry). Skip mail dated before the
            # form submit (120 s grace for clock skew); fail open
            # if no Date.
            if since_epoch:
                try:
                    _dt = email.utils.parsedate_to_datetime(
                        _date) if _date else None
                    if _dt is not None:
                        _epoch = _dt.timestamp()
                        if _epoch < since_epoch - 120:
                            self._note(
                                "skipping stale Google code "
                                "mail dated",
                                _date[:40])
                            continue
                except Exception:
                    pass
            code = extract_google_code(raw)
            if code:
                self._note("Google verification code received")
                return code
            # Google-looking mail with no extractable code: log
            # loudly and remember it instead of silently continuing
            # (run 152 §1.3 C4). The per-instance `seen` set
            # prevents duplicate appends within and across calls on
            # this reader.
            self._note("Google verification mail arrived but "
                       "no 6-digit code could be extracted:",
                       _subject[:60], _date[:40])
            unparseable.append(
                f"{_subject[:60]} | {_date[:40]}")
        return None

    def wait_code(self, since_epoch: float = 0.0,
                  timeout: float = 600.0) -> str | None:
        """Poll INBOX (then Spam) for Google's verification code until
        timeout. Only mail arriving after since_epoch is considered
        (pass the time the existing-email form was submitted). Seen
        mail is tracked by folder-qualified IMAP UID ("INBOX:123"),
        so an expunge by another client between the step-1 and
        step-2 waits cannot shift a seen mail back into view.
        F4: after 12 polls with no code, also SEARCH ALL in every
        search folder — a code mail another client marked SEEN is
        invisible to the UNSEEN search, and the fallback re-scans
        it under the same since_epoch guard.
        Returns the 6-digit code, or None on a plain timeout with
        healthy polling and no mail. Raises CodeReadError when the
        failure is diagnosable: 'imap_unreachable' (no IMAP
        connection ever succeeded), 'imap_poll_unstable' (connected
        at least once but no poll ever completed — the transport died
        mid-wait), or 'code_unparseable' (a Google verification mail
        arrived but no 6-digit code could be extracted). Every
        completed poll is logged (poll number, per-folder unseen /
        new counts, elapsed time), so a timeout with no code is
        distinguishable in the log from a wait that never really
        polled (run 485: the Dec 5 row-25 reader returned None
        although the code had arrived, and the log could not tell
        healthy polling from silent transport failure)."""
        deadline = time.time() + timeout
        start = time.time()
        polls = 0
        poll_errors = 0
        last_transport_error = ""
        connected_once = False
        connect_failures = 0
        first_connect_error = ""
        unparseable: list[str] = []   # "subject | date" of each
                                      # Google-looking mail with no code
        while time.time() < deadline:
            try:
                imap = self._imap()
            except Exception as exc:  # noqa: BLE001 - retry till deadline
                if not first_connect_error:
                    first_connect_error = str(exc)[:120]
                last_transport_error = str(exc)[:120]
                connect_failures += 1
                self._note("cockli IMAP connect error:", str(exc)[:120])
                if not connected_once and connect_failures >= 3:
                    # Never connected: each failed _imap() can block
                    # up to the 25 s connect timeout before the 10 s
                    # sleep, so this lands after up to ~105 s, not
                    # ~30 s. A proxy/config fault, not "Google never
                    # sent a code".
                    raise CodeReadError(
                        "imap_unreachable", first_connect_error)
                time.sleep(10)
                continue
            connected_once = True
            connect_failures = 0
            try:
                # UID-based seen tracking (run 464): sequence numbers
                # shift when another client expunges mail, so the
                # seen set keys on folder-qualified UIDs, which are
                # stable for the life of the mailbox. Spam is polled
                # after INBOX — a code mail filed there used to read
                # as "no code arrived".
                poll_summary: list[str] = []
                code = None
                for folder in _SEARCH_FOLDERS:
                    _typ, _d = imap.select(folder)
                    if _typ != "OK":
                        continue  # no such folder on this server
                    _typ, data = imap.uid("SEARCH", None, "UNSEEN")
                    uids = (data[0].split() if data and data[0] else [])
                    # New = not already seen: the count that decides
                    # whether this poll could possibly find a code.
                    _new = sum(
                        1 for _u in uids
                        if (f"{folder}:"
                            f"{_u.decode(errors='replace')}")
                        not in self._seen)
                    poll_summary.append(
                        f"{folder} unseen={len(uids)} new={_new}")
                    code = self._scan_uids(
                        imap, folder, uids, since_epoch, unparseable)
                    if code:
                        break
                if not code and polls >= _ALL_SEARCH_AFTER_POLLS:
                    # F4 (Dec 11 audit, extended Dec 11 run 21:35):
                    # late-wait fallback — the UNSEEN search above
                    # cannot see a code mail another client already
                    # marked SEEN, so re-scan ALL folders including
                    # SEEN mail. Same seen set and since_epoch guard
                    # as the UNSEEN pass, so a stale code still
                    # cannot be submitted; pool inboxes are
                    # near-empty, so the extra FETCHes are bounded
                    # to the few mails already seen.
                    for folder in _SEARCH_FOLDERS:
                        _typ, _d = imap.select(folder)
                        if _typ != "OK":
                            continue  # no such folder on this server
                        _typ, data = imap.uid("SEARCH", None, "ALL")
                        all_uids = (data[0].split()
                                    if data and data[0] else [])
                        _all_new = sum(
                            1 for _u in all_uids
                            if (f"{folder}:"
                                f"{_u.decode(errors='replace')}")
                            not in self._seen)
                        poll_summary.append(
                            f"{folder} all={len(all_uids)} "
                            f"new={_all_new}")
                        code = self._scan_uids(
                            imap, folder, all_uids, since_epoch,
                            unparseable)
                        if code:
                            break
                if code:
                    try:
                        imap.close()
                    except Exception:
                        pass
                    # D1 (Dec 11 audit): a bare logout() here
                    # discards a FOUND code — a dead socket on
                    # the flaky egress raises, the outer poll
                    # handler swallows it, and the code is
                    # already in _seen so no later poll re-reads
                    # it. Logout failure must never lose a code.
                    try:
                        imap.logout()
                    except Exception:
                        pass
                    return code
                # One full pass over both folders with no code found:
                # log it, so the log proves the wait really polled.
                polls += 1
                self._note(
                    f"cockli IMAP poll {polls}: "
                    + ", ".join(poll_summary)
                    + f", no code yet, T+{int(time.time() - start)}s")
                try:
                    imap.close()
                except Exception:
                    pass
                # D1 (Dec 11 audit): same bare-logout hazard as the
                # code-found branch — a raising logout here only
                # inflates the poll-error count, but it is the same
                # one-line wrap, so fix it too.
                try:
                    imap.logout()
                except Exception:
                    pass
            except Exception as exc:  # noqa: BLE001 - retry till deadline
                poll_errors += 1
                last_transport_error = str(exc)[:120]
                self._note("cockli IMAP poll error:", str(exc)[:120])
                try:
                    imap.logout()
                except Exception:
                    pass
            time.sleep(5)
        if connected_once and polls == 0 and (
                poll_errors > 0 or connect_failures > 0):
            # Connected at least once, but no poll ever completed:
            # the transport died mid-wait. Returning None here would
            # read as "Google never sent a code" (Dec 5 row-25
            # candidate 3) — raise so the caller stages it as an
            # error with the last transport failure attached.
            raise CodeReadError(
                "imap_poll_unstable",
                last_transport_error or first_connect_error)
        if unparseable:
            raise CodeReadError(
                "code_unparseable",
                f"{len(unparseable)} Google verification mail(s) "
                f"arrived but yielded no code: {unparseable[-1]}")
        return None


def _urlparse(url: str):
    import urllib.parse
    return urllib.parse.urlparse(url)
