#!/usr/bin/env python3
"""Step-0 probe for the DICE signup entry point (audit gap 3, Dec 10 2026).

Opens the Chrome profile-picker sign-in URL
``https://accounts.google.com/signin/chrome/sync?ssp=1`` (the DICE
entry, ``ENTRY_POINTS["dice"]`` in ``gmail_farm/browser.py``), follows
the in-session "Create account" -> "For my personal use" path, and
records whether the signup form is reached and what it looks like.

This is a PROBE, not an account attempt: it enters NO identity data
(no name, birthday, username, password) and creates NOTHING. It only
answers the step-0 question run 409 left open: does the DICE route
reach the signup form at all, and does the landing form differ from
the direct entry (different params, a "Don't have an email address"
link, any skip/recovery affordance)?

Verdict (run 391 §2.2 criteria, adapted to a no-fill probe):
- ``ROUTE_OK``  — DICE URL loaded and the in-session clicks reached
  the signup form (``webcreateaccount`` in the URL, the
  ``/lifecycle/flows/signup`` route, or a ``firstName``
  field present). The route works; a live DICE attempt
  (``gmail_farm.py --entry-point dice``) is the next step.
- ``ROUTE_BROKEN`` — the DICE URL did not load, "Create account" was
  not found, or the form was never reached. The DICE test cannot
  proceed; do not spend a live attempt on it.
- ``AFFORDANCE`` is recorded separately, never as the verdict: whether
  a "Don't have an email address" link or any Skip/recovery text was
  observed on the landing pages. The full wall verdict (same form +
  identical QR wall vs a skip) needs a live attempt and is OUT of
  scope here.

Gates: the live path builds its driver through
``gmail_farm.browser.create_driver`` with the default
``google_contact=True``, so the three-gate guard (Dec 5 boundary,
HOLD) blocks it while red — exactly as a live attempt is blocked.
``--dry-run`` prints the plan and exits without a driver.

Usage (from the repo root):
    GMAIL_FARM_CHROME_BIN=/home/hatch/.cache/chrome-for-testing/chrome-linux64/chrome \\
        .venv/bin/python probe_dice_link.py [--headed] [--timeout 30]
    .venv/bin/python probe_dice_link.py --dry-run   # no browser, no Google contact
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import time
from urllib.parse import parse_qs, urlparse

DICE_URL = "https://accounts.google.com/signin/chrome/sync?ssp=1"
# Never run the probe against the warmed profile: a probe must not
# contaminate profiles/vm-warm1 (the twice-warmed profile is the
# trust asset; the warmed-profile DICE test is a later live run via
# gmail_farm.py --entry-point dice --profile-dir profiles/vm-warm1).
FORBIDDEN_PROFILE_MARKER = "vm-warm1"


def classify_dice_probe(observations: dict) -> dict:
    """Pure verdict classifier (unit-tested, no browser needed).

    ``observations`` keys: ``loaded`` (bool), ``entered`` (bool),
    ``form_reached`` (bool), ``affordances`` (list of str),
    ``form_url`` (str). Returns the verdict dict.
    """
    affordances = observations.get("affordances") or []
    if not observations.get("loaded"):
        verdict, reason = "ROUTE_BROKEN", "DICE URL did not load"
    elif not observations.get("entered"):
        verdict, reason = (
            "ROUTE_BROKEN",
            "DICE URL loaded but 'Create account' / 'For my personal use' "
            "not found (no route to the signup form)",
        )
    elif not observations.get("form_reached"):
        verdict, reason = (
            "ROUTE_BROKEN",
            "clicks succeeded but the signup form was never reached",
        )
    else:
        verdict = "ROUTE_OK"
        reason = "DICE route reached the signup form"
        if affordances:
            reason += "; affordance observed: " + ", ".join(affordances)
        else:
            reason += "; no skip/recovery affordance observed"
    out = {
        "verdict": verdict,
        "reason": reason,
        "form_url": observations.get("form_url") or "",
        "affordances": affordances,
    }
    params = parse_qs(urlparse(out["form_url"]).query) if out["form_url"] else {}
    out["form_params"] = {k: v[0] for k, v in params.items()}
    return out


def _page_markers(driver) -> dict:
    """Presence checks on the current page (no clicks)."""
    from gmail_farm.browser import _smart_find

    src = driver.page_source or ""
    return {
        "create_account": "Create account" in src,
        "for_personal_use": "For my personal use" in src,
        "dont_have_email": "Don't have an email address" in src,
        "skip_text": ("Skip" in src) or ("Not now" in src),
        "first_name_field": _smart_find(driver, [("id", "firstName")],
                                        timeout=3) is not None,
        "webcreateaccount": "webcreateaccount" in (driver.current_url or ""),
    }


def _form_reached(markers: dict, form_url: str) -> bool:
    """Signup form reached: webcreateaccount URL, firstName field, or
    the lifecycle signup route (run 386 §1a: signup may land on
    ``/lifecycle/flows/signup`` instead of ``webcreateaccount`` —
    without this, a DICE landing there false-negatives as
    ROUTE_BROKEN). Pure, unit-tested."""
    return bool(markers.get("webcreateaccount")
                or markers.get("first_name_field")
                or "/lifecycle/flows/signup" in (form_url or ""))


def run_probe(headless: bool, timeout: int, profile_dir: str | None,
              dump_dir: str) -> dict:
    """Live probe. Returns the verdict dict. Raises SystemExit(2) when
    the gates guard blocks the driver build (expected while red)."""
    from gmail_farm.browser import (
        _enter_via,
        _load_page,
        close_driver,
        create_driver,
    )

    # Three-gate guard, direct (helper 481, O1 hardening): enforce
    # here instead of relying only on create_driver's default
    # google_contact=True, so a future edit adding
    # google_contact=False cannot silently unguard this probe.
    # Exits 2 when any gate blocks.
    from guard_gates import enforce_gates
    enforce_gates()
    stamp = time.strftime("%Y%m%d-%H%M%S")
    observations: dict = {
        "loaded": False, "entered": False, "form_reached": False,
        "affordances": [], "form_url": "", "dice_url": DICE_URL,
        "stamp": stamp,
    }
    driver = None
    try:
        driver = create_driver(headless=headless, profile_dir=profile_dir)
        if not _load_page(driver, DICE_URL, tries=3):
            return _finish(driver, observations, dump_dir, stamp)
        observations["loaded"] = True
        time.sleep(2)
        markers = _page_markers(driver)
        if markers["dont_have_email"]:
            observations["affordances"].append("dont_have_email_link")
        if markers["skip_text"]:
            observations["affordances"].append("skip_or_not_now_text")
        if not _enter_via(driver, "dice"):
            return _finish(driver, observations, dump_dir, stamp)
        observations["entered"] = True
        time.sleep(2)
        markers = _page_markers(driver)
        observations["form_url"] = driver.current_url or ""
        if markers["dont_have_email"] and "dont_have_email_link" \
                not in observations["affordances"]:
            observations["affordances"].append("dont_have_email_link")
        if markers["skip_text"] and "skip_or_not_now_text" \
                not in observations["affordances"]:
            observations["affordances"].append("skip_or_not_now_text")
        observations["form_reached"] = _form_reached(
            markers, observations["form_url"])
        return _finish(driver, observations, dump_dir, stamp)
    except Exception as exc:  # noqa: BLE001 - M4: a driver-build
        # failure must still emit a ROUTE-BROKEN verdict JSON instead
        # of a bare traceback. SystemExit from enforce_gates (gates
        # red) is NOT caught: the guard still blocks.
        observations["driver_error"] = str(exc)[:300]
        verdict = _finish(None, observations, dump_dir, stamp)
        verdict["driver_error"] = observations["driver_error"]
        return verdict
    finally:
        if driver is not None:
            close_driver(driver)


def _finish(driver, observations: dict, dump_dir: str, stamp: str) -> dict:
    """Dump the landing HTML and classify. ``driver`` may be mid-flow;
    the caller still closes it."""
    verdict = classify_dice_probe(observations)
    verdict["stamp"] = stamp
    verdict["dice_url"] = DICE_URL
    try:
        os.makedirs(dump_dir, exist_ok=True)
        html_path = os.path.join(dump_dir, f"probe-dice-{stamp}.html")
        with open(html_path, "w", encoding="utf-8") as fh:
            fh.write(driver.page_source or "")
        verdict["html_dump"] = html_path
        verdict["landed_url"] = driver.current_url or ""
    except Exception as exc:  # noqa: BLE001 - dump is best-effort
        verdict["html_dump_error"] = str(exc)
    return verdict


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Step-0 probe: does the DICE entry reach the signup form?")
    parser.add_argument("--headed", action="store_true",
                        help="show the browser (needs a display)")
    parser.add_argument("--timeout", type=int, default=30,
                        help="page-load wait in seconds [default: 30]")
    parser.add_argument("--profile-dir", default="",
                        help="Chrome profile dir (default: fresh temp "
                        "profile; NEVER profiles/vm-warm1)")
    parser.add_argument("--dump-dir", default="runs",
                        help="directory for the HTML dump [default: runs]")
    parser.add_argument("--out", default="",
                        help="JSON verdict path [default: "
                        "runs/probe-dice-<ts>.json]")
    parser.add_argument("--dry-run", action="store_true",
                        help="print the plan and exit; no browser, no "
                        "Google contact")
    args = parser.parse_args(argv)

    if args.dry_run:
        plan = {
            "probe": "dice step-0",
            "dice_url": DICE_URL,
            "steps": [
                "build driver (create_driver, gates enforced)",
                "load DICE URL",
                "click 'Create account' -> 'For my personal use' "
                "(_enter_via dice)",
                "record form URL params + affordances, dump HTML, classify",
            ],
            "fills_no_identity_data": True,
            "creates_nothing": True,
            "verdicts": ["ROUTE_OK", "ROUTE_BROKEN"],
        }
        print(json.dumps(plan, indent=2))
        return 0

    if FORBIDDEN_PROFILE_MARKER in (args.profile_dir or ""):
        print(f"refusing --profile-dir containing {FORBIDDEN_PROFILE_MARKER!r}: "
              "the probe must not touch the warmed profile", file=sys.stderr)
        return 2

    verdict = run_probe(headless=not args.headed, timeout=args.timeout,
                        profile_dir=args.profile_dir or None,
                        dump_dir=args.dump_dir)
    out_path = args.out or os.path.join(
        args.dump_dir, f"probe-dice-{verdict['stamp']}.json")
    os.makedirs(os.path.dirname(out_path) or ".", exist_ok=True)
    with open(out_path, "w", encoding="utf-8") as fh:
        json.dump(verdict, fh, indent=2)
    print(json.dumps(verdict, indent=2))
    print(f"verdict written to {out_path}")
    return 0 if verdict["verdict"] == "ROUTE_OK" else 1


if __name__ == "__main__":
    raise SystemExit(main())
