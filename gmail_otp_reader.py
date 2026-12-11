#!/usr/bin/env python3
"""Read a Muse OTP code from a newly created Gmail inbox.

Standalone reader for the gmail-farm -> farm22 chain (run 171 design,
built run 173 as a staged diff -- NOT landed, NOT live-tested).

The consumer is farm22's staged ``GmailInbox.wait_code`` (staged diff
``farm22-handoff-patch-staged-run169.diff`` + amendment
``farm22-handoff-amendment-staged-run172.diff``), which shells out to
this script as::

    [sys.executable, reader,
     "--profile-dir", profile_dir,
     "--since", str(since),
     "--timeout", str(int(timeout))]
    [+ "--chrome-bin", chrome_bin]   # only if the handoff has chrome_bin
    [+ "--handoff", handoff_path]    # run 172 amendment (A)

and parses the result as: exit 0 + stdout matching ``^\\d{6}$`` is the
code; exit 2 is a Google session challenge (STOP, no human step);
anything else is "" plus the first stderr line (<=120 chars).

Contract (non-negotiable, from the staged consumer):
  * stdout contains ONLY the bare 6-digit code + newline on success.
    Every diagnostic goes to stderr (and the run log file).
  * Exit codes: 0 = code found; 1 = clean timeout (Gmail loaded,
    inbox readable, no eligible Muse mail); 2 = session challenge /
    dead session with no credentials to recover; 3 = local/config
    failure (bad args, missing profile, driver won't start, profile
    locked, selenium missing, unexpected reader error); 4 =
    transport/UI failure (Gmail never loaded / host gate failed).
  * The reader must exit before the consumer's ``timeout + 60`` wall
    on every path: polling stops at ``deadline - 10s`` and driver
    shutdown is bounded (``SHUTDOWN_SECONDS`` per step, run-174
    finding 4). Driver START hangs are bounded only by the consumer
    wall -- the consumer's ``subprocess.run(timeout=timeout + 60)``
    raises ``TimeoutExpired`` there.
  * Never log the code, the password, or message bodies -- only
    sender/subject prefixes and counts.

DOM STATUS -- READ THIS BEFORE EDITING SELECTORS:
  No mail.google.com selector in this file has been observed against a
  live Gmail inbox. The row-parsing candidates in
  ``parse_thread_list`` (``tr.zA``, ``span.yW``/``span.zF``,
  ``span.zT``/``span.bqe``, ``data-legacy-thread-id``,
  ``a[href*="#inbox/"]``) are taken from run-171 design §2.4 as
  CANDIDATES to confirm or reject against the --probe dump. The
  message-open path therefore:
    - opens a thread ONLY through a navigable ``#inbox/<id>`` href,
    - reads body text through the generic ``body`` tag (not a
      Gmail-specific pane selector),
    - raises ``SelectorsNotPinnedError`` when a thread has no href,
      instead of guessing a pane selector.
  The --probe mode exists precisely to pin these selectors on the
  first live Gmail: run it before any chain attempt and update the
  candidates from its dump (page source + screenshot in --out-dir).

Stale-code guard (three layers, run-171 §3.2):
  1. Poll-0 snapshot exclusion: any thread visible in the first poll
     is ineligible forever.
  2. --since date filter: a candidate message's date must be
     >= since - 120s when parseable; unparseable dates fail open ONLY
     for threads that passed layer 1.
  3. Newest-first + seen-set: candidates iterate newest first; a
     thread already checked is never re-checked.
  4. Google-mail exclusion: any thread from a Google sender (display
     name "Google" or a google.com address), or with a "Verify your
     email" subject, is skipped even if it yields a 6-digit code (a
     G-123456 code submitted to Muse burns the attempt). The
     whole-body fallback accepts a labelled "Confirmation code" match
     only, with G-###### codes stripped first (run-174 finding 2).

Usage (standalone):
    GMAIL_FARM_CHROME_BIN=/path/to/chrome .venv/bin/python \\
        gmail_otp_reader.py --profile-dir profiles/vm-warm1 \\
        --since $(date +%s) --timeout 590 [--probe]

No browser is started for a bad invocation (arg validation first).
"""

import argparse
import html as _html
import json
import os
import re
import sys
import threading
import time
from html.parser import HTMLParser
from urllib.parse import urlparse
import urllib.request

# ---------------------------------------------------------------------------
# Exit codes (run-171 §4)
# ---------------------------------------------------------------------------
EXIT_CODE = 0
EXIT_TIMEOUT = 1
EXIT_CHALLENGE = 2
EXIT_LOCAL = 3
EXIT_UNAVAILABLE = 4

# Stale-code guard constants (run-171 §2.1/§3.2).
SINCE_GRACE_SECONDS = 120      # clock-skew grace around --since
POLL_SECONDS = 10              # wait_poll precedent (farm22)
SHUTDOWN_RESERVE_SECONDS = 10  # stop polling this far before deadline
SHUTDOWN_SECONDS = 10  # bound per driver-shutdown step (run-174
# finding 4): a hanging driver.quit must not eat the consumer wall
MAX_THREADS_DUMPED = 10        # --probe dumps the newest 10 threads

INBOX_URL = "https://mail.google.com/?hl=en"
MYACCOUNT_URL = "https://myaccount.google.com/?hl=en"
# Basic-HTML view: server-rendered inbox, no JS UI, no dynamic row
# selectors. Second transport for the OTP read (run 295): same signed-in
# session (cookies harvested from the live driver), different failure
# surface from the Selenium DOM poll -- survives selector drift,
# JS-render failure and thread-row parse failure.
BASIC_HTML_URL = "https://mail.google.com/mail/u/0/h/"
HTTP_FALLBACK_RESERVE_SECONDS = 120  # DOM poll keeps timeout-reserve;
# the HTTP poll gets the last 120 s. farm22 gives the reader 590 s, so
# the split is 470 s DOM + 120 s HTTP.
HTTP_FALLBACK_MAX_THREADS = 3  # newest threads opened per HTTP poll
HTTP_FALLBACK_MIN_SECONDS = 30  # skip the fallback if less remains

# Inbox markers, copied from _add_gmail (browser.py:2632-2656).
# Duplicated (not imported) because browser.py has no standalone
# helper for them -- _add_gmail inlines the same check.
INBOX_MARKER_PAIRS = (
    ("compose", "inbox"),
    ("nouveau message", "boîte de réception"),
)

# Challenge-page substrings, copied from _verify_created
# (browser.py:3650-3680). Duplicated for the same reason: no
# standalone helper exists in browser.py.
CHALLENGE_MARKERS = (
    "recaptcha", "are you a robot", "êtes-vous un robot",
    "unusual traffic", "trafic inhabituel",
    "verify it's you", "verify it’s you", "verify it",
    "2-step verification",
)

GOOGLE_SENDER_HINTS = ("google",)  # matches the "Google" display name
# in list rows AND google.com addresses (run-174 finding 3: rows show
# the display name, not the raw address). The Muse sender is "Muse",
# so there is no collision.
GOOGLE_SUBJECT_HINTS = ("verify your email",)


class SelectorsNotPinnedError(Exception):
    """A thread cannot be opened: no navigable href and the row
    selectors are still unconfirmed candidates (run-171 §2.4).

    This is raised, never silently swallowed into a wrong code: until
    the --probe dump pins the selectors, the message-open path has no
    verified way to reach a message body. The poll loop logs it once
    and falls back to whole-body extraction only when the poll-0
    snapshot contains no code-bearing mail (run-171 §2.4 fallback)."""


class ReaderError(Exception):
    """Local failure mapped to exit 3. Carries the first-stderr-line
    text (<=120 chars) as its message."""

    def __init__(self, first_line):
        super().__init__(first_line)
        self.first_line = first_line[:120]


# ---------------------------------------------------------------------------
# Code extraction -- copied VERBATIM from farm22.py _as_str (:645-657)
# and _extract_code (:659-676). Do not "improve" the patterns offline;
# they were proven against temp-mail Muse OTPs. (run-171 §3.1)
# ---------------------------------------------------------------------------
def _as_str(v):
    """Coerce a provider field to a string. mail.tm returns the message
    `html` (and sometimes `text`) as a LIST of strings, not a string —
    passing it straight to re.* raises 'expected string or bytes-like
    object, got list' and the OTP is missed even though it arrived."""
    if v is None:
        return ""
    if isinstance(v, str):
        return v
    if isinstance(v, (list, tuple)):
        return " ".join(_as_str(x) for x in v)
    return str(v)


def _extract_code(blob, exclude=None):
    """Find a 6-digit OTP code in text/html. Prefers the labelled
    'Confirmation code' match; falls back to any 6-digit number."""
    exclude = exclude or set()
    if not blob:
        return None
    blob = _as_str(blob)
    blob = re.sub(r"=\r?\n", "", blob)
    blob = re.sub(r"=([0-9A-Fa-f]{2})",
                  lambda mm: chr(int(mm.group(1), 16)), blob)
    m = re.search(r"Confirmation code\s*[^0-9]{0,10}(\d{6})", blob)
    if m and m.group(1) not in exclude:
        return m.group(1)
    for f in re.findall(r"(?<!\d)(\d{6})(?!\d)", blob):
        if f not in exclude:
            return f
    return None


def _extract_fallback_code(body):
    """Whole-body fallback extraction for run_poll (run-174 finding 2).

    Labelled 'Confirmation code' match ONLY, with G-###### codes
    stripped first. The bare 6-digit fallback in _extract_code would
    return a Google verify mail's G-123456 as the Muse code -- and on
    the first live run the row selectors are unconfirmed, so the
    fallback may be the ONLY extraction path. A bare 6-digit number
    with no label is never accepted here."""
    if not body:
        return None
    body = _as_str(body)
    body = re.sub(r"G-\d{6}", " ", body)
    m = re.search(r"Confirmation code\s*[^0-9]{0,10}(\d{6})", body)
    return m.group(1) if m else None


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------
def build_parser():
    p = argparse.ArgumentParser(
        prog="gmail_otp_reader.py",
        description="Read a Muse OTP code from a Gmail inbox via the "
                    "creating Chrome profile (farm22 GmailInbox consumer).")
    p.add_argument("--profile-dir", required=True,
                   help="Chrome profile dir that created the Gmail "
                        "(e.g. profiles/vm-warm1, absolute preferred)")
    p.add_argument("--since", required=True, type=float,
                   help="epoch seconds of send_otp; mail is eligible "
                        "only if dated >= since - 120s")
    p.add_argument("--timeout", type=float, default=590,
                   help="poll deadline in seconds (default 590; "
                        "farm22 wait_timeout)")
    p.add_argument("--chrome-bin", default=None,
                   help="Chrome binary path (sets GMAIL_FARM_CHROME_BIN "
                        "for the child driver)")
    p.add_argument("--handoff", default=None,
                   help="handoff JSON path; supplies email/password for "
                        "the sign-in fallback (run 172 amendment A). "
                        "Without it, a dead session exits 2.")
    p.add_argument("--headed", action="store_true",
                   help="debug only: run headed (needs Xvfb :99 on VM)")
    p.add_argument("--probe", action="store_true",
                   help="diagnostic mode: dump the inbox structure "
                        "(newest 10 threads) without extracting a code; "
                        "exits 1 on a readable inbox")
    p.add_argument("--out-dir", default="runs",
                   help="where stage artifacts go (default runs/)")
    p.add_argument("--no-http-fallback", action="store_true",
                   help="disable the basic-HTML HTTP fallback (DOM poll "
                        "only; debugging / probe parity)")
    return p


def parse_args(argv=None):
    return build_parser().parse_args(argv)


# ---------------------------------------------------------------------------
# Driver seams -- thin wrappers over gmail_farm.browser machinery.
# Each is a module-level function so tests can monkeypatch the seam
# without a real Chrome. Reuse table (run-171 §1, line numbers
# verified against browser.py @ 3e71d44):
#   create_driver  browser.py:1095-1334  (--user-data-dir :1240,
#                  chrome bin from GMAIL_FARM_CHROME_BIN :1228-1229)
#   close_driver   browser.py:1336-1347  (driver.quit + local proxy stop)
#   _load_page     browser.py:1438-1462  (GET + error-page retry)
#   _verify_signed_in browser.py:3419-3447 (myaccount probe, verbatim)
#   _sign_in_as_anchor browser.py:3319-3418 (identifier->password flow;
#                  verdicts signed_in|not_found|wrong_password|
#                  challenge|unknown)
# Lazy imports: the reader must fail fast with exit 3 (not an
# ImportError traceback) when the running interpreter lacks selenium
# (run-171 §0.1 item 4 -- farm22's sys.executable may not have it).
# ---------------------------------------------------------------------------
def _browser_module():
    try:
        from gmail_farm import browser
    except ImportError as exc:
        raise ReaderError(f"selenium-missing: {exc}".replace("\n", " "))
    return browser


def build_driver(args):
    """Start Chrome on the creating profile. Raises ReaderError (exit 3)
    on any start failure; profile-lock is named explicitly."""
    # Three-gate guard, direct (helper 481, O1 hardening): enforce
    # here instead of relying only on create_driver's default
    # google_contact=True, so a future edit adding
    # google_contact=False cannot silently unguard the OTP reader.
    # Exits 2 when any gate blocks. Deliberately in build_driver,
    # not main(): tests inject a fake driver_factory into main(),
    # and that test-only path must not trip the guard.
    from guard_gates import enforce_gates
    enforce_gates()
    if args.chrome_bin:
        os.environ["GMAIL_FARM_CHROME_BIN"] = args.chrome_bin
    browser = _browser_module()
    try:
        return browser.create_driver(profile_dir=args.profile_dir,
                                     headless=not args.headed)
    except Exception as exc:  # noqa: BLE001 - mapped to exit 3 below
        text = str(exc)
        if "already in use" in text or "user data directory" in text:
            raise ReaderError(
                f"profile-locked: Chrome already holds "
                f"{args.profile_dir}")
        raise ReaderError(f"driver-start: {text[:80]}".replace("\n", " "))


def _run_bounded(fn, timeout):
    """Run fn in a daemon thread, wait at most timeout seconds.
    Returns (finished, exc): finished False means the thread is still
    running (abandoned -- daemon, so it cannot block process exit);
    exc is any exception fn raised, else None."""
    state = {"exc": None}
    done = threading.Event()

    def _run():
        try:
            fn()
        except Exception as exc:  # noqa: BLE001 - shutdown is best-effort
            state["exc"] = exc
        finally:
            done.set()

    threading.Thread(target=_run, daemon=True).start()
    return done.wait(timeout), state["exc"]


def shutdown_driver(driver):
    """Best-effort driver shutdown, bounded per step (run-174
    finding 4): close_driver is tried first; driver.quit() is the
    fallback when it hangs or raises. Neither step may block past
    SHUTDOWN_SECONDS, so the reader still exits before the consumer's
    timeout+60 wall even if the driver hangs."""
    if driver is None:
        return
    finished, exc = _run_bounded(
        lambda: _browser_module().close_driver(driver), SHUTDOWN_SECONDS)
    if not finished or exc is not None:
        _run_bounded(driver.quit, SHUTDOWN_SECONDS)


def load_url(driver, url):
    return _browser_module()._load_page(driver, url, tries=3)


def probe_signed_in(driver):
    """(signed_in, detail) via browser._verify_signed_in (:3419)."""
    return _browser_module()._verify_signed_in(driver)


def attempt_sign_in(driver, email, password):
    """(verdict, detail) via browser._sign_in_as_anchor (:3319)."""
    return _browser_module()._sign_in_as_anchor(driver, email, password,
                                                 timeout=180.0)


# ---------------------------------------------------------------------------
# Handoff credentials (run 172 amendment A)
# ---------------------------------------------------------------------------
def load_handoff_credentials(path):
    """Read email/password from a handoff JSON. Returns (email,
    password) or (None, None). Never logs values."""
    if not path:
        return None, None
    try:
        with open(path, "r", encoding="utf-8") as fh:
            data = json.load(fh)
    except (OSError, ValueError):
        return None, None
    email = data.get("email") or None
    password = data.get("password") or None
    return email, password


# ---------------------------------------------------------------------------
# Page checks (duplicated small checks -- see INBOX_MARKER_PAIRS /
# CHALLENGE_MARKERS notes above for why they are not imported)
# ---------------------------------------------------------------------------
def inbox_markers_present(body_text):
    low = (body_text or "").lower()
    return any(a in low and b in low for a, b in INBOX_MARKER_PAIRS)


def looks_like_challenge(body_text):
    low = (body_text or "").lower()
    return any(m in low for m in CHALLENGE_MARKERS)


def body_text_of(driver):
    try:
        from selenium.webdriver.common.by import By
        return driver.find_element(By.TAG_NAME, "body").text or ""
    except Exception:  # noqa: BLE001 - body text is best-effort
        return ""


def save_stage_artifact(driver, out_dir, prefix):
    """Screenshot + page source for first-contact diagnosis
    (cf. _save_created_artifact, browser.py:3713). Best-effort."""
    try:
        os.makedirs(out_dir, exist_ok=True)
        ts = time.strftime("%Y%m%d-%H%M%S")
        png = os.path.join(out_dir, f"{prefix}-{ts}.png")
        html_path = os.path.join(out_dir, f"{prefix}-{ts}.html")
        try:
            driver.save_screenshot(png)
        except Exception:  # noqa: BLE001 - artifact is best-effort
            png = None
        try:
            with open(html_path, "w", encoding="utf-8") as fh:
                fh.write(driver.page_source or "")
        except Exception:  # noqa: BLE001 - artifact is best-effort
            html_path = None
        return png, html_path
    except Exception:  # noqa: BLE001 - artifact is best-effort
        return None, None


# ---------------------------------------------------------------------------
# Thread list parsing -- CANDIDATE selectors (run-171 §2.4), UNCONFIRMED
# against a live Gmail inbox. The --probe dump is what confirms or
# rejects them; do not treat a match here as ground truth. The parser
# tries the candidate chain in order and records which one matched so
# the probe log shows it:
#   1. tr.zA rows inside the main table (classic Gmail row class;
#      zE added when unread). Sender span.yW / span.zF; subject
#      span.zT / span.bqe.
#   2. [data-legacy-thread-id] -- the stable thread key, if present.
#   3. a[href*="#inbox/"] -- thread links; navigating to the href
#      opens the message without a click.
# Date is NOT keyed on a class (none is known): a span whose text
# matches a Gmail date shape ("10:15 AM", "Dec 7") is taken as the
# row date. If no candidate matches, the list is empty -- the caller
# falls back to whole-body extraction only under the poll-0 guard.
# ---------------------------------------------------------------------------
_DATE_RE = re.compile(
    r"^(?:(?:1[0-2]|0?[1-9]):[0-5][0-9]\s?(?:AM|PM)|"
    r"(?:Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)\s+\d{1,2}"
    r"(?:\s+\d{4})?)$", re.I)

_MONTHS = {m: i + 1 for i, m in enumerate(
    ["Jan", "Feb", "Mar", "Apr", "May", "Jun",
     "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"])}


class Thread:
    """One inbox row as parsed (candidate selectors -- see above)."""

    def __init__(self, key, sender="", subject="", snippet="",
                 date_str="", href=None, matched_via=""):
        self.key = key
        self.sender = sender
        self.subject = subject
        self.snippet = snippet
        self.date_str = date_str
        self.href = href
        self.matched_via = matched_via

    def is_google(self):
        sender = (self.sender or "").lower()
        subject = (self.subject or "").lower()
        return (any(h in sender for h in GOOGLE_SENDER_HINTS)
                or any(h in subject for h in GOOGLE_SUBJECT_HINTS))

    def __repr__(self):
        return (f"Thread(key={self.key!r} sender={self.sender!r} "
                f"subject={self.subject!r} date={self.date_str!r})")


class _RowParser(HTMLParser):
    """Parse candidate Gmail rows out of an inbox page source.

    Only the candidate classes from run-171 §2.4 are used; everything
    else is text-pattern matching. Unknown markup yields no rows --
    never a fabricated row."""

    # HTML void elements (H1 fix, run 523): they have no end tag, so
    # counting them in _row_depth left the row unterminated and the
    # row was silently dropped at EOF -- parse_thread_list returned
    # [] on every poll. Void elements are depth-neutral.
    _VOID_ELEMENTS = frozenset({
        "area", "base", "br", "col", "embed", "hr", "img", "input",
        "link", "meta", "param", "source", "track", "wbr",
    })

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.threads = []
        self._row = None          # current row dict or None
        self._row_depth = 0
        self._field = None        # "sender" | "subject" | "other"
        self._field_depth = 0
        self._buf = []

    def _start_row(self, attrs):
        d = dict(attrs)
        self._row = {"sender": "", "subject": "", "snippet": "",
                     "date_str": "", "href": None,
                     "id": d.get("data-legacy-thread-id") or "",
                     "matched_via": "tr.zA"}
        self._row_depth = 1

    def handle_starttag(self, tag, attrs):
        d = dict(attrs)
        classes = d.get("class", "").split()
        if self._row is None:
            if tag == "tr" and "zA" in classes:
                self._start_row(attrs)
                return
            if d.get("data-legacy-thread-id"):
                self._start_row(attrs)
                if tag != "tr":
                    self._row["matched_via"] = "data-legacy-thread-id"
                return
            return
        if tag in self._VOID_ELEMENTS:
            return  # void element: no end tag, depth-neutral (H1)
        self._row_depth += 1
        if tag == "a":
            href = d.get("href", "")
            if "#inbox/" in href and not self._row["href"]:
                self._row["href"] = href
                if not self._row["id"]:
                    m = re.search(r"#inbox/([0-9a-fA-F]+)", href)
                    if m:
                        self._row["id"] = m.group(1)
        if tag == "span" and self._field is None:
            if "yW" in classes or "zF" in classes:
                self._field, self._field_depth, self._buf = (
                    "sender", self._row_depth, [])
            elif "zT" in classes or "bqe" in classes:
                self._field, self._field_depth, self._buf = (
                    "subject", self._row_depth, [])
            else:
                self._field, self._field_depth, self._buf = (
                    "other", self._row_depth, [])

    def handle_startendtag(self, tag, attrs):
        # Self-closing tag (<br/>, <input/>): the default
        # implementation calls handle_starttag + handle_endtag, which
        # would corrupt _row_depth for a void element. Depth-neutral
        # (H1); a non-void self-closed tag nets zero either way.
        return

    def handle_endtag(self, tag):
        if self._row is None:
            return
        if tag in self._VOID_ELEMENTS:
            return  # stray </input> etc.: no matching increment (H1)
        if self._field is not None and self._row_depth <= self._field_depth:
            text = " ".join("".join(self._buf).split())
            if text:
                if self._field == "sender" and not self._row["sender"]:
                    self._row["sender"] = text
                elif self._field == "subject" and not self._row["subject"]:
                    self._row["subject"] = text
                elif self._field == "other":
                    if _DATE_RE.match(text) and not self._row["date_str"]:
                        self._row["date_str"] = text
                    elif not self._row["snippet"]:
                        self._row["snippet"] = text
            self._field = None
            self._buf = []
        self._row_depth -= 1
        if self._row_depth <= 0:
            row = self._row
            self._row = None
            key = row["id"] or (row["sender"], row["subject"],
                                row["snippet"])
            self.threads.append(Thread(
                key=key, sender=row["sender"], subject=row["subject"],
                snippet=row["snippet"], date_str=row["date_str"],
                href=row["href"], matched_via=row["matched_via"]))

    def handle_data(self, data):
        if self._field is not None:
            self._buf.append(data)


def parse_thread_list(page_source):
    """Return [Thread, ...] newest-first as rendered, or [] when no
    candidate row structure matches. Never fabricates rows."""
    if not page_source:
        return []
    parser = _RowParser()
    try:
        parser.feed(page_source)
        parser.close()
    except Exception:  # noqa: BLE001 - unparseable markup -> no rows
        return []
    return parser.threads


def parse_gmail_date(date_str, now=None):
    """Best-effort Gmail list-date -> epoch. Handles "Dec 7" (this
    year, midnight). Time-only dates ("10:15 AM") return None on
    purpose (M2): Gmail renders list times in the account/profile
    timezone while the VM is UTC, so a VM-local parse can compute
    hours early and wrongly skip a fresh thread as stale in
    thread_date_eligible. Failing open is safe: the caller only
    calls thread_date_eligible for threads that passed the poll-0
    snapshot guard. Returns None when the string cannot be parsed."""
    if not date_str:
        return None
    now = now if now is not None else time.time()
    lt = time.localtime(now)
    text = date_str.strip()
    m = re.match(r"^(\d{1,2}):(\d{2})\s?(AM|PM)$", text, re.I)
    if m:
        # Time-only: no date, timezone unknown -- fail open (M2).
        return None
    m = re.match(r"^([A-Za-z]{3})\s+(\d{1,2})(?:\s+(\d{4}))?$", text)
    if m:
        month = _MONTHS.get(m.group(1).title())
        if not month:
            return None
        year = int(m.group(3)) if m.group(3) else lt.tm_year
        try:
            return time.mktime((year, month, int(m.group(2)), 0, 0, 0,
                                0, 0, -1))
        except (ValueError, OverflowError):
            return None
    return None


# ---------------------------------------------------------------------------
# Message opening + extraction
# ---------------------------------------------------------------------------
def open_thread_body(driver, thread):
    """Return the visible body text of one thread.

    Opens via the thread's navigable ``#inbox/<id>`` href (candidate
    selector path). Body text is read through the generic ``body``
    tag -- no Gmail-specific pane selector is guessed. Raises
    SelectorsNotPinnedError when the thread has no href: there is no
    verified way to open it until the --probe dump pins the selectors.
    """
    if not thread.href:
        raise SelectorsNotPinnedError(
            "thread has no #inbox href; row selectors unpinned -- "
            "run --probe first")
    url = thread.href
    if url.startswith("#"):
        url = "https://mail.google.com/mail/u/0/" + url
    elif url.startswith("/"):
        url = "https://mail.google.com" + url
    load_url(driver, url)
    # M1: poll the body until it carries message content (or ~10 s).
    # A fixed 2 s sleep reads empty/stale on a slow message pane,
    # and the thread is already in `seen`, so a false "no code in
    # thread" was permanent for that thread.
    deadline = time.time() + 10.0
    body = ""
    while True:
        body = body_text_of(driver)
        if body.strip():
            return body
        if time.time() >= deadline:
            return body
        time.sleep(0.5)


def thread_date_eligible(thread, since, now=None):
    """Layer 2 of the stale-code guard: a candidate's date must be
    >= since - 120s when parseable. Unparseable -> fail open (the
    caller only calls this for threads that passed layer 1)."""
    epoch = parse_gmail_date(thread.date_str, now=now)
    if epoch is None:
        return True
    return epoch >= since - SINCE_GRACE_SECONDS


# ---------------------------------------------------------------------------
# Logging: stderr only (stdout is reserved for the bare code).
# ---------------------------------------------------------------------------
class _Logger:
    """Diagnostics channels.

    stdout is reserved for the bare code, so ALL diagnostics leave
    through here -- but with a split the consumer contract forces
    (run-171 §0.1 item 3): farm22 surfaces the reader's FIRST stderr
    line, so per-poll progress must NEVER reach stderr, or it would
    displace the failure diagnosis. Hence:
      * log(msg)  -- log file ONLY (per-poll progress, verdicts).
      * dump(msg) -- stderr + log file (probe-mode diagnostics only;
        probe is standalone, farm22 never parses its stderr).
      * first_line(msg) -- stderr + log file, exactly once per
        failure path, as the first stderr output of that path.
    """

    def __init__(self, out_dir=None):
        self._fh = None
        self.path = None
        if out_dir:
            try:
                os.makedirs(out_dir, exist_ok=True)
                self.path = os.path.join(
                    out_dir,
                    "otp-reader-%s.log" % time.strftime("%Y%m%d-%H%M%S"))
                self._fh = open(self.path, "a", encoding="utf-8")
            except OSError:
                self._fh = None

    def _write_file(self, line):
        if self._fh:
            try:
                self._fh.write(line + "\n")
                self._fh.flush()
            except OSError:
                pass

    def log(self, msg):
        line = msg if len(msg) <= 200 else msg[:197] + "..."
        self._write_file(line)

    def dump(self, msg):
        line = msg if len(msg) <= 200 else msg[:197] + "..."
        print(line, file=sys.stderr, flush=True)
        self._write_file(line)

    def first_line(self, msg):
        """The line farm22 surfaces (first stderr line, <=120 chars).
        Printed exactly once per failure path, as the FIRST stderr
        output of that path."""
        print(msg[:120], file=sys.stderr, flush=True)
        self._write_file(msg[:120])

    def close(self):
        if self._fh:
            try:
                self._fh.close()
            except OSError:
                pass


# ---------------------------------------------------------------------------
# Stages
# ---------------------------------------------------------------------------
def ensure_signed_in(driver, args, log):
    """Stage 3 (run-171 §2.2): myaccount probe, then the sign-in
    fallback when --handoff credentials exist. Returns an exit code
    (None = signed in, proceed) or raises ReaderError."""
    signed_in, detail = probe_signed_in(driver)
    log.log(f"signed-in probe: {signed_in} ({detail})")
    if signed_in:
        return None
    email, password = load_handoff_credentials(args.handoff)
    if not email or not password:
        save_stage_artifact(driver, args.out_dir, "otp-reader-challenge")
        return EXIT_CHALLENGE, (
            "challenge: session dead, no credentials to re-sign-in")
    verdict, vdetail = attempt_sign_in(driver, email, password)
    log.log(f"sign-in fallback verdict: {verdict} ({vdetail})")
    if verdict == "signed_in":
        return None
    save_stage_artifact(driver, args.out_dir, "otp-reader-challenge")
    if verdict == "challenge":
        return EXIT_CHALLENGE, (
            f"challenge: Google sign-in challenge for {email}")
    if verdict == "not_found":
        raise ReaderError("signin-not-found: account not found "
                          "(propagation?)")
    if verdict == "wrong_password":
        raise ReaderError("signin-wrong-password: handoff password "
                          "mismatch")
    return EXIT_CHALLENGE, f"challenge: sign-in {verdict} for {email}"


def load_inbox(driver, args, log):
    """Stage 4 (run-171 §2.2): GET mail.google.com, host gate +
    inbox markers. Returns an exit code or None (loaded)."""
    if not load_url(driver, INBOX_URL):
        return EXIT_UNAVAILABLE, (
            f"gmail-unavailable: {INBOX_URL} did not load")
    url = driver.current_url or ""
    host = urlparse(url).netloc.lower()
    body = body_text_of(driver)
    if host != "mail.google.com":
        return EXIT_UNAVAILABLE, (
            f"gmail-unavailable: landed on {host or url[:60]}")
    if not inbox_markers_present(body):
        if looks_like_challenge(body):
            return EXIT_CHALLENGE, (
                "challenge: Gmail shows a verification interstitial")
        return EXIT_UNAVAILABLE, (
            f"gmail-unavailable: inbox markers absent at {url[:60]}")
    save_stage_artifact(driver, args.out_dir, "otp-reader-inbox")
    return None


def run_probe(driver, args, log):
    """--probe mode (run-171 §2.3): dump the inbox structure without
    extracting a code. Exits 1 on a readable inbox (no code was sent,
    none is expected) -- that IS the passing probe outcome."""
    result = ensure_signed_in(driver, args, log)
    if result is not None:
        return result
    result = load_inbox(driver, args, log)
    if result is not None:
        return result
    threads = parse_thread_list(driver.page_source or "")
    log.dump(f"probe: inbox list parsed, {len(threads)} threads "
             f"(matched via: "
             f"{threads[0].matched_via if threads else 'none'})")
    for i, t in enumerate(threads[:MAX_THREADS_DUMPED]):
        sender = (t.sender or "?")[:40]
        subject = (t.subject or "?")[:60]
        snippet = (t.snippet or "")[:60]
        log.dump(f"probe thread {i}: {sender} | {subject} | "
                 f"{t.date_str} | {snippet}")
    body = body_text_of(driver)
    if body and _extract_code(body) is not None:
        log.dump("probe note: a 6-digit code is visible in inbox body "
                 "text (probe does not extract or return it)")
    return EXIT_TIMEOUT, "probe: inbox readable, no code requested"


def run_poll(driver, args, log, timeout=None):
    """Stage 5 (run-171 §2.2): poll until deadline-10s for a new,
    non-Google thread yielding a 6-digit code. Returns
    (exit_code, code_or_None, first_stderr_line_or_None)."""
    if timeout is None:
        timeout = args.timeout
    deadline = time.time() + timeout
    poll_until = deadline - SHUTDOWN_RESERVE_SECONDS
    snapshot = None          # poll-0 thread keys (ineligible forever)
    seen = set()             # thread keys already checked
    newest = ("?", "?")
    poll_n = 0
    selectors_warned = False
    while True:
        poll_n += 1
        load_url(driver, INBOX_URL)
        source = driver.page_source or ""
        threads = parse_thread_list(source)
        opened_any = False  # H2: fallback also runs when no thread
        # body was ever successfully opened (selectors unpinned).
        if snapshot is None:
            snapshot = {t.key for t in threads}
            body0 = body_text_of(driver)
            # L2: labelled-only extraction for the snapshot check.
            # _extract_code's bare-6-digit fallback means any 6-digit
            # number in the poll-0 list body would disable the
            # whole-body fallback for the entire run.
            snapshot_has_code = _extract_fallback_code(body0) is not None
            log.log(f"poll 0: {len(threads)} pre-existing threads "
                    f"(snapshot, ineligible); body has code: "
                    f"{snapshot_has_code}")
        if threads:
            newest = (threads[0].sender or "?",
                      (threads[0].subject or "?")[:40])
        log.log(f"poll {poll_n}: {len(threads)} threads visible, "
                f"newest: {newest[0]} | {newest[1]}")
        # Newest-first over threads NOT in the poll-0 snapshot.
        for thread in threads:
            if thread.key in snapshot or thread.key in seen:
                continue
            seen.add(thread.key)
            if thread.is_google():
                log.log(f"skip google thread: {thread.sender} | "
                        f"{thread.subject[:40]}")
                continue
            if not thread_date_eligible(thread, args.since):
                log.log(f"skip stale thread: {thread.sender} | "
                        f"{thread.subject[:40]} "
                        f"(date {thread.date_str})")
                continue
            try:
                body = open_thread_body(driver, thread)
            except SelectorsNotPinnedError as exc:
                if not selectors_warned:
                    log.log(f"selectors-unpinned: {exc}")
                    selectors_warned = True
                continue
            opened_any = True
            code = _extract_code(body)
            if code:
                return EXIT_CODE, code, None
            log.log(f"no code in thread: {thread.sender} | "
                    f"{thread.subject[:40]}")
        # Fallback (run-171 §2.4): no row structure at all -- whole
        # body text, ONLY when the poll-0 snapshot held no code mail.
        # H2: also when rows parsed but no thread body ever opened
        # (selectors unpinned) -- otherwise the poll burns the full
        # timeout even with the code visible in the inbox body.
        # Labelled-match only (run-174 finding 2): a bare 6-digit
        # number here could be a Google G-123456 verify code.
        if (not threads or not opened_any) and not snapshot_has_code:
            code = _extract_fallback_code(body_text_of(driver))
            if code:
                return EXIT_CODE, code, None
        now = time.time()
        if now >= poll_until:
            break
        time.sleep(min(POLL_SECONDS, max(0.0, poll_until - now)))
    return EXIT_TIMEOUT, None, (
        f"timeout: no Muse mail after {int(timeout)}s "
        f"(last inbox: {len(threads)} threads, newest: "
        f"{newest[0]} | {newest[1]})")


def _driver_cookie_header(driver):
    """Cookie header from the live driver's session, or None.

    Same signed-in session as the DOM poll -- no new login, no
    password, no second profile. If the driver is dead or yields no
    cookies, the HTTP fallback cannot run (returns None; caller
    treats that as fallback-unavailable, not as a code miss).
    """
    try:
        cookies = driver.get_cookies()
    except Exception:
        return None
    parts = []
    for c in cookies or []:
        name = c.get("name") or ""
        value = c.get("value") or ""
        if name:
            parts.append(f"{name}={value}")
    return "; ".join(parts) if parts else None


def _http_get(url, cookie_header, timeout=25):
    """Plain-HTTPS GET with the session cookies. stdlib only (no new
    dependency -- the reader must stay selenium + stdlib). Raises on
    any transport/HTTP error; the caller logs and retries till its
    deadline. No Google sign-in/login endpoint is ever touched --
    only mail.google.com pages the session is already signed in to.
    """
    req = urllib.request.Request(
        url, headers={
            "Cookie": cookie_header,
            "User-Agent": "Mozilla/5.0 (X11; Linux x86_64) "
                          "AppleWebKit/537.36 (KHTML, like Gecko) "
                          "Chrome/120.0 Safari/537.36",
            "Accept": "text/html,application/xhtml+xml",
        })
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return resp.read().decode("utf-8", errors="replace")


def parse_basic_html_threads(html):
    """Thread ids from a Gmail basic-HTML list page, newest first.

    The h/ view renders one link per thread, `?v=c&th=<hex>` (or
    `&th=` in other orders). Order is inbox order (newest first).
    Deduplicated, order preserved. No date is parsed here: the
    inbox is a brand-new Gmail, so the only labelled
    'Confirmation code' mail in it is the Muse one -- Google's own
    verify mails use the G-###### form, which _extract_fallback_code
    strips before matching (run-174 finding 2).
    """
    seen = set()
    out = []
    for tid in re.findall(r"[?&]th=([0-9a-f]+)", html or ""):
        if tid not in seen:
            seen.add(tid)
            out.append(tid)
    return out


def run_poll_http(driver, args, log, timeout, fetch=None):
    """HTTP fallback poll (run 295): basic-HTML view over plain HTTPS
    with the driver's session cookies. Returns the run_poll triple.
    `fetch(url, cookie_header)` is injected by tests; default is
    _http_get. Never raises for transport blips -- logs and retries
    until its deadline. Only labelled 'Confirmation code' matches
    count (same guard as the DOM whole-body fallback).
    """
    if fetch is None:
        fetch = _http_get
    cookie_header = _driver_cookie_header(driver)
    if not cookie_header:
        return EXIT_TIMEOUT, None, (
            "http-fallback: no session cookies from driver")
    deadline = time.time() + timeout
    poll_until = deadline - SHUTDOWN_RESERVE_SECONDS
    seen = set()
    poll_n = 0
    while True:
        poll_n += 1
        try:
            listing = fetch(BASIC_HTML_URL, cookie_header)
        except Exception as exc:  # noqa: BLE001 - retry till deadline
            log.log(f"http poll {poll_n}: fetch error: {str(exc)[:100]}")
            listing = ""
        threads = parse_basic_html_threads(listing)
        log.log(f"http poll {poll_n}: {len(threads)} threads listed")
        for tid in threads[:HTTP_FALLBACK_MAX_THREADS]:
            if tid in seen:
                continue
            seen.add(tid)
            try:
                page = fetch(f"{BASIC_HTML_URL}?v=c&th={tid}",
                             cookie_header)
            except Exception as exc:  # noqa: BLE001 - next thread
                log.log(f"http poll {poll_n}: thread {tid} fetch error: "
                        f"{str(exc)[:80]}")
                continue
            text = re.sub(r"<[^>]+>", " ", page or "")
            code = _extract_fallback_code(text)
            if code:
                return EXIT_CODE, code, None
            log.log(f"http poll {poll_n}: no labelled code in {tid}")
        now = time.time()
        if now >= poll_until:
            break
        time.sleep(min(POLL_SECONDS, max(0.0, poll_until - now)))
    return EXIT_TIMEOUT, None, (
        f"http-fallback timeout: no Muse mail after {int(timeout)}s")


# ---------------------------------------------------------------------------
# main
# ---------------------------------------------------------------------------
def main(argv=None, driver_factory=None):
    """Returns the process exit code. driver_factory(args) -> driver is
    injected by tests; default builds a real Chrome driver."""
    args = parse_args(argv)
    log = _Logger(args.out_dir)
    try:
        # Validate before starting Chrome (run-171 §2.2 step 1).
        if not os.path.isdir(args.profile_dir):
            log.first_line(f"usage: --profile-dir not a directory: "
                           f"{args.profile_dir}")
            return EXIT_LOCAL
        if args.timeout <= 0:
            log.first_line("usage: --timeout must be > 0")
            return EXIT_LOCAL
        if args.since < 0:
            log.first_line("usage: --since must be an epoch >= 0")
            return EXIT_LOCAL

        try:
            if driver_factory is not None:
                driver = driver_factory(args)
            else:
                driver = build_driver(args)
        except ReaderError as exc:
            log.first_line(exc.first_line)
            return EXIT_LOCAL

        try:
            if args.probe:
                result = run_probe(driver, args, log)
            else:
                result = ensure_signed_in(driver, args, log)
                if result is None:
                    result = load_inbox(driver, args, log)
                if result is None:
                    code, first = None, None
                    # DOM poll first, HTTP basic-HTML fallback on the
                    # tail of the budget (run 295). The fallback
                    # shares the session, so it only covers DOM /
                    # selector / render failures -- a dead session or
                    # challenge stays terminal (exit 2, above).
                    dom_timeout = args.timeout
                    http_timeout = 0
                    if not args.no_http_fallback and (
                            args.timeout >= HTTP_FALLBACK_RESERVE_SECONDS
                            + HTTP_FALLBACK_MIN_SECONDS):
                        http_timeout = HTTP_FALLBACK_RESERVE_SECONDS
                        dom_timeout = args.timeout - http_timeout
                    exit_code, code, first = run_poll(
                        driver, args, log, timeout=dom_timeout)
                    if exit_code == EXIT_CODE:
                        # stdout: ONLY the bare code (consumer
                        # fullmatches ^\d{6}$).
                        print(code, flush=True)
                        return EXIT_CODE
                    if http_timeout:
                        log.log("DOM poll timed out -- trying HTTP "
                                "basic-HTML fallback "
                                f"({int(http_timeout)}s)")
                        dom_first = first
                        exit_code, code, first = run_poll_http(
                            driver, args, log, http_timeout)
                        if exit_code == EXIT_CODE:
                            print(code, flush=True)
                            return EXIT_CODE
                        # Keep the DOM timeout as the reported
                        # reason; the HTTP miss is in the log.
                        result = (EXIT_TIMEOUT, dom_first)
                    else:
                        result = (exit_code, first)
            exit_code, first = result
            if first:
                log.first_line(first)
            return exit_code
        finally:
            shutdown_driver(driver)
    except ReaderError as exc:
        log.first_line(exc.first_line)
        return EXIT_LOCAL
    except KeyboardInterrupt:
        log.first_line("reader-error: interrupted")
        return EXIT_LOCAL
    except Exception as exc:  # noqa: BLE001 - every path must exit
        log.first_line(f"reader-error: {str(exc)[:80]}".replace("\n", " "))
        return EXIT_LOCAL
    finally:
        log.close()


if __name__ == "__main__":
    sys.exit(main())
