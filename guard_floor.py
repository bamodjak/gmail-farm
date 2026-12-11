#!/usr/bin/env python3
"""K42 dormancy-floor guard (helper run 264, Dec 8 2026).

Technical guard so no Google-contacting command in this repo can run
before the longwarm profile has been dormant for 24 h.

Anchor (independently recomputed twice, runs 260 and 264, from the
longwarm profile's History sqlite — never by opening the profile in
Chrome): latest Google-host visit 2026-12-08 01:04:54 UTC (Google
Maps), raw Chrome timestamp 13441165494548178, 2879 urls, History
md5 b957cb717371b9fbb7845dd8ee1a2108. Floor = anchor + 24 h, rounded
UP 6 s to 2026-12-09 01:05:00 UTC (= 02:05:00 CET) to also cover the
strictest reading (cookie creation, run 260 §1.3).

Rules (fail-closed — any doubt blocks):
  * now < floor AND the anchor re-verifies exactly -> BLOCK
    ("floor not reached").
  * now < floor AND the anchor does NOT re-verify (History missing,
    latest Google visit moved, url count changed, md5 changed) ->
    BLOCK ("anchor cannot be re-verified — floor invalid, recompute
    before any Google contact"). A moved anchor means the profile
    was touched, so the dormancy premise is broken.
  * now < anchor itself (clock skewed backwards) -> BLOCK.
  * now >= floor -> ALLOW. The dormancy period has elapsed; an
    anchor mismatch discovered after the floor is reported as a
    warning but no longer blocks (it cannot un-burn the wait).
  * FLOOR.json missing or unparseable -> BLOCK.

There is deliberately NO environment override and NO --force flag.
The only way past the guard before the floor is to edit FLOOR.json,
which is a visible, reviewable change (git diff) — not a silent
one-line env var in a cron command.

Wiring (staged diff, run 264):
  * gmail_farm.browser.create_driver(..., google_contact=True):
    enforces the guard by default. Local-only callers
    (stealth_check.py, probe_fingerprint.py) and the Yandex-only
    probe (probe_yandex.py, no Google host, vm-warm1 profile) pass
    google_contact=False.
  * gmail_farm.py main(): enforces before any attempt mode
    (covers the HTTP route, which never calls create_driver).
    --check / --list / --export never touch Google and stay exempt.
  * warm_firefox_profile.py, probes/probe_firefox_selenium_run78.py,
    probes/probe_chrome_mitm_run79.py, probes/probe_gmail_firefox_proxy.py:
    build drivers without create_driver, so they call
    enforce_floor() directly.
  * gmail_farm_cli.py / gmail_farm_gui.py launch gmail_farm.py as a
    subprocess, so they are covered through its main() guard.

Usage:
    python guard_floor.py            # exit 0 = allowed, exit 2 = blocked
    from guard_floor import enforce_floor; enforce_floor()
"""
from __future__ import annotations

import hashlib
import json
import os
import shutil
import sqlite3
import sys
import tempfile
from datetime import datetime, timezone

FLOOR_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                          "FLOOR.json")

# Same Google-host set as the run 260 recompute.
GOOGLE_HOST_PATTERNS = (
    "%google.com%",
    "%googleapis.com%",
    "%youtube.com%",
    "%gstatic.com%",
    "%googleusercontent.com%",
)

BLOCK_EXIT = 2


class FloorBlocked(Exception):
    """Raised by floor_status() internals; enforce_floor() turns it
    into SystemExit(BLOCK_EXIT). Kept separate so tests can assert
    on the reason without catching SystemExit."""


def _parse_utc(value: str) -> datetime:
    return datetime.fromisoformat(str(value).replace("Z", "+00:00"))


def load_floor(floor_path: str | None = None) -> dict:
    """Read FLOOR.json. Raises FloorBlocked when it is missing or
    unparseable, and when the floor time itself does not parse."""
    path = floor_path or FLOOR_FILE
    try:
        with open(path, "r", encoding="utf-8") as fh:
            data = json.load(fh)
    except (OSError, ValueError) as exc:
        raise FloorBlocked(f"FLOOR file unreadable ({path}): {exc}")
    if not isinstance(data, dict) or "floor_utc" not in data:
        raise FloorBlocked(f"FLOOR file has no floor_utc ({path})")
    try:
        _parse_utc(data["floor_utc"])
    except ValueError as exc:
        raise FloorBlocked(f"FLOOR file floor_utc unparseable: {exc}")
    return data


def _file_md5(path: str) -> str:
    digest = hashlib.md5()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _recompute_anchor(history_path: str) -> dict:
    """Re-derive the anchor from a History file WITHOUT touching the
    live profile: copy to a temp file, query it read-only.

    Returns {"latest_raw_ts": int|None, "url_count": int, "md5": str}.
    Raises FloorBlocked when the file is missing or unreadable.
    """
    if not os.path.isfile(history_path):
        raise FloorBlocked(f"anchor History missing: {history_path}")
    md5 = _file_md5(history_path)
    tmpdir = tempfile.mkdtemp(prefix="guard_floor_")
    copy = os.path.join(tmpdir, "History")
    try:
        shutil.copyfile(history_path, copy)
        conn = sqlite3.connect(f"file:{copy}?mode=ro", uri=True)
        try:
            where = " OR ".join("u.url LIKE ?" for _ in GOOGLE_HOST_PATTERNS)
            row = conn.execute(
                "SELECT MAX(v.visit_time) FROM visits v"
                " JOIN urls u ON v.url = u.id WHERE " + where,
                GOOGLE_HOST_PATTERNS).fetchone()
            latest = row[0] if row else None
            count = conn.execute("SELECT COUNT(*) FROM urls").fetchone()[0]
        finally:
            conn.close()
    except sqlite3.Error as exc:
        raise FloorBlocked(f"anchor History unreadable ({history_path}): {exc}")
    finally:
        shutil.rmtree(tmpdir, ignore_errors=True)
    return {"latest_raw_ts": latest, "url_count": count, "md5": md5}


def _verify_anchor(floor: dict,
                   history_path: str | None = None) -> tuple[bool, str]:
    """Check the recorded anchor against the live History file.

    All four legs must match exactly: latest Google visit (raw
    Chrome µs), url count, md5, and the file must exist. Returns
    (ok, detail).
    """
    history = history_path or floor.get("anchor_history", "")
    if not history:
        return False, "FLOOR file has no anchor_history path"
    try:
        actual = _recompute_anchor(history)
    except FloorBlocked as exc:
        return False, str(exc)
    expected_ts = floor.get("anchor_raw_chrome_ts")
    expected_count = floor.get("anchor_url_count")
    expected_md5 = floor.get("anchor_history_md5")
    if actual["latest_raw_ts"] != expected_ts:
        return False, (
            f"anchor moved: latest Google visit raw ts "
            f"{actual['latest_raw_ts']} != recorded {expected_ts}")
    if actual["url_count"] != expected_count:
        return False, (
            f"anchor moved: url count {actual['url_count']} "
            f"!= recorded {expected_count}")
    if actual["md5"] != expected_md5:
        return False, (
            f"anchor moved: History md5 {actual['md5']} "
            f"!= recorded {expected_md5}")
    return True, (f"anchor verified: latest Google visit "
                  f"{floor.get('anchor_latest_google_visit_utc')} "
                  f"({expected_ts}), {expected_count} urls, md5 match")


def floor_status(now: datetime | None = None,
                 floor_path: str | None = None,
                 history_path: str | None = None) -> dict:
    """Evaluate the guard without exiting.

    Returns {"allowed": bool, "reason": str, "floor_utc": str,
    "floor_cet": str, "now_utc": str, "anchor_ok": bool|None,
    "anchor_detail": str}. ``now`` / ``floor_path`` / ``history_path``
    exist so tests can inject a fake clock, floor file and History.
    """
    current = now or datetime.now(timezone.utc)
    if current.tzinfo is None:
        current = current.replace(tzinfo=timezone.utc)
    try:
        floor = load_floor(floor_path)
    except FloorBlocked as exc:
        return {"allowed": False, "reason": str(exc), "floor_utc": "",
                "floor_cet": "", "now_utc": current.isoformat(),
                "anchor_ok": False, "anchor_detail": str(exc)}
    floor_dt = _parse_utc(floor["floor_utc"])
    anchor_dt = None
    try:
        anchor_dt = _parse_utc(floor["anchor_latest_google_visit_utc"])
    except (KeyError, ValueError):
        anchor_dt = None
    if anchor_dt is not None and current < anchor_dt:
        return {"allowed": False,
                "reason": ("system clock is BEFORE the anchor visit "
                           f"({current.isoformat()} < "
                           f"{anchor_dt.isoformat()}) — clock skew, "
                           "refusing to run"),
                "floor_utc": floor["floor_utc"],
                "floor_cet": floor.get("floor_cet", ""),
                "now_utc": current.isoformat(),
                "anchor_ok": False,
                "anchor_detail": "clock before anchor"}
    if current >= floor_dt:
        ok, detail = _verify_anchor(floor, history_path)
        reason = (f"floor reached ({floor['floor_utc']}); "
                  f"anchor check: {detail}")
        return {"allowed": True, "reason": reason,
                "floor_utc": floor["floor_utc"],
                "floor_cet": floor.get("floor_cet", ""),
                "now_utc": current.isoformat(),
                "anchor_ok": ok, "anchor_detail": detail}
    ok, detail = _verify_anchor(floor, history_path)
    if not ok:
        return {"allowed": False,
                "reason": ("anchor cannot be re-verified — floor "
                           f"invalid: {detail}. Recompute the floor "
                           "before any Google contact."),
                "floor_utc": floor["floor_utc"],
                "floor_cet": floor.get("floor_cet", ""),
                "now_utc": current.isoformat(),
                "anchor_ok": False, "anchor_detail": detail}
    remaining = floor_dt - current
    return {"allowed": False,
            "reason": (f"floor not reached: {detail}; "
                       f"{remaining} remaining until "
                       f"{floor['floor_utc']} "
                       f"({floor.get('floor_cet', '')})"),
            "floor_utc": floor["floor_utc"],
            "floor_cet": floor.get("floor_cet", ""),
            "now_utc": current.isoformat(),
            "anchor_ok": True, "anchor_detail": detail}


def enforce_floor(now: datetime | None = None,
                  floor_path: str | None = None,
                  history_path: str | None = None) -> None:
    """Block (SystemExit 2, message on stderr) when Google contact
    is not allowed yet; return None when it is. This is the call
    entry points make before launching a browser or an HTTP flow."""
    status = floor_status(now=now, floor_path=floor_path,
                          history_path=history_path)
    if status["allowed"]:
        print(f"floor guard: ALLOWED — {status['reason']}",
              file=sys.stderr, flush=True)
        return
    print(f"floor guard: BLOCKED — {status['reason']}",
          file=sys.stderr, flush=True)
    raise SystemExit(BLOCK_EXIT)


def main(argv: list[str] | None = None) -> int:
    """CLI: exit 0 when Google contact is allowed, 2 when blocked."""
    try:
        enforce_floor()
    except SystemExit as exc:
        return int(exc.code or BLOCK_EXIT)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
