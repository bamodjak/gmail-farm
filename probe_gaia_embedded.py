#!/usr/bin/env python3
"""Step-0 probe for the Gaia embedded/setup/windows entry point
(helper-entrypoints-20261211-1919.md candidate #1, Dec 11 2026).

Loads Chrome's native first-run / profile sign-in surface,
``https://accounts.google.com/embedded/setup/windows`` (Chromium
source: google_apis/gaia/gaia_urls.cc, ``kEmbeddedSetupWindowsUrlSuffix``),
in a plain Selenium tab, follows the in-session "Create account" ->
"For my personal use" path, and records whether the signup form is
reached and what it looks like.

This is a PROBE, not an account attempt: it enters NO identity data
(no name, birthday, username, password) and creates NOTHING. It only
answers the step-0 question: does the embedded URL render a usable
sign-in page in a plain tab at all, and does its "Create account"
link reach the signup form?

Why this surface is different from every web attempt so far: the URL
is what Chrome's own inline-login WebUI (chrome://chrome-signin/,
chrome/browser/resources/inline_login/inline_login_app.ts) loads
inside its WebView for the native Windows first-run / profile
sign-in dialog — a Chrome-native client context, no web referrer
chain. The backend is still Gaia signup, so the risk decision is
likely the same; the bet is on the signal mix, not a bypass.

Variants (one per run, --variant):
- A (default): bare URL. The real client passes AuthParams
  (authMode/flow/access_point/reason/hl) via the chrome-signin
  WebUI host; the bare URL is the cheapest first question.
- B: ``?flow=embedded_promo`` — the known Gaia flow param
  (signin_promo.h Flow::EMBEDDED_PROMO; GetChromeSyncURLForDice
  appends flow=embedded_promo to the DICE URL). A guess for this
  endpoint, not a documented param of it.
- C: ``?ssp=1`` — Gaia propagates ssp to all URLs in the flow
  (gaia_urls.cc comment on kSigninChromeSyncDice).

Verdicts (``classify_gaia_embedded_probe``, pure, unit-testable):
- ``ROUTE_OK`` — embedded URL loaded, "Create account" clicked,
  signup form reached (``webcreateaccount`` in the URL, the
  ``/lifecycle/flows/signup`` route, or a ``firstName`` field).
  The route works; a live attempt (``gmail_farm.py --entry-point
  gaia-embedded`` with the warmed profile) is the next step.
- ``ROUTE_BROKEN`` — the URL did not load, "Create account" was
  not found, or the form was never reached. Do not spend a live
  attempt on it.
- ``EMBEDDED_ONLY`` — the page loaded but is an embedded-only
  surface in a plain tab: no Create-account link, no identifier
  field, and an embedded-context marker (``chrome-signin`` in the
  page) or a near-empty page. The surface exists but needs the
  native ``chrome://chrome-signin/`` WebUI host — probe that
  variant (DICE-variant-B pattern) instead of a plain tab.
- ``REDIRECTED_PLAIN`` — the embedded URL redirected away from
  ``embedded/setup/windows`` into the standard web sign-in/signup
  before any click. The surface degrades to the plain web flow:
  a live attempt from here would test nothing new.
- Driver-build failure emits a ``ROUTE_BROKEN`` verdict JSON with
  ``driver_error`` (M4 pattern from the other probes), never a
  bare traceback.

``AFFORDANCE`` is recorded separately, never as the verdict:
whether a "Don't have an email address" link or any Skip /
recovery text was observed. The full wall verdict (same form +
identical QR wall vs a skip) needs a live attempt and is OUT of
scope here.

Gates: the live path builds its driver through
``gmail_farm.browser.create_driver`` with the default
``google_contact=True``, so the three-gate guard (Dec 5 boundary,
HOLD) blocks it while red — exactly as a live attempt is blocked.
``--dry-run`` prints the plan and exits without a driver.
No branded Chrome is needed (unlike DICE variant B): the
embedded URL is a plain Gaia web URL, and chrome-for-testing
serves it as well as branded Chrome would.

Usage (from the repo root, only after gates lift):
    GMAIL_FARM_CHROME_BIN=/home/hatch/.cache/chrome-for-testing/chrome-linux64/chrome \\
        .venv/bin/python probe_gaia_embedded.py [--variant A] [--headed]
    .venv/bin/python probe_gaia_embedded.py --dry-run   # no browser, no Google contact
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import time
from urllib.parse import parse_qs, urlparse

GAIA_EMBEDDED_BASE = "https://accounts.google.com/embedded/setup/windows"
VARIANTS = {
    "A": GAIA_EMBEDDED_BASE,
    "B": GAIA_EMBEDDED_BASE + "?flow=embedded_promo",
    "C": GAIA_EMBEDDED_BASE + "?ssp=1",
}
# Never run the probe against the warmed profile: a probe must not
# contaminate profiles/vm-warm1 (the twice-warmed profile is the
# trust asset; the warmed-profile embedded run is a later live run
# via gmail_farm.py --entry-point gaia-embedded --profile-dir
# profiles/vm-warm1).
FORBIDDEN_PROFILE_MARKER = "vm-warm1"


def embedded_url(variant: str) -> str:
    """Probe URL for variant A/B/C (KeyError on an unknown variant)."""
    return VARIANTS[variant]


def classify_gaia_embedded_probe(observations: dict) -> dict:
    """Pure verdict classifier (unit-tested, no browser needed).

    ``observations`` keys: ``loaded`` (bool), ``landed_url`` (str),
    ``embedded_context`` (bool: landed URL still under
    ``embedded/setup/windows``), ``embedded_only`` (bool),
    ``entered`` (bool), ``form_reached`` (bool),
    ``affordances`` (list of str), ``form_url`` (str),
    ``new_window`` (bool). Returns the verdict dict.
    """
    affordances = observations.get("affordances") or []
    if not observations.get("loaded"):
        verdict, reason = "ROUTE_BROKEN", "embedded URL did not load"
    elif observations.get("embedded_only"):
        verdict, reason = (
            "EMBEDDED_ONLY",
            "page loaded but is an embedded-only surface in a plain "
            "tab (no Create-account link / identifier field, "
            "embedded-context marker present) — needs the native "
            "chrome://chrome-signin/ WebUI host, not a plain tab",
        )
    elif not observations.get("embedded_context"):
        verdict, reason = (
            "REDIRECTED_PLAIN",
            "embedded URL redirected into the standard web flow "
            "before any click — a live attempt here would test "
            "nothing new",
        )
    elif not observations.get("entered"):
        verdict, reason = (
            "ROUTE_BROKEN",
            "embedded page loaded but 'Create account' / 'For my "
            "personal use' not found (no route to the signup form)",
        )
    elif not observations.get("form_reached"):
        verdict, reason = (
            "ROUTE_BROKEN",
            "clicks succeeded but the signup form was never reached",
        )
    else:
        verdict = "ROUTE_OK"
        reason = "embedded route reached the signup form"
        if affordances:
            reason += "; affordance observed: " + ", ".join(affordances)
        else:
            reason += "; no skip/recovery affordance observed"
    out = {
        "verdict": verdict,
        "reason": reason,
        "form_url": observations.get("form_url") or "",
        "landed_url": observations.get("landed_url") or "",
        "embedded_context": bool(observations.get("embedded_context")),
        "new_window": bool(observations.get("new_window")),
        "affordances": affordances,
    }
    params = parse_qs(urlparse(out["form_url"]).query) if out["form_url"] else {}
    out["form_params"] = {k: v[0] for k, v in params.items()}
    return out


def _page_markers(driver) -> dict:
    """Presence checks on the current page (no clicks)."""
    from gmail_farm.browser import _smart_find

    src = driver.page_source or ""
    url = driver.current_url or ""
    body_text = " ".join(src.split())
    return {
        "create_account": "Create account" in src,
        "for_personal_use": "For my personal use" in src,
        "dont_have_email": "Don't have an email address" in src,
        "skip_text": ("Skip" in src) or ("Not now" in src),
        "identifier_field": _smart_find(
            driver, [("id", "identifierId")], timeout=3) is not None,
        "first_name_field": _smart_find(
            driver, [("id", "firstName")], timeout=3) is not None,
        "webcreateaccount": "webcreateaccount" in url,
        "embedded_context": "embedded/setup/windows" in url,
        # Embedded-only marker: the page names its chrome-signin host
        # or is near-empty (no usable form in a plain tab).
        "embedded_only": (
            ("chrome-signin" in src)
            or len(body_text) < 200),
    }


def _form_reached(markers: dict, form_url: str) -> bool:
    """Signup form reached: webcreateaccount URL, firstName field, or
    the lifecycle signup route (run 386 §1a). Pure, unit-tested."""
    return bool(markers.get("webcreateaccount")
                or markers.get("first_name_field")
                or "/lifecycle/flows/signup" in (form_url or ""))


def _maybe_switch_to_new_window(driver, before: set) -> bool:
    """Embedded pages open some links in a new window (the inline-login
    Authenticator's newWindow event opens targetUrl in _blank). If a
    new window handle appeared, switch to it and report True."""
    try:
        after = set(driver.window_handles or [])
    except Exception:  # noqa: BLE001 - handles unreadable: no switch
        return False
    new = after - before
    if not new:
        return False
    try:
        driver.switch_to.window(sorted(new)[0])
        return True
    except Exception:  # noqa: BLE001 - switch failed: stay put
        return False


def run_probe(headless: bool, variant: str, profile_dir: str | None,
              dump_dir: str) -> dict:
    """Live probe. Returns the verdict dict. Raises SystemExit(2) when
    the gates guard blocks the driver build (expected while red)."""
    from gmail_farm.browser import (
        _click_text,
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
    url = embedded_url(variant)
    observations: dict = {
        "loaded": False, "landed_url": "", "embedded_context": False,
        "embedded_only": False, "entered": False, "form_reached": False,
        "affordances": [], "form_url": "", "new_window": False,
        "variant": variant, "probe_url": url, "stamp": stamp,
    }
    driver = None
    try:
        driver = create_driver(headless=headless, profile_dir=profile_dir)
        if not _load_page(driver, url, tries=3):
            return _finish(driver, observations, dump_dir, stamp)
        observations["loaded"] = True
        time.sleep(2)
        observations["landed_url"] = driver.current_url or ""
        markers = _page_markers(driver)
        observations["embedded_context"] = bool(
            markers["embedded_context"])
        if markers["dont_have_email"]:
            observations["affordances"].append("dont_have_email_link")
        if markers["skip_text"]:
            observations["affordances"].append("skip_or_not_now_text")
        # Embedded-only surface: no way forward in a plain tab, and
        # no identifier field either — record it, do not click blindly.
        if (not markers["create_account"]
                and not markers["identifier_field"]
                and markers["embedded_only"]):
            observations["embedded_only"] = True
            return _finish(driver, observations, dump_dir, stamp)
        if not markers["create_account"]:
            return _finish(driver, observations, dump_dir, stamp)
        before_handles = set(driver.window_handles or [])
        if not _click_text(driver, "Create account", timeout=8):
            return _finish(driver, observations, dump_dir, stamp)
        observations["new_window"] = _maybe_switch_to_new_window(
            driver, before_handles)
        time.sleep(2)
        # "For my personal use" chooser, if present (same as _enter_via).
        _click_text(driver, "For my personal use", timeout=5)
        time.sleep(2)
        markers = _page_markers(driver)
        observations["form_url"] = driver.current_url or ""
        if markers["dont_have_email"] and "dont_have_email_link" \
                not in observations["affordances"]:
            observations["affordances"].append("dont_have_email_link")
        if markers["skip_text"] and "skip_or_not_now_text" \
                not in observations["affordances"]:
            observations["affordances"].append("skip_or_not_now_text")
        observations["entered"] = True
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
    """Dump the landing HTML and classify. ``driver`` may be None
    (driver-build failure); the caller still closes it when set."""
    verdict = classify_gaia_embedded_probe(observations)
    verdict["stamp"] = stamp
    verdict["probe_url"] = observations.get("probe_url") or ""
    verdict["variant"] = observations.get("variant") or ""
    if driver is not None:
        try:
            os.makedirs(dump_dir, exist_ok=True)
            html_path = os.path.join(
                dump_dir, f"probe-gaia-embedded-{stamp}.html")
            with open(html_path, "w", encoding="utf-8") as fh:
                fh.write(driver.page_source or "")
            verdict["html_dump"] = html_path
            verdict["landed_url"] = driver.current_url or ""
        except Exception as exc:  # noqa: BLE001 - dump is best-effort
            verdict["html_dump_error"] = str(exc)
    return verdict


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Step-0 probe: does the Gaia embedded/setup/windows "
        "entry reach the signup form from a plain tab?")
    parser.add_argument("--variant", default="A", choices=["A", "B", "C"],
                        help="probe URL variant: A bare, B "
                        "flow=embedded_promo, C ssp=1 [default: A]")
    parser.add_argument("--headed", action="store_true",
                        help="show the browser (needs a display)")
    parser.add_argument("--profile-dir", default="",
                        help="Chrome profile dir (default: fresh temp "
                        "profile; NEVER profiles/vm-warm1)")
    parser.add_argument("--dump-dir", default="runs",
                        help="directory for the HTML dump [default: runs]")
    parser.add_argument("--out", default="",
                        help="JSON verdict path [default: "
                        "runs/probe-gaia-embedded-<ts>.json]")
    parser.add_argument("--dry-run", action="store_true",
                        help="print the plan and exit; no browser, no "
                        "Google contact")
    args = parser.parse_args(argv)

    if args.dry_run:
        plan = {
            "probe": "gaia embedded step-0",
            "variant": args.variant,
            "probe_url": embedded_url(args.variant),
            "variants": VARIANTS,
            "steps": [
                "build driver (create_driver, gates enforced, "
                "ChromeDriver pinned to installed Chrome)",
                "load embedded URL (fresh temp profile)",
                "record landed URL / embedded context / markers, "
                "dump HTML",
                "click 'Create account' -> 'For my personal use' "
                "(switch to a new window if one opens)",
                "record form URL params + affordances, classify",
            ],
            "fills_no_identity_data": True,
            "creates_nothing": True,
            "verdicts": ["ROUTE_OK", "ROUTE_BROKEN", "EMBEDDED_ONLY",
                         "REDIRECTED_PLAIN"],
        }
        print(json.dumps(plan, indent=2))
        return 0

    if FORBIDDEN_PROFILE_MARKER in (args.profile_dir or ""):
        print(f"refusing --profile-dir containing {FORBIDDEN_PROFILE_MARKER!r}: "
              "the probe must not touch the warmed profile", file=sys.stderr)
        return 2

    verdict = run_probe(headless=not args.headed, variant=args.variant,
                        profile_dir=args.profile_dir or None,
                        dump_dir=args.dump_dir)
    out_path = args.out or os.path.join(
        args.dump_dir, f"probe-gaia-embedded-{verdict['stamp']}.json")
    os.makedirs(os.path.dirname(out_path) or ".", exist_ok=True)
    with open(out_path, "w", encoding="utf-8") as fh:
        json.dump(verdict, fh, indent=2)
    print(json.dumps(verdict, indent=2))
    print(f"verdict written to {out_path}")
    return 0 if verdict["verdict"] == "ROUTE_OK" else 1


if __name__ == "__main__":
    raise SystemExit(main())
