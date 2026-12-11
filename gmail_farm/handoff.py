"""gmail-farm -> farm22 handoff writer (run 167 design, staged run 168).

After a Gmail is created AND post-created verification passes
(``verified is True`` - run 146 rule), write one JSON file per account
under ``handoff/`` so farm22 can create a Muse account from it and
redeem the invite code from GMAIL_FARM_INVITE_CODE. Never write for an unverified
claim: a handoff must never exist for an account Google does not
actually know.

One file per account (never a single overwritten ``handoff.json``):
``handoff/<YYYYMMDD-HHMMSS>_<email-with-@-as-_at_>.json``.
Files are mode 600 - they contain the account password.
``handoff/`` is gitignored (a careless ``git add .`` must never push
Gmail passwords).
"""

from __future__ import annotations

import json
import logging
import os
from datetime import datetime

log = logging.getLogger(__name__)

SCHEMA = "gmail-farm-handoff/1"
INVITE_CODE_ENV = "GMAIL_FARM_INVITE_CODE"
HANDOFF_DIR = "handoff"


def invite_code() -> str:
    """Invite code from the environment, never hardcoded.

    Set GMAIL_FARM_INVITE_CODE to the code the Muse account should
    redeem. Empty when unset: the handoff then carries no code and
    the farm22 consumer falls back to its own configured code.
    """
    return os.environ.get(INVITE_CODE_ENV, "").strip()


def should_write_handoff(stage: str, verified) -> bool:
    """Guard: only a verified created claim may produce a handoff."""
    return stage == "created" and verified is True


def handoff_filename(email: str, ts: str) -> str:
    """``<YYYYMMDD-HHMMSS>_<email-with-@-as-_at_>.json``."""
    try:
        stamp = datetime.fromisoformat(ts).strftime("%Y%m%d-%H%M%S")
    except (TypeError, ValueError):
        stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    return f"{stamp}_{email.replace('@', '_at_')}.json"


def build_handoff(rec: dict, profile_dir: str = "",
                  chrome_bin: str = "") -> dict:
    """Build the handoff payload from a ``store.record`` row."""
    dob = (f"{rec['birth_year']:04d}-{rec['birth_month']:02d}"
           f"-{rec['birth_day']:02d}")
    return {
        "schema": SCHEMA,
        "created_ts": rec.get("ts", ""),
        "email": rec["email"],
        "password": rec["password"],
        "first_name": rec["first_name"],
        "last_name": rec["last_name"],
        "dob": dob,
        "recovery_email": None,
        "verified": True,
        "verify_verdict": rec.get("verify_verdict", ""),
        "verify_ts": rec.get("verify_ts", ""),
        "profile_dir": os.path.abspath(profile_dir) if profile_dir else "",
        "chrome_bin": chrome_bin or "",
        "accounts_jsonl_ts": rec.get("ts", ""),
        "invite_code": invite_code(),
    }


def write_handoff(rec: dict, profile_dir: str = "",
                  chrome_bin: str = "",
                  handoff_dir: str = HANDOFF_DIR) -> str | None:
    """Write one handoff file. Returns the path, or None on failure.

    Never raises: a handoff failure must not fail the account run.
    """
    # D4 (Dec 11 audit): build_handoff indexes rec["email"] etc.
    # directly, so it used to sit BEFORE the try — a malformed
    # record raised KeyError out of a function whose docstring
    # promises never to raise. Build inside the try; catch
    # Exception, not just OSError, so the promise holds.
    try:
        payload = build_handoff(rec, profile_dir=profile_dir,
                                chrome_bin=chrome_bin)
        name = handoff_filename(rec["email"], rec.get("ts", ""))
        path = os.path.join(handoff_dir, name)
        os.makedirs(handoff_dir, exist_ok=True)
        with open(path, "w", encoding="utf-8") as fh:
            json.dump(payload, fh, ensure_ascii=False, indent=2)
            fh.write("\n")
        os.chmod(path, 0o600)
    except Exception as exc:  # noqa: BLE001 - never raises by design
        log.warning("handoff write failed for %s: %s",
                    rec.get("email", "?"), exc)
        return None
    return path
