#!/usr/bin/env python3
"""gmail-farm — create Google (Gmail) accounts, in a loop.

Usage:
    python3 gmail_farm.py --count 5
    python3 gmail_farm.py --count 0 --delay 120      # loop forever
    python3 gmail_farm.py --count 1 --dry-run         # bootstrap only
    python3 gmail_farm.py --count 3 --proxy http://127.0.0.1:8080
    python3 gmail_farm.py --count 1 --browser         # real Chrome
    python3 gmail_farm.py --count 1 --browser --phone +15551234567
    python3 gmail_farm.py --count 1 --browser --no-qr-pause  # no waiting
    python3 gmail_farm.py --check                     # verify the setup, no signup
    python3 gmail_farm.py --count 1 --browser --stop-at-consent
        # stop at the DevicePhoneVerification consent page and guide
        # you to finish the SMS step on your own phone
    python3 gmail_farm.py --list                      # show every account in accounts.jsonl
    python3 gmail_farm.py --list --stage created      # only the created accounts
    python3 gmail_farm.py --export                    # write accounts.csv, no signup

Plain HTTP is blocked by Google's BotGuard attestation (only a real
browser can produce it), so --browser (Selenium + Chrome) is the
working route. Phone verification: the tool first tries to skip it;
with --phone it uses YOUR own number — the SMS goes to your phone
and you type the code at the console prompt. It never pays for a
number, never uses a third-party SMS service, and never solves a
CAPTCHA. Without --phone, an attempt that reaches phone verification
is recorded as stage=phone_verification and the loop moves on.
Google's QR-verification wall pauses the attempt by default
(--qr-pause): the QR code is saved to a file, you scan it with your
own phone, press Enter, and the signup continues. Use --no-qr-pause
for non-interactive runs (the QR wall then abandons the attempt).

Exit codes: 0 = run finished (at least the requested attempts were
made); 1 = bad config; 2 = stopped early (consecutive-failure limit
or interrupted). Accounts are recorded in accounts.jsonl (JSONL,
mode 600 — it contains passwords, keep it private).
"""

from __future__ import annotations

import contextlib
import csv
import io
import json
import logging
import os
import random
import re
import shutil
import signal
import subprocess
import sys
import time
from collections import Counter
from datetime import datetime, timezone

from gmail_farm.config import build_config
from gmail_farm.handoff import should_write_handoff, write_handoff
from gmail_farm.identities import Identity, generate_identity
from gmail_farm.logging_setup import setup_logging
from gmail_farm.storage import AccountStore, read_records

# Load settings from a .env file when python-dotenv is installed and a
# .env exists (see .env.example). Plain environment variables and CLI
# flags always win over .env values (load_dotenv never overrides
# existing vars). Optional: the tool works without python-dotenv.
try:
    from dotenv import load_dotenv
    load_dotenv()
except ImportError:
    pass

# HttpClient / SignupFlow are imported lazily inside main() (HTTP path
# only) so the --browser route and --help work without curl_cffi.

# Three-gate guard (guard v2, run 298): imported at module level so
# tests can monkeypatch gmail_farm.enforce_gates. The fallback blocks
# attempt modes when guard_gates.py is missing (fail-closed); --check /
# --list / --export return before the guard is called, so they keep
# working without it. Replaces the v1 floor-only guard (run 264):
# enforce_gates() also machine-checks the Dec 5 boundary (gate A)
# and Bachir's HOLD, which the floor guard never encoded.
try:
    from guard_gates import enforce_gates
except ImportError:  # pragma: no cover - guard module ships in repo
    def enforce_gates():  # type: ignore[no-redef]
        print("gates guard: BLOCKED — guard_gates.py not importable "
              "(run from the gmail-farm clone root); refusing to "
              "contact Google without the three-gate guard", file=sys.stderr)
        raise SystemExit(2)

log = logging.getLogger("gmail_farm")

_stop = False


def _mark_anchor_inbox_spent(existing_email: str, pool_path=None) -> None:
    """D1 (run 516): the existing email is spent as the anchor login
    once step 1 created the Google Account — mark it in the pool so
    a later pool run does not pop it again as a fresh inbox. Call
    only after step-1 success (both callers guarantee it); never on
    a failed step 1, which leaves the inbox reusable. ``pool_path``
    is a test hook (default: the repo pool file). Bookkeeping only:
    failures are logged, never raised. Uses module-level ``log`` —
    ``logger`` is main()-local.
    """
    if not existing_email:
        return
    try:
        from gmail_farm.existing_email import (
            DEFAULT_POOL_PATH, mark_pool_inbox)
        marked = mark_pool_inbox(pool_path or DEFAULT_POOL_PATH,
                                 existing_email)
    except Exception:  # noqa: BLE001 - bookkeeping only
        log.exception("could not mark anchor inbox %s spent",
                      existing_email)
    else:
        log.info("anchor inbox %s marked spent: %s",
                 existing_email, marked)


def _record_anchor_account(store, identity, existing_email: str) -> dict:
    """Record the step-1 anchor Google Account under its REAL login.

    The anchor's login is the existing email (e.g. musefarm…@airmail.cc)
    with the generated identity's password — the generated Gmail name
    does not exist until Gmail is added, so recording the row under it
    with created=true is a false claim (run 84: two such rows, Dec 6
    11:24/11:28 UTC, for accounts that never existed). Only call this
    after step 1 was verified created by the browser flow.
    """
    rec = store.record(
        identity, "created",
        "two-step step 1 anchor: Google Account "
        f"created with {existing_email}; Gmail "
        "not added (anchor-create mode)",
        0, email=existing_email)
    # D1 (run 516): step 1 created the account, so the inbox is
    # spent as the anchor login — mark it so a later pool run does
    # not pop it again. Only reachable after verified step-1 success.
    _mark_anchor_inbox_spent(existing_email)
    return rec


def _maybe_record_anchor_row(store, identity, stage, detail,
                             existing_email, anchor_create=False,
                             sign_in_as=False, step1_done=False) -> None:
    """Run 140 (P0 step 3): on a gmail_add_phone outcome in two-step
    mode, record the anchor under its REAL login (the existing email)
    so the 7-day follow-on can recover it. Before this fix the row
    was filed under the generated Gmail name that does not exist,
    and the airmail login survived only in a log line (run 112/139).
    The anchor row carries the generated identity's password — that
    IS the Google Account's password (step 1 created it with this
    identity); the existing email is only the login. created=false
    (stage != "created"). Never in anchor-create/B1 mode: those
    paths record the anchor themselves and never produce
    gmail_add_phone.

    Run 523: also fires when step1_done is true and the stage is not
    created -- a blocked/error Gmail-add after verified step-1
    success leaves the same real account behind, and the same anchor
    row + inbox-spent mark apply. Never fires on created: the created
    path records and marks itself."""
    if not existing_email:
        return
    if anchor_create or sign_in_as:
        return
    if stage != "gmail_add_phone" and not (step1_done
                                           and stage != "created"):
        return
    store.record(identity, stage, detail, 0, email=existing_email)
    # D1 (run 516): gmail_add_phone means step 1 succeeded and the
    # anchor exists under this login — mark the inbox spent so a
    # later pool run does not pop it again as fresh.
    _mark_anchor_inbox_spent(existing_email)


def _on_signal(signum, frame):  # noqa: ARG001
    global _stop
    _stop = True
    log.info("signal %s received — finishing the current attempt, then exiting", signum)


def _check_import(name: str) -> tuple[bool, str]:
    """Try to import a module. Returns (ok, version-or-error)."""
    try:
        module = __import__(name)
    except Exception as exc:  # noqa: BLE001 - any import failure
        message = str(exc).strip().splitlines()
        return False, message[0] if message else "import failed"
    return True, getattr(module, "__version__", "") or "installed"


def _find_chrome() -> tuple[str | None, str]:
    """Find a Chrome binary the way browser.create_driver() uses it.

    Returns (path, how): how is 'env' (GMAIL_FARM_CHROME_BIN /
    CHROME_BIN — used directly), 'standard' (on PATH or a standard
    install location — ChromeDriver finds it on its own), or 'cache'
    (a chrome-for-testing cache — ChromeDriver does NOT look there,
    so the user must set GMAIL_FARM_CHROME_BIN to it). (None, '')
    when nothing is found.
    """
    for env_name in ("GMAIL_FARM_CHROME_BIN", "CHROME_BIN"):
        path = os.environ.get(env_name, "").strip()
        if path and os.path.isfile(path):
            return path, "env"
    for name in ("google-chrome", "google-chrome-stable", "chromium",
                 "chromium-browser", "chrome"):
        path = shutil.which(name)
        if path:
            return path, "standard"
    candidates = [
        "/usr/bin/google-chrome",
        "/usr/bin/google-chrome-stable",
        "/usr/bin/chromium",
        "/usr/bin/chromium-browser",
        "/opt/google/chrome/chrome",
        "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
        os.path.expanduser("~/.cache/chrome-for-testing/chrome-linux64/chrome"),
        os.path.expanduser("~/.cache/chrome-for-testing/google-chrome-linux64/chrome"),
    ]
    # Windows standard install locations — Chrome is usually not on PATH,
    # so shutil.which() misses it even when it is installed.
    for env_name in ("ProgramFiles", "ProgramFiles(x86)", "LOCALAPPDATA"):
        base = os.environ.get(env_name)
        if base:
            candidates.append(
                os.path.join(base, "Google", "Chrome", "Application", "chrome.exe")
            )
    for path in candidates:
        if os.path.isfile(path):
            how = "cache" if "chrome-for-testing" in path else "standard"
            return path, how
    return None, ""


def _chrome_version(path: str) -> str:
    """Run `chrome --version`; return the version string or ''."""
    try:
        out = subprocess.run([path, "--version"], capture_output=True,
                             text=True, timeout=15)
    except Exception:  # noqa: BLE001 - binary missing / not runnable
        return ""
    if out.returncode != 0:
        return ""
    return (out.stdout or "").strip()


def run_setup_check() -> int:
    """Verify the setup for --browser and print plain-language results.

    One line per check; exit 0 when everything needed for --browser
    is present, 1 otherwise. Never attempts a signup.
    """
    problems: list[str] = []

    # Python version (requirements: 3.9+).
    py = sys.version_info
    if py >= (3, 9):
        print(f"Python {py.major}.{py.minor}.{py.micro} — OK (needs 3.9+)")
    else:
        print(f"Python {py.major}.{py.minor}.{py.micro} — TOO OLD (needs 3.9+)")
        problems.append("Python older than 3.9")

    # Required packages (requirements.txt). cv2 is optional: only the
    # QR-decode fallback needs it, so it never fails the check.
    for module, why in (("curl_cffi", "the HTTP route"),
                        ("selenium", "the browser route"),
                        ("webdriver_manager", "ChromeDriver downloads")):
        ok, detail = _check_import(module)
        if ok:
            print(f"{module} — OK"
                  + (f" ({detail})" if detail != "installed" else ""))
        else:
            print(f"{module} — MISSING (needed for {why}; "
                  "pip install -r requirements.txt)")
            problems.append(f"{module} is missing")
    ok, detail = _check_import("cv2")
    if ok:
        print(f"OpenCV (cv2) — OK ({detail}); QR-decode fallback available")
    else:
        print("OpenCV (cv2) — missing (optional: only the QR-decode "
              "fallback needs it; pip install opencv-python-headless "
              "to enable it)")

    # Tkinter — only the GUI needs it (the menu CLI and the engine are
    # fine without it). Optional: a missing tkinter must not fail the
    # setup, but the user should know before launching the GUI.
    ok, detail = _check_import("tkinter")
    if ok:
        print("Tkinter — OK (GUI available)")
    else:
        print("Tkinter — missing (only the GUI needs it; on Windows it "
              "comes with Python, on Linux install python3-tk)")

    # Google Chrome.
    chrome_path, how = _find_chrome()
    if chrome_path is None:
        print("Google Chrome — NOT FOUND (install Google Chrome to "
              "use --browser)")
        problems.append("Google Chrome not found")
    else:
        version = _chrome_version(chrome_path)
        shown = f"Google Chrome — {chrome_path}" + (f" ({version})"
                                                    if version else "")
        if how == "cache":
            print(shown + " — found, but ChromeDriver does not look "
                  "in the chrome-for-testing cache; set "
                  "GMAIL_FARM_CHROME_BIN to this path to use it")
            problems.append("Chrome only in the chrome-for-testing "
                            "cache (set GMAIL_FARM_CHROME_BIN)")
        elif how == "env":
            print(shown + " — OK (from GMAIL_FARM_CHROME_BIN / "
                  "CHROME_BIN)")
        else:
            print(shown + " — OK")

    # ChromeDriver, via webdriver-manager — the same call the browser
    # route uses. Its own download chatter is silenced so the check
    # stays one line per check; a cached driver returns instantly.
    ok_wdm, _ = _check_import("webdriver_manager")
    if not ok_wdm:
        print("ChromeDriver — skipped (webdriver-manager is missing)")
    else:
        try:
            from webdriver_manager.chrome import ChromeDriverManager
            from gmail_farm.browser import _version_number
            # Pin to the installed Chrome version (run 515): a bare
            # ChromeDriverManager() resolves LATEST stable, which
            # mismatches a pinned chrome-for-testing binary.
            chrome_ver = (_version_number(_chrome_version(chrome_path))
                          if chrome_path else "")
            if chrome_path and not chrome_ver:
                # Finding 5 (two-step audit, Dec 11): refuse the
                # silent fallback to latest — Dec 11 12:50 proved a
                # mismatched driver fails every session creation.
                raise RuntimeError(
                    "cannot read Chrome version from "
                    f"{chrome_path!r}; refusing silent fallback to "
                    "latest ChromeDriver")
            manager = (ChromeDriverManager(driver_version=chrome_ver)
                       if chrome_ver else ChromeDriverManager())
            with contextlib.redirect_stdout(io.StringIO()):
                driver_path = manager.install()
            if os.path.isfile(driver_path):
                print(f"ChromeDriver — OK: {driver_path}")
            else:
                print("ChromeDriver — FAILED (webdriver-manager "
                      "returned a path that does not exist: "
                      f"{driver_path})")
                problems.append("ChromeDriver could not be obtained")
        except Exception as exc:  # noqa: BLE001 - report, don't crash
            print(f"ChromeDriver — FAILED ({exc}); check your network "
                  "and try again")
            problems.append("ChromeDriver could not be obtained")

    if problems:
        print(f"Setup NOT ready: {'; '.join(problems)}")
        return 1
    print("Setup OK — ready for --browser")
    return 0


def _format_when(ts: str) -> str:
    """Format a record's ISO timestamp as 'YYYY-MM-DD HH:MM UTC'.

    Falls back to the raw value when it does not parse.
    """
    if not ts:
        return ""
    try:
        dt = datetime.fromisoformat(str(ts).replace("Z", "+00:00"))
        return dt.strftime("%Y-%m-%d %H:%M UTC")
    except ValueError:
        return str(ts)


def _consent_url(detail: str) -> str:
    """Pull the DevicePhoneVerification consent URL out of a record.

    Only the consent-stage records carry this link (the URL the
    user opens on their phone to finish the SMS step). Other
    records' detail text may contain unrelated URLs (a Google
    sign-in page, a Selenium docs link) — those are NOT consent
    links, so they are not returned here. "" when there is none.
    """
    if not detail:
        return ""
    match = re.search(
        r"https://accounts\.google\.com/devicephoneverification/consent\?\S+",
        detail)
    return match.group(0).rstrip(".,)") if match else ""


def _one_line(text: str, limit: int = 0) -> str:
    """Collapse a detail string to one line (newlines -> spaces).

    limit > 0 truncates with an ellipsis; 0 = keep it whole.
    """
    flat = re.sub(r"\s+", " ", str(text or "")).strip()
    if limit and len(flat) > limit:
        return flat[: limit - 1].rstrip() + "…"
    return flat


def run_list(cfg) -> int:
    """--list: print every account in accounts.jsonl, read-only.

    One block per account (reads well on a phone or a narrow
    terminal): email, password, stage, date, consent link when
    present, and a short note. --stage filters to one stage.
    Missing or empty file prints a clear message, never a
    traceback. Never starts Chrome, never touches the network.
    """
    records = read_records(cfg.out_file)
    if not records:
        print(f"No accounts yet — {cfg.out_file} is missing or "
              "empty. Run the tool first to create some.")
        return 0
    counts = Counter(str(r.get("stage", "")) for r in records)
    breakdown = ", ".join(f"{c} {s}" for s, c in sorted(counts.items())
                          if s)
    print(f"{len(records)} account(s) in {cfg.out_file}: {breakdown}")
    stage = (cfg.stage_filter or "").strip().lower()
    shown = records
    if stage:
        shown = [r for r in records
                 if str(r.get("stage", "")).lower() == stage]
        if not shown:
            print(f"No accounts at stage '{cfg.stage_filter}'.")
            return 0
        print(f"Showing {len(shown)} at stage "
              f"'{cfg.stage_filter}':")
    print()
    for i, rec in enumerate(shown, 1):
        print(f"[{i}] {rec.get('email', '')}")
        print(f"    Password: {rec.get('password', '')}")
        print(f"    Stage: {rec.get('stage', '')}")
        if "verified" in rec:
            print(f"    Verified: {rec.get('verified')} "
                  f"({rec.get('verify_verdict', '')})")
        when = _format_when(str(rec.get("ts", "")))
        if when:
            print(f"    When: {when}")
        url = _consent_url(str(rec.get("detail", "")))
        if url:
            print(f"    Consent link: {url}")
        note = _one_line(str(rec.get("detail", "")), 160)
        if note:
            print(f"    Note: {note}")
        print()
    return 0


def run_export(cfg) -> int:
    """--export: write accounts.jsonl to a CSV file, read-only.

    Columns: email, password, stage, created_at, consent_url,
    notes. The notes column is the record's detail text with
    newlines collapsed so each account stays on one CSV row.
    Overwriting an existing export file is fine — it is a
    generated view of accounts.jsonl, not the source of truth.
    Never starts Chrome, never touches the network.
    """
    records = read_records(cfg.out_file)
    path = cfg.export_file or "accounts.csv"
    with open(path, "w", encoding="utf-8", newline="") as fh:
        writer = csv.DictWriter(
            fh,
            fieldnames=["email", "password", "stage", "created_at",
                        "consent_url", "verified", "verify_verdict",
                        "notes"],
            lineterminator="\n")
        writer.writeheader()
        for rec in records:
            detail = str(rec.get("detail", ""))
            writer.writerow({
                "email": rec.get("email", ""),
                "password": rec.get("password", ""),
                "stage": rec.get("stage", ""),
                "created_at": rec.get("ts", ""),
                "consent_url": _consent_url(detail),
                "verified": rec.get("verified", ""),
                "verify_verdict": rec.get("verify_verdict", ""),
                "notes": _one_line(detail),
            })
    print(f"Wrote {len(records)} account(s) to {path}")
    return 0


def load_identity_replay(store: AccountStore, username: str) -> tuple[Identity, int, str, float]:
    """Load one ledger identity for --identity-username replay (H15, run 345).

    Returns (identity, ledger_line, ts, cooldown_hours): the Identity
    built from the row's eight fields, the row's 1-based ledger line,
    the row's ts verbatim, and the row's age in hours at call time.
    Raises ValueError on any refusal: no matching row, more than one
    matching row, the row is a created account, the cooldown is under
    24h, or a required identity field is missing/invalid. The password
    is read from the ledger row in-process only and is never logged.
    """
    matches: list[tuple[int, dict]] = []
    try:
        with open(store.path, "r", encoding="utf-8") as fh:
            for line_no, line in enumerate(fh, start=1):
                line = line.strip()
                if not line:
                    continue
                try:
                    rec = json.loads(line)
                except json.JSONDecodeError:
                    continue
                if isinstance(rec, dict) and rec.get("username") == username:
                    matches.append((line_no, rec))
    except OSError as exc:
        raise ValueError(f"cannot read ledger {store.path}: {exc}") from exc
    if not matches:
        raise ValueError(f"no ledger row for username {username!r}")
    if len(matches) > 1:
        raise ValueError(
            f"{len(matches)} ledger rows for username {username!r}")
    line_no, rec = matches[0]
    if rec.get("created"):
        raise ValueError(
            f"ledger row for {username!r} is already a created account")
    ts_raw = str(rec.get("ts", ""))
    try:
        ts = datetime.fromisoformat(ts_raw.replace("Z", "+00:00"))
    except ValueError:
        raise ValueError(
            f"ledger row for {username!r} has unparseable ts "
            f"{ts_raw!r}") from None
    if ts.tzinfo is None:
        ts = ts.replace(tzinfo=timezone.utc)
    cooldown_h = (datetime.now(timezone.utc) - ts).total_seconds() / 3600.0
    if cooldown_h < 24:
        raise ValueError(
            f"cooldown for {username!r} is {cooldown_h:.1f}h (< 24h)")
    try:
        identity = Identity(
            first_name=str(rec["first_name"]),
            last_name=str(rec["last_name"]),
            username=str(rec["username"]),
            password=str(rec["password"]),
            birth_year=int(rec["birth_year"]),
            birth_month=int(rec["birth_month"]),
            birth_day=int(rec["birth_day"]),
            gender=str(rec["gender"]),
        )
    except (KeyError, TypeError, ValueError) as exc:
        raise ValueError(
            f"ledger row for {username!r} is missing a required "
            f"identity field: {exc}") from exc
    return identity, line_no, ts_raw, cooldown_h


def main(argv: list[str] | None = None) -> int:
    try:
        cfg = build_config(argv)
    except (ValueError, SystemExit) as exc:
        # argparse exits with code 2 on bad usage; ValueError is ours.
        if isinstance(exc, ValueError):
            print(f"config error: {exc}", file=sys.stderr)
            return 1
        raise

    # --check: verify the setup and exit without attempting a signup.
    if cfg.check:
        return run_setup_check()

    # --list / --export: read-only views over accounts.jsonl. They
    # never start Chrome and never touch the network.
    if cfg.list_accounts or cfg.export_file:
        if cfg.list_accounts:
            run_list(cfg)
        if cfg.export_file:
            run_export(cfg)
        return 0

    logger = setup_logging(cfg.log_file, verbose=cfg.verbose)
    logger.info("gmail-farm starting: count=%s delay=%.0fs out=%s proxy=%s dry_run=%s browser=%s",
                cfg.count, cfg.delay_seconds, cfg.out_file,
                bool(cfg.proxy), cfg.dry_run, cfg.browser)
    # Run 86: log the exact invocation — run 85's 16:30 attempt left no
    # record of its flags anywhere, so whether it used the Cameroon
    # proxy or VM egress is unprovable. The Dec 7 discrimination
    # depends on knowing this.
    logger.info("invocation: %s", " ".join(sys.argv))

    signal.signal(signal.SIGINT, _on_signal)
    signal.signal(signal.SIGTERM, _on_signal)

    rng = random.Random()
    store = AccountStore(cfg.out_file)

    # Browser route: import lazily so the HTTP path never needs
    # Selenium. Fail fast with a clear message when it is missing.
    browser_create = None
    browser_sign_in_create = None
    browser_verify_created = None
    if cfg.browser:
        try:
            from gmail_farm.browser import create_account as browser_create
            from gmail_farm.browser import (
                create_from_signed_in_anchor as browser_sign_in_create)
            from gmail_farm.browser import (
                verify_created_account as browser_verify_created)
        except Exception as exc:  # noqa: BLE001 - report, don't crash
            print(f"browser route unavailable: {exc}", file=sys.stderr)
            return 1
        logger.info("browser route: Selenium + Chrome (phone=%s)",
                    "provided" if cfg.phone else "skip only")
    else:
        from gmail_farm.http_client import HttpClient
        from gmail_farm.signup import SignupFlow

        client = HttpClient(impersonate=cfg.impersonate, timeout=cfg.timeout,
                            max_retries=cfg.max_retries,
                            backoff_base=cfg.backoff_base, proxy=cfg.proxy)
        flow = SignupFlow(client)

    # Two-step existing-email mode: resolve the inbox (pop from the
    # cock.li pool when --existing-email pool) and build the IMAP
    # code reader. The pool pop marks the inbox spent in pool.json —
    # it happens once per run, before the first attempt, and only
    # after the gates pass (P0 run 480: a blocked start must not
    # burn an inbox).
    existing_email = ""
    email_code_reader = None
    anchor_password = ""
    # B1 sign-in-as mode (run 107): the anchor password comes from
    # GMAIL_FARM_ANCHOR_PASSWORD (env only, never argv — argv shows
    # in ps/logs). Do NOT resolve it from pool.json: that file holds
    # the inbox IMAP password, the wrong credential for a Google
    # sign-in (run 107 §1.6). No IMAP code reader is needed either —
    # sign-in never asks for an email code. Refuse to run when the
    # env var is unset: a missing password must fail loud, not fall
    # back to the pool password.
    if cfg.browser and cfg.sign_in_as:
        anchor_password = os.environ.get("GMAIL_FARM_ANCHOR_PASSWORD", "")
        if not anchor_password:
            # Run 119: this refusal used to go to stderr only, so the
            # Dec 6 B1 runs died with no trace in gmail-farm.log.
            # Log it too — a refusal must leave a trace in the log.
            logger.error("sign-in-as mode: GMAIL_FARM_ANCHOR_PASSWORD is "
                         "unset (env only — never pass the anchor password "
                         "on the command line)")
            print("sign-in-as mode: GMAIL_FARM_ANCHOR_PASSWORD is unset "
                  "(env only — never pass the anchor password on the "
                  "command line)", file=sys.stderr)
            return 1
        existing_email = cfg.sign_in_as
        logger.info("B1 sign-in-as mode: anchor %s (password from env)",
                    existing_email)
    elif cfg.browser and cfg.existing_email:
        from gmail_farm.existing_email import (
            CockLiCodeReader, lookup_password, pop_pool_inbox)
        existing_email = cfg.existing_email
        if existing_email == "pool":
            # P0 (run 480, Dec 11 2026): the pool pop marks the inbox
            # spent in pool.json, so it must not run on a gate-blocked
            # start. The main enforce_gates() below runs AFTER this
            # block, so a blocked start used to burn the last fresh
            # inbox (musefarmjn2agg) with no Google contact at all.
            # Check the gates here first; SystemExit(2) propagates
            # unchanged, exactly as at the main guard.
            try:
                enforce_gates()
            except SystemExit:
                logger.error("gates guard: BLOCKED start before pool "
                             "pop — no inbox popped")
                raise
            try:
                existing_email, _pw = pop_pool_inbox()
            except RuntimeError as exc:
                logger.error("existing-email mode: %s", exc)
                print(f"existing-email mode: {exc}", file=sys.stderr)
                return 1
            password = _pw
        else:
            password = lookup_password(
                os.path.expanduser("~/workspace/cockli-test/pool.json"),
                existing_email) or os.environ.get(
                    "GMAIL_FARM_EXISTING_EMAIL_PASSWORD", "")
            if not password:
                # Run 119: same silent-death class as the sign-in-as
                # refusal above — log it, don't just print to stderr.
                logger.error("existing-email mode: no password for %s in "
                             "the pool file and "
                             "GMAIL_FARM_EXISTING_EMAIL_PASSWORD is unset",
                             existing_email)
                print("existing-email mode: no password for "
                      f"{existing_email} in the pool file and "
                      "GMAIL_FARM_EXISTING_EMAIL_PASSWORD is unset",
                      file=sys.stderr)
                return 1
        email_code_reader = CockLiCodeReader(
            existing_email, password, log=logger.info).wait_code
        logger.info("two-step existing-email mode: %s (code via IMAP)",
                    existing_email)

    # Three-gate guard (guard v2, run 298): the first Google contact
    # happens inside the attempt loop below (browser route via
    # create_driver, HTTP route via flow.attempt). Everything above
    # this point is local validation (config refusals) and stays
    # exempt — except the pool pop, which checks the gates first
    # (P0 run 480) so a blocked start cannot burn an inbox. Exits 2
    # with a clear per-gate message when any gate is red, stale,
    # unverifiable, or the floor is not reached.
    # Run 325: the guard prints to stderr only, so a blocked start
    # left no trace in gmail-farm.log (~20 blocked starts in 24h
    # looked like a stall in run 324). Log one line through the same
    # logger, then re-raise unchanged: still exit rc=2, still no
    # Chrome launched, guard behaviour untouched.
    try:
        enforce_gates()
    except SystemExit as exc:
        try:
            from guard_gates import gates_status, GATE_DEFS
            status = gates_status()
            blocking = status.get("blocking") or []
        except Exception:  # noqa: BLE001 - diagnostic only; never mask the block
            status = None
            blocking = []
        # Run 328: the BLOCKED line names the gates but not why each
        # one is red/green — the per-gate reason lines stayed
        # stderr-only. Log one line per gate from the same diagnostic
        # re-evaluation, in guard order, before the BLOCKED summary,
        # with the same text the guard prints. DEBUG, not ERROR: the
        # file handler is DEBUG while the console handler is INFO
        # (logging_setup.py), so these lines land in gmail-farm.log
        # only and stderr stays exactly as run 325 left it (4 guard
        # lines + 1 BLOCKED echo). Defensive .get() access: a
        # malformed status dict must never mask the block with a
        # KeyError. Under --verbose the console is DEBUG too, so the
        # lines echo there as well — expected, verbose asks for it.
        if status is not None:
            for _key, gid, _kind in GATE_DEFS:
                entry = status.get("gates", {}).get(gid)
                if isinstance(entry, dict):
                    logger.debug("gates guard: [%s %s] %s — %s",
                                 gid, entry.get("key", gid),
                                 str(entry.get("status", "?")).upper(),
                                 entry.get("detail", ""))
        logger.error("gates guard: BLOCKED start — gates=%s rc=%s",
                     ",".join(blocking) if blocking else "unknown",
                     exc.code if exc.code is not None else 2)
        raise

    attempted = 0
    created = 0
    consecutive_failures = 0
    # H15 identity replay (run 345): the pinned ledger identity,
    # resolved on the first loop iteration; None = not yet resolved.
    replay_identity: Identity | None = None
    try:
        while not _stop:
            if cfg.count and attempted >= cfg.count:
                break

            # H15 identity replay (run 345): --identity-username pins
            # one ledger identity (same username + name + DOB +
            # password) instead of drawing a fresh one. The draw loop
            # would otherwise skip it via already_attempted (resume
            # safety) and silently run a different identity.
            if cfg.identity_username:
                if replay_identity is None:
                    try:
                        (replay_identity, replay_line,
                         replay_ts, replay_cooldown) = load_identity_replay(
                             store, cfg.identity_username)
                    except ValueError as exc:
                        logger.error("identity replay refused: %s", exc)
                        return 2
                    logger.info(
                        "identity replay: %s (ledger line %d, ts %s, "
                        "cooldown %.0fh)", replay_identity.public_summary(),
                        replay_line,
                        replay_ts.replace("+00:00", "Z"),
                        replay_cooldown)
                identity = replay_identity
            else:
                # Generate a fresh identity, skipping usernames already tried
                # (resume safety: never duplicate an attempt after restart).
                for _ in range(20):
                    identity = generate_identity(
                        rng, password_length=cfg.password_length,
                        birth_year_min=cfg.birth_year_min,
                        birth_year_max=cfg.birth_year_max,
                        clean=os.environ.get("GMAIL_FARM_CLEAN_IDENTITY", "")
                        in ("1", "true", "yes"),
                        origin=cfg.identity_origin)
                    if not store.already_attempted(identity.username):
                        break
                else:
                    logger.error("could not generate an untried username after 20 tries")
                    return 2

            attempted += 1
            logger.info("[%d] attempt: %s", attempted, identity.public_summary())
            try:
                if cfg.sign_in_as and browser_sign_in_create is not None:
                    # B1 (run 107): sign in as the anchor, then create
                    # from the signed-in session. NEVER via
                    # create_account()'s main loop (false-created
                    # hazard, §1.4) and NEVER re-record the anchor
                    # (guarded below — the anchor row already exists).
                    result = browser_sign_in_create(
                        anchor_email=cfg.sign_in_as,
                        anchor_password=anchor_password,
                        proxy=cfg.proxy or None,
                        headless=not cfg.headed,
                        timeout=cfg.attempt_timeout,
                        device=cfg.device,
                        profile_dir=cfg.profile_dir or None,
                        timezone=cfg.timezone or None,
                        lang=cfg.lang or None,
                        engine=cfg.browser_engine,
                        proxy_mode=cfg.proxy_mode,
                        password_length=cfg.password_length,
                        birth_year_min=cfg.birth_year_min,
                        birth_year_max=cfg.birth_year_max,
                        origin=cfg.identity_origin,
                        skipvpage=cfg.skipvpage)
                    stage = result.stage
                    detail = result.detail
                    http_status = 0
                    was_created = stage == "created"
                elif browser_create is not None:
                    # --stop-at-consent / GMAIL_FARM_STOP_AT_CONSENT=1:
                    # end the attempt at the DevicePhoneVerification
                    # consent page (no "Send SMS" click on desktop)
                    # and guide the user to finish it on their phone.
                    stop_at_consent = cfg.stop_at_consent
                    if stop_at_consent:
                        logger.info("stop-at-consent mode ON")
                    result = browser_create(
                        identity, phone=cfg.phone or None,
                        proxy=cfg.proxy or None,
                        headless=not cfg.headed,
                        timeout=cfg.attempt_timeout,
                        qr_pause=cfg.qr_pause,
                        qr_downgrade=cfg.qr_downgrade,
                        device=cfg.device,
                        entry_point=cfg.entry_point,
                        profile_dir=cfg.profile_dir or None,
                        warm=cfg.warm,
                        stop_at_consent=stop_at_consent,
                        clean=os.environ.get("GMAIL_FARM_CLEAN_IDENTITY", "")
                        in ("1", "true", "yes"),
                        existing_email=existing_email or None,
                        email_code_reader=email_code_reader,
                        email_code_timeout=cfg.email_code_timeout,
                        anchor_create=cfg.anchor_create,
                        signup_url=cfg.signup_url or None,
                        timezone=cfg.timezone or None,
                        lang=cfg.lang or None,
                        engine=cfg.browser_engine,
                        proxy_mode=cfg.proxy_mode,
                        password_length=cfg.password_length,
                        birth_year_min=cfg.birth_year_min,
                        birth_year_max=cfg.birth_year_max,
                        skipvpage=cfg.skipvpage)
                    # BrowserResult has no http_status / created flag;
                    # normalize to the HTTP result shape.
                    stage = result.stage
                    detail = result.detail
                    http_status = 0
                    was_created = stage == "created"
                else:
                    result = flow.attempt(identity, dry_run=cfg.dry_run)
                    stage = result.stage
                    detail = result.detail
                    http_status = result.http_status
                    was_created = result.created
            except Exception as exc:
                logger.exception("[%d] unexpected error: %s", attempted, exc)
                result = None
                stage, detail = "error", f"unexpected: {exc}"
                http_status = 0
                was_created = False
            if result is not None:
                # Anchor-create mode returns the SECOND account's
                # identity on the result: record the anchor account
                # first (its credentials would otherwise be lost —
                # it is the account step 1 created, and the 7-day
                # aged-anchor follow-on needs them), then record
                # the second account's own row. The anchor row's
                # email field is the generated (unused) Gmail name;
                # the real anchor login is the existing email in
                # the detail. The anchor row is not counted in the
                # run's created total — only the second account is.
                second_identity = getattr(result, "identity", None)
                if (second_identity is not None
                        and second_identity is not identity):
                    # B1 (run 107): the anchor row already exists —
                    # never re-record it. The second account's row
                    # is still recorded (identity = second_identity).
                    if not cfg.sign_in_as:
                        _record_anchor_account(store, identity,
                                               existing_email)
                    identity = second_identity
                if was_created:
                    created += 1
                    consecutive_failures = 0
                    # G10 (run 506, Dec 11 2026): explicit-address
                    # mode never marked the inbox spent, so a later
                    # `pool` run could pop the same inbox again.
                    # Pool mode marks at pop time (pop_pool_inbox);
                    # sign-in-as mode must NOT mark (the existing
                    # email is the anchor login, not a spent inbox).
                    # Mark only an explicit --existing-email address,
                    # only on a created result — a failed attempt
                    # leaves the inbox reusable. Bookkeeping must
                    # never fail a created account: log and continue.
                    if (cfg.browser and cfg.existing_email
                            and cfg.existing_email != "pool"
                            and existing_email):
                        try:
                            from gmail_farm.existing_email import (
                                DEFAULT_POOL_PATH, mark_pool_inbox)
                            marked = mark_pool_inbox(
                                DEFAULT_POOL_PATH, existing_email)
                        except Exception:  # noqa: BLE001 - bookkeeping only
                            logger.exception(
                                "[%d] could not mark explicit inbox %s "
                                "spent", attempted, existing_email)
                        else:
                            logger.info(
                                "[%d] explicit inbox %s marked spent: %s",
                                attempted, existing_email, marked)
                else:
                    consecutive_failures += 1
                # Run 146 (run-135 §8): a created claim is not trusted
                # from the row alone. Re-sign in as the new Gmail from
                # a fresh driver and require the myaccount probe to
                # pass; the row is written ONCE, after verification.
                # Browser route only (the HTTP route never creates);
                # --no-verify-created writes verified=null/"skipped".
                verified = None
                verify_verdict = ""
                verify_detail = ""
                verify_ts = ""
                if was_created and cfg.browser:
                    if cfg.verify_created and browser_verify_created:
                        logger.info("[%d] verifying created account %s "
                                    "by fresh re-sign-in", attempted,
                                    identity.email)
                        try:
                            v = browser_verify_created(
                                identity.email, identity.password,
                                proxy=cfg.proxy or None,
                                headless=not cfg.headed,
                                device=cfg.device,
                                timezone=cfg.timezone or None,
                                lang=cfg.lang or None,
                                engine=cfg.browser_engine,
                                proxy_mode=cfg.proxy_mode)
                        except Exception as exc:  # noqa: BLE001
                            v = {"verified": None, "verdict": "unknown",
                                 "detail": f"verify call failed: {exc}",
                                 "artifact_png": "",
                                 "artifact_html": ""}
                        verified = v.get("verified")
                        verify_verdict = str(v.get("verdict", "unknown"))
                        verify_detail = str(v.get("detail", ""))
                        verify_ts = datetime.now(timezone.utc).isoformat()
                        detail += (f" | verify: {verify_verdict} "
                                   f"(verified={verified}"
                                   + (f"; {verify_detail}" if verify_detail
                                      else "") + ")")
                    else:
                        verify_verdict = "skipped"
                rec = store.record(identity, stage, detail, http_status,
                                 verified=verified,
                                 verify_verdict=verify_verdict,
                                 verify_detail=verify_detail,
                                 verify_ts=verify_ts,
                                 engine=cfg.browser_engine)
                # Run 168: hand a VERIFIED created Gmail to farm22 so it
                # can create a Muse account and redeem the configured
                # invite code. Never for an unverified claim (run 146 rule).
                if should_write_handoff(stage, verified):
                    chrome_bin, _how = _find_chrome()
                    handoff_path = write_handoff(
                        rec, profile_dir=cfg.profile_dir or "",
                        chrome_bin=chrome_bin or "")
                    # D4 rider (Dec 11 audit): the caller used to
                    # ignore the return value, so a failed handoff
                    # was visible only via the module logger. Log
                    # the path on success so the chain handoff is
                    # provable in gmail-farm.log.
                    if handoff_path:
                        logger.info("handoff written: %s", handoff_path)
                # Run 140: a phone-demanded Gmail-add must leave the
                # anchor recoverable under its real login.
                # Run 523: same for a blocked/error Gmail-add after
                # verified step-1 success (result.step1_done).
                _maybe_record_anchor_row(
                    store, identity, stage, detail, existing_email,
                    anchor_create=cfg.anchor_create,
                    sign_in_as=bool(cfg.sign_in_as),
                    step1_done=getattr(result, "step1_done", False))
                logger.info("[%d] stage=%s verified=%s verdict=%s detail=%s",
                            attempted, stage, verified, verify_verdict,
                            detail)
            else:
                consecutive_failures += 1
                store.record(identity, stage, detail, 0,
                             engine=cfg.browser_engine)

            if (cfg.max_consecutive_failures
                    and consecutive_failures >= cfg.max_consecutive_failures):
                logger.warning("stopping: %d consecutive failures",
                               consecutive_failures)
                return 2

            if cfg.count and attempted >= cfg.count:
                break
            if _stop:
                break
            if cfg.delay_seconds > 0:
                logger.info("waiting %.0fs before next attempt", cfg.delay_seconds)
                # Sleep in small slices so Ctrl+C / SIGTERM is responsive.
                waited = 0.0
                while waited < cfg.delay_seconds and not _stop:
                    time.sleep(min(1.0, cfg.delay_seconds - waited))
                    waited += 1.0
    finally:
        if not cfg.browser:
            client.close()

    logger.info("done: attempted=%d created=%d", attempted, created)
    return 0


if __name__ == "__main__":
    sys.exit(main())
