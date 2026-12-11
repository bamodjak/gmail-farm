#!/usr/bin/env python3
"""Standalone skipvpage probe (audit gap 2, Dec 11 2026).

Runs ONE minimal Gmail signup attempt with ``skipvpage=true`` applied
(variant A on the entry URL, B re-GET of the live crossflow URL, C
re-GET of the cached ``devicephoneverification/begin`` URL — as
implemented in ``gmail_farm/browser.py`` and wired to the
``--skipvpage`` CLI flag in ``gmail_farm/config.py``) and logs exactly
which page/step it lands on.

This script is a THIN probe, not a second attempt runner: it calls
the repo's own ``create_account`` with a fresh generated identity and
records the outcome as a JSON verdict. It exists so the skipvpage
question can be answered by one command with one log file, without
the full ``gmail_farm.py`` CLI (identity store, retries, handoff).

Differences from the existing mechanism (why a new file, not a
repeat):
- ``gmail_farm.py --skipvpage ...`` already runs the probe inline;
  this script is the standalone, single-purpose form the Dec 11
  task asked for, with its own verdict file and its own stop rule.
- Default profile is a FRESH temp profile, never the warmed
  ``profiles/vm-warm1`` (a probe must not contaminate the trust
  asset). The warmed-profile run stays a ``gmail_farm.py`` job
  (see the gap2-gap3 runbook).
- ``qr_pause`` is forced OFF: the script never reads stdin and
  never hangs at the QR pause.

Verdicts (``classify_skipvpage_probe``, pure, unit-tested):
- ``SKIP_AFFORDANCE`` — stage ``created``, OR stage
  ``phone_verification`` whose detail mentions a Skip / Not-now /
  recovery-email / SMS / voice affordance the baseline never showed.
  (The saved page dumps in ``runs/`` are the confirmation — the
  verdict alone does not prove an affordance is real.)
- ``SAME_WALL`` — stage ``phone_verification`` with no such
  affordance: the flag changed nothing.
- ``OTHER`` — stage ``blocked`` / ``error`` (or anything else):
  no verdict on the flag; the run died before the wall.

Whether variants B/C actually fired is visible in gmail-farm.log
(lines ``skipvpage probe B-crossflow: ...`` /
``skipvpage probe C-begin: ...`` / ``... skipped — ...``) and in
the verdict's ``variants_fired`` field (G2, run 516): the verdict
records the variants that FIRED, alongside the ones requested.
A SAME_WALL verdict with B/C unfired means the flag never ran.

Gates: the live path builds its driver through
``gmail_farm.browser.create_driver`` with the default
``google_contact=True``, so the three-gate guard (Dec 5 boundary,
HOLD) blocks it while red — exactly as a live attempt is blocked.
``--dry-run`` prints the plan and exits without a driver.

Usage (from the repo root):
    GMAIL_FARM_CHROME_BIN=/home/hatch/.cache/chrome-for-testing/chrome-linux64/chrome \\
        .venv/bin/python probe_skipvpage.py [--variant ABC] [--headed]
    .venv/bin/python probe_skipvpage.py --dry-run   # no browser, no Google contact
"""

from __future__ import annotations

import argparse
import json
import logging
import os
import random
import re
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

# Never run the probe against the warmed profile: a probe must not
# contaminate profiles/vm-warm1 (the twice-warmed profile is the
# trust asset; the warmed-profile skipvpage run is a gmail_farm.py
# job, see gap2-gap3-probe-runbook-2026-12-10.md).
FORBIDDEN_PROFILE_MARKER = "vm-warm1"

# Affordance keywords in a BrowserResult detail that would mean the
# flag opened something the baseline never showed. Kept narrow on
# purpose: the baseline phone_verification detail already mentions
# "consent" / "Send SMS" / "Try Again", which must NOT count.
#
# "skip" is NOT in this tuple: a bare substring match false-positives
# on "the skip failed", "skipped", "skipvpage had no effect" and the
# anchor branch's own "skip_present=False" (helper 514, Dec 11 2026).
# It is handled structurally by _skip_affordance() below instead.
AFFORDANCE_MARKERS = (
    "not now",
    "recovery email",
    "recovery-email",
    "use your existing email",
    "voice call",
    "call me",
)

# "skip" as a standalone word only: \b excludes "skipped",
# "skipvpage" and "skip_present" (_ is a word character).
_SKIP_WORD = re.compile(r"\bskip\b")
# Failure verbs within ~40 chars AFTER a standalone "skip":
# "the skip failed", "skip button did nothing", "skip link had no
# effect", "skip did not work". A Skip control that was found but
# whose click failed is NOT an affordance here — it matches
# _try_skip_phone's contract (a click that changes nothing is not
# a skip) and is a lead for the offline dump comparator, not for
# this classifier.
_SKIP_FAILURE_AFTER = re.compile(
    r"\bskip\b[^.;]{0,40}\b(failed|did not|didn't|didnt|had no effect|"
    r"no effect|did nothing|did not work|didn't work|didnt work|"
    r"not found|not present|not offered|not shown|not available|"
    r"not visible|missing|absent|ineffective|was ignored|ignored)\b")
# Negation within ~20 chars BEFORE a standalone "skip":
# "no skip button", "without a skip", "failed skip attempt".
_SKIP_FAILURE_BEFORE = re.compile(
    r"\b(no|without|missing|failed|not found)\b[^.;]{0,20}\bskip\b")


def _skip_affordance(detail_l: str) -> bool:
    """True only when the detail shows a Skip control as a distinct,
    affirmative signal — a live control label, or the anchor branch's
    own structured flag. False for failure sentences ("the skip
    failed"), for longer words ("skipped", "skipvpage"), and for the
    structured negative ("skip_present=False").

    The rule is presence, not attempted use: "Skip button visible"
    counts (a control the baseline never showed); "skip button did
    nothing" does not (the control was tried and inert).
    """
    # Structured negative vetoes first: the page itself reported no
    # skip control (anchor branch detail, browser.py:4239).
    if "skip_present=false" in detail_l or "skip=false" in detail_l:
        return False
    # Structured positive: the anchor branch's own signal that a
    # skip control is present (browser.py:4239/4282).
    if "skip_present=true" in detail_l or "skip=true" in detail_l:
        return True
    if not _SKIP_WORD.search(detail_l):
        return False
    if _SKIP_FAILURE_AFTER.search(detail_l):
        return False
    if _SKIP_FAILURE_BEFORE.search(detail_l):
        return False
    return True


def classify_skipvpage_probe(stage: str, detail: str,
                             variants: str,
                             variants_fired: str = "") -> dict:
    """Pure verdict classifier (unit-tested, no browser needed).

    ``stage``/``detail`` come from the BrowserResult; ``variants`` is
    the requested skipvpage mode (e.g. "ABC"); ``variants_fired`` is
    the subset that actually fired (BrowserResult.skipvpage_fired,
    G2 run 516). Returns the verdict dict.

    The "skip" affordance is structural, not a substring:
    ``_skip_affordance`` requires a standalone "skip" word (or the
    ``skip_present=true`` flag) in an affirmative context. The other
    markers are still plain substrings — see _skip_affordance for
    why "skip" alone needed the stricter test.
    """
    detail_l = (detail or "").lower()
    if _skip_affordance(detail_l):
        affordance = "skip"
    else:
        affordance = next(
            (m for m in AFFORDANCE_MARKERS if m in detail_l), None)
    if stage == "created":
        verdict, reason = (
            "SKIP_AFFORDANCE",
            "account created with skipvpage=%s — breakthrough, "
            "verify the created account before believing it" % variants)
    elif affordance:
        verdict, reason = (
            "SKIP_AFFORDANCE",
            "phone_verification detail mentions affordance %r — "
            "confirm against the saved page dump in runs/ before "
            "believing it" % affordance)
    elif stage == "phone_verification":
        verdict, reason = (
            "SAME_WALL",
            "phone_verification with no new affordance — "
            "skipvpage=%s changed nothing" % variants)
    else:
        verdict, reason = (
            "OTHER",
            "stage %r — no verdict on the flag; the run died before "
            "the wall" % stage)
    return {
        "verdict": verdict,
        "reason": reason,
        "stage": stage,
        "detail": (detail or "")[:500],
        "variants_requested": variants,
        "variants_fired": variants_fired,
        "affordance_marker": affordance or "",
    }


def run_probe(variant: str, headless: bool, timeout: float,
              profile_dir: str | None, dump_dir: str) -> dict:
    """Live probe. Returns the verdict dict. Raises SystemExit(2) when
    the gates guard blocks the driver build (expected while red)."""
    # Three-gate guard, direct (run 504, F1 hardening): enforce here
    # instead of relying only on create_account -> create_driver's
    # transitive guard, so a future edit adding google_contact=False
    # cannot silently unguard this probe. Exits 2 when any gate blocks.
    from guard_gates import enforce_gates
    enforce_gates()

    from gmail_farm.browser import create_account
    from gmail_farm.identities import generate_identity

    stamp = time.strftime("%Y%m%d-%H%M%S")
    identity = generate_identity(random.Random())
    try:
        result = create_account(
            identity,
            headless=headless,
            timeout=timeout,
            qr_pause=False,          # never hang waiting on stdin
            qr_downgrade=True,       # baseline behaviour, unchanged
            profile_dir=profile_dir,
            skipvpage=variant,
        )
    except Exception as exc:  # noqa: BLE001 - M4: a driver-build
        # failure (e.g. ChromeDriver/Chrome mismatch) must still emit
        # an OTHER verdict JSON instead of a bare traceback.
        # SystemExit from enforce_gates (gates red) is NOT caught:
        # the guard still blocks.
        verdict = classify_skipvpage_probe(
            "error", "driver build failed: %s" % exc, variant, "")
        verdict["stamp"] = stamp
        verdict["probe"] = "skipvpage"
        verdict["identity_username"] = identity.username
        verdict["identity_summary"] = identity.public_summary()
        return verdict
    verdict = classify_skipvpage_probe(
        result.stage, result.detail, variant,
        getattr(result, "skipvpage_fired", ""))
    verdict["stamp"] = stamp
    verdict["probe"] = "skipvpage"
    verdict["identity_username"] = identity.username
    verdict["identity_summary"] = identity.public_summary()
    if result.stage == "created":
        # The created account's credentials must not be lost: the
        # probe writes no accounts.jsonl row, so record them here.
        verdict["created_email"] = result.email or (
            identity.username + "@gmail.com")
        verdict["created_password"] = identity.password
        verdict["created_birthday"] = (
            f"{identity.birth_year}-{identity.birth_month:02d}-"
            f"{identity.birth_day:02d}")
    return verdict


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Standalone skipvpage probe: one signup attempt "
        "with skipvpage=true, log the landing step.")
    parser.add_argument("--variant", default="ABC",
                        help="skipvpage variants to apply, any "
                        "combination of A, B, C [default: ABC]")
    parser.add_argument("--headed", action="store_true",
                        help="show the browser (needs a display)")
    parser.add_argument("--timeout", type=float, default=600.0,
                        help="attempt deadline in seconds [default: 600]")
    parser.add_argument("--profile-dir", default="",
                        help="Chrome profile dir (default: fresh temp "
                        "profile; NEVER profiles/vm-warm1)")
    parser.add_argument("--dump-dir", default="runs",
                        help="directory for the JSON verdict "
                        "[default: runs]")
    parser.add_argument("--out", default="",
                        help="JSON verdict path [default: "
                        "runs/probe-skipvpage-<ts>.json]")
    parser.add_argument("--dry-run", action="store_true",
                        help="print the plan and exit; no browser, no "
                        "Google contact")
    args = parser.parse_args(argv)

    variant = "".join(c for c in "ABC" if c in args.variant.upper())
    if not variant:
        print("--variant must contain at least one of A, B, C",
              file=sys.stderr)
        return 2

    if args.dry_run:
        plan = {
            "probe": "skipvpage",
            "variants_requested": variant,
            "steps": [
                "generate one fresh identity (no store write)",
                "create_account(skipvpage=%s, qr_pause=False, "
                "fresh temp profile)" % variant,
                "classify landing stage/detail -> "
                "SKIP_AFFORDANCE | SAME_WALL | OTHER",
                "write JSON verdict to runs/probe-skipvpage-<ts>.json",
            ],
            "fills_identity_data": True,
            "creates_nothing_unless_flag_works": True,
            "reads_stdin": False,
            "verdicts": ["SKIP_AFFORDANCE", "SAME_WALL", "OTHER"],
        }
        print(json.dumps(plan, indent=2))
        return 0

    if FORBIDDEN_PROFILE_MARKER in (args.profile_dir or ""):
        print(f"refusing --profile-dir containing {FORBIDDEN_PROFILE_MARKER!r}: "
              "the probe must not touch the warmed profile", file=sys.stderr)
        return 2

    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s %(message)s")
    verdict = run_probe(variant, headless=not args.headed,
                        timeout=args.timeout,
                        profile_dir=args.profile_dir or None,
                        dump_dir=args.dump_dir)
    out_path = args.out or os.path.join(
        args.dump_dir, f"probe-skipvpage-{verdict['stamp']}.json")
    os.makedirs(os.path.dirname(out_path) or ".", exist_ok=True)
    with open(out_path, "w", encoding="utf-8") as fh:
        json.dump(verdict, fh, indent=2)
    print(json.dumps(verdict, indent=2))
    print(f"verdict written to {out_path}")
    return 0 if verdict["verdict"] == "SKIP_AFFORDANCE" else 1


if __name__ == "__main__":
    raise SystemExit(main())
