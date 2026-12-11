#!/usr/bin/env python3
"""Step-0 probe for the BRANDED-Chrome DICE variant (Dec 10 2026).

Two DICE variants exist and must not be conflated:

* Variant P (plain-tab, already probed by ``probe_dice_link.py``):
  load ``https://accounts.google.com/signin/chrome/sync?ssp=1`` in a
  normal Selenium tab. It never carries the real DICE request headers
  (``X-Chrome-ID-Consistency-Request`` with Google's first-party
  Chrome OAuth ``client_id`` and a stable per-profile ``device_id``),
  because those are attached by branded Chrome's sign-in stack, not
  by a tab navigation — and chrome-for-testing carries no Google API
  keys / Chrome OAuth client id at all.
* Variant B (this probe): load the DICE WebUI page
  ``chrome://chrome-signin/`` in BRANDED Google Chrome. This is the
  only variant that can produce the real DICE context (run 214 §3):
  first-party Chrome OAuth client + stable device id + ``ssp=1``
  propagation into the signup URL. If variant B cannot even be
  staged (no branded Chrome, WebUI 404s, no DICE header observed),
  the DICE angle reduces to variant P, which is already specified.

This is a PROBE, not an account attempt: it enters NO identity data
(no name, birthday, username, password) and creates NOTHING. It only
answers the step-0 question for variant B: does the branded DICE
WebUI load, does it actually send the DICE request header, and does
its "Create account" link reach the signup form — and if so, on
which route (``webcreateaccount`` vs ``/lifecycle/flows/signup``)
and with ``ssp=1`` propagated or dropped?

Verdicts (``classify_dice_branded_probe``, pure, unit-testable):
- ``DICE-BRAND-OK`` — branded Chrome present, WebUI loaded, the
  DICE request header was OBSERVED on an accounts.google.com
  request, "Create account" was clicked and the signup form was
  reached. Variant B is runnable; the live attempt
  (``gmail_farm.py --entry-point dice`` with the branded binary) is
  the next step.
- ``BRAND-MISSING`` — no branded Google Chrome binary on the box.
  Precondition failure, not a DICE verdict. Install per run 214 §4
  step 0 (inside a gate-lift window only) and re-run.
- ``ROUTE-BROKEN`` — the WebUI did not load (404 / ERR_INVALID_URL
  / redirected to a plain v2/v3 identifier page) or "Create account"
  was not found / the form was never reached. Variant B is not
  runnable in this form; do NOT spend a live attempt on it.
- ``HEADER-ABSENT`` — the WebUI loaded and the form was reached,
  but NO DICE request header was observed on any Gaia request.
  The load degraded to the plain web flow (variant P in disguise):
  a live attempt from here would test nothing new. Kill variant B;
  variant P's verdict stands on its own.

``HEADER-ABSENT`` vs ``DICE-BRAND-OK`` is the whole point of this
probe: without the header observation, variant B is
indistinguishable from variant P and the run-391 F1 failure mode
(plain-tab load renders ordinary web sign-in) applies to it too.

Gates: the live path builds its driver through
``gmail_farm.browser.create_driver`` with the default
``google_contact=True``, so the three-gate guard (Dec 5 boundary,
HOLD) blocks it while red — exactly as a live attempt is blocked.
``--dry-run`` prints the plan and exits without a driver and without
any Google contact. The branded-binary ``--version`` check is a
LOCAL subprocess call (no network).

Usage (from the repo root, only after gates lift):
    GMAIL_FARM_CHROME_BIN=/usr/bin/google-chrome \\
        .venv/bin/python probe_dice_branded.py [--headed]
    .venv/bin/python probe_dice_branded.py --dry-run  # no browser, no Google contact
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import tempfile
import time
from urllib.parse import parse_qs, urlparse

DICE_WEBUI_URL = "chrome://chrome-signin/"
DICE_GAIA_URL = "https://accounts.google.com/signin/chrome/sync?ssp=1"
DICE_HEADER = "X-Chrome-ID-Consistency-Request"
# The header value itself is NEVER logged: it carries a stable
# per-profile device_id. Only its presence is recorded.
FORBIDDEN_PROFILE_MARKER = "vm-warm1"


def is_branded_chrome(binary_path: str) -> bool:
    """True when ``binary_path --version`` prints a branded
    ``Google Chrome <version>`` string. Local subprocess only.

    Chrome for Testing prints ``Google Chrome for Testing <version>``
    and is NOT branded (run 518: the old startswith check
    false-positived on it, so the probe would have staged variant B
    on the wrong binary)."""
    try:
        out = subprocess.run(
            [binary_path, "--version"],
            capture_output=True, text=True, timeout=30,
        ).stdout.strip()
    except Exception:  # noqa: BLE001 - any launch failure = not branded
        return False
    return (out.startswith("Google Chrome ")
            and not out.startswith("Google Chrome for Testing "))


def classify_dice_branded_probe(observations: dict) -> dict:
    """Pure verdict classifier (unit-tested, no browser needed).

    ``observations`` keys: ``branded`` (bool), ``loaded`` (bool),
    ``header_seen`` (bool), ``entered`` (bool), ``form_reached``
    (bool), ``form_url`` (str), ``redirect_target`` (str).
    """
    form_url = observations.get("form_url") or ""
    params = parse_qs(urlparse(form_url).query) if form_url else {}
    out = {
        "verdict": "",
        "reason": "",
        "form_url": form_url,
        "form_params": {k: v[0] for k, v in params.items()},
        "ssp_propagated": params.get("ssp") == ["1"],
        "route": (
            "lifecycle" if "/lifecycle/flows/signup" in form_url
            else "webcreateaccount" if "webcreateaccount" in form_url
            else "other" if form_url else ""
        ),
        "dice_header_seen": bool(observations.get("header_seen")),
        "redirect_target": observations.get("redirect_target") or "",
    }
    if not observations.get("branded"):
        out["verdict"] = "BRAND-MISSING"
        out["reason"] = ("no branded Google Chrome binary: variant B "
                         "cannot be staged (install per run 214 step 0, "
                         "inside a gate-lift window only)")
    elif not observations.get("loaded"):
        out["verdict"] = "ROUTE-BROKEN"
        out["reason"] = ("chrome://chrome-signin/ did not load as the "
                         "DICE WebUI (404 / ERR_INVALID_URL / redirect "
                         "to plain sign-in)")
    elif not observations.get("entered") or not observations.get("form_reached"):
        out["verdict"] = "ROUTE-BROKEN"
        out["reason"] = ("WebUI loaded but 'Create account' was not "
                         "found or the signup form was never reached")
    elif not observations.get("header_seen"):
        out["verdict"] = "HEADER-ABSENT"
        out["reason"] = ("form reached but NO DICE request header was "
                         "observed on any Gaia request: variant B "
                         "degraded to the plain web flow (variant P); "
                         "a live attempt here would test nothing new")
    else:
        out["verdict"] = "DICE-BRAND-OK"
        out["reason"] = ("branded DICE WebUI loaded, DICE request "
                         "header observed, signup form reached")
    return out


def _page_markers(driver) -> dict:
    """Presence checks on the current page (no clicks)."""
    from gmail_farm.browser import _smart_find

    src = driver.page_source or ""
    return {
        "create_account": "Create account" in src,
        "first_name_field": _smart_find(driver, [("id", "firstName")],
                                        timeout=3) is not None,
        "webcreateaccount": "webcreateaccount" in (driver.current_url or ""),
    }


def _dice_header_seen(driver, timeout: int = 10) -> bool:
    """Poll CDP network events for the DICE request header on any
    accounts.google.com request. Presence only — values are never
    read or logged (the header carries a stable device_id)."""
    try:
        driver.execute_cdp_cmd("Network.enable", {})
    except Exception:  # noqa: BLE001 - CDP unavailable: header unobservable
        return False
    end = time.time() + timeout
    while time.time() < end:
        try:
            events = driver.get_log("performance") or []
        except Exception:  # noqa: BLE001 - log source unavailable
            return False
        for entry in events:
            try:
                msg = json.loads(entry.get("message", "{}")).get("message", {})
            except Exception:  # noqa: BLE001 - skip malformed entries
                continue
            if msg.get("method") != "Network.requestWillBeSent":
                continue
            req = (msg.get("params") or {}).get("request") or {}
            url = req.get("url") or ""
            if "accounts.google.com" not in url:
                continue
            headers = req.get("headers") or {}
            if any(k.lower() == DICE_HEADER.lower() for k in headers):
                return True
        time.sleep(1)
    return False


def run_probe(headless: bool, binary_path: str, dump_dir: str) -> dict:
    """Live probe. Returns the verdict dict. Raises SystemExit(2) when
    the gates guard blocks the driver build (expected while red)."""
    from gmail_farm.browser import (
        _click_text,
        _load_page,
        close_driver,
        create_driver,
    )

    stamp = time.strftime("%Y%m%d-%H%M%S")
    observations: dict = {
        "branded": False, "loaded": False, "header_seen": False,
        "entered": False, "form_reached": False, "form_url": "",
        "redirect_target": "", "stamp": stamp,
    }
    # Step 0 — branded precondition (local only, no Google contact).
    observations["branded"] = is_branded_chrome(binary_path)
    if not observations["branded"]:
        return _finish(None, observations, dump_dir, stamp)
    # Fresh temp profile: the probe must never touch the warmed
    # profile, and a cross-build load could corrupt it (run 214 §5).
    profile_dir = tempfile.mkdtemp(prefix="dice-branded-probe-")
    # Three-gate guard, direct (helper 481, O1 hardening): enforce
    # here instead of relying only on create_driver's default
    # google_contact=True, so a future edit adding
    # google_contact=False cannot silently unguard this probe.
    # Exits 2 when any gate blocks. Placed after the local
    # branded-Chrome check above (no Google contact) on purpose.
    from guard_gates import enforce_gates
    enforce_gates()
    driver = None
    try:
        # enable_performance_log=True (run 518): without it
        # _dice_header_seen can never observe a request header —
        # get_log("performance") is empty unless Chrome starts with
        # performance logging enabled.
        driver = create_driver(headless=headless, profile_dir=profile_dir,
                               enable_performance_log=True)
        # Step 1 — dry load the DICE WebUI.
        if not _load_page(driver, DICE_WEBUI_URL, tries=3):
            return _finish(driver, observations, dump_dir, stamp)
        time.sleep(3)
        current = driver.current_url or ""
        if current.startswith("chrome://chrome-signin"):
            observations["loaded"] = True
        elif "accounts.google.com" in current:
            # WebUI redirected into Gaia: record the target; the
            # DICE context may still be intact if it is the sync URL.
            observations["redirect_target"] = current
            observations["loaded"] = "signin/chrome/sync" in current
        else:
            observations["redirect_target"] = current
            return _finish(driver, observations, dump_dir, stamp)
        # Step 2 — header observation (the discriminating measurement).
        # The WebUI load itself issues Gaia requests; poll for them.
        observations["header_seen"] = _dice_header_seen(driver, timeout=10)
        # Step 3 — one click on "Create account", record ONLY the URL.
        markers = _page_markers(driver)
        if not markers["create_account"]:
            return _finish(driver, observations, dump_dir, stamp)
        if not _click_text(driver, "Create account", timeout=8):
            return _finish(driver, observations, dump_dir, stamp)
        observations["entered"] = True
        time.sleep(2)
        # "For my personal use" chooser, if present (same as _enter_via).
        _click_text(driver, "For my personal use", timeout=5)
        time.sleep(2)
        markers = _page_markers(driver)
        observations["form_url"] = driver.current_url or ""
        observations["form_reached"] = bool(
            markers["webcreateaccount"] or markers["first_name_field"]
            or "/lifecycle/flows/signup" in observations["form_url"])
        # The click may have issued further Gaia requests; re-poll once
        # so a header that only appears on the signup navigation is caught.
        if not observations["header_seen"]:
            observations["header_seen"] = _dice_header_seen(driver, timeout=5)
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
    (BRAND-MISSING) or mid-flow; the caller still closes it."""
    verdict = classify_dice_branded_probe(observations)
    verdict["stamp"] = stamp
    verdict["dice_webui_url"] = DICE_WEBUI_URL
    verdict["dice_gaia_url"] = DICE_GAIA_URL
    if driver is not None:
        try:
            os.makedirs(dump_dir, exist_ok=True)
            html_path = os.path.join(
                dump_dir, f"probe-dice-branded-{stamp}.html")
            with open(html_path, "w", encoding="utf-8") as fh:
                fh.write(driver.page_source or "")
            verdict["html_dump"] = html_path
            verdict["landed_url"] = driver.current_url or ""
        except Exception as exc:  # noqa: BLE001 - dump is best-effort
            verdict["html_dump_error"] = str(exc)
    return verdict


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Step-0 probe: branded-Chrome DICE WebUI variant")
    parser.add_argument("--headed", action="store_true",
                        help="show the browser (needs a display)")
    parser.add_argument("--dump-dir", default="runs",
                        help="directory for the HTML dump [default: runs]")
    parser.add_argument("--out", default="",
                        help="JSON verdict path [default: "
                        "runs/probe-dice-branded-<ts>.json]")
    parser.add_argument("--dry-run", action="store_true",
                        help="print the plan and exit; no browser, no "
                        "Google contact")
    args = parser.parse_args(argv)

    binary_path = (os.environ.get("GMAIL_FARM_CHROME_BIN") or "").strip()
    if args.dry_run:
        plan = {
            "probe": "dice branded step-0 (variant B)",
            "dice_webui_url": DICE_WEBUI_URL,
            "dice_gaia_url": DICE_GAIA_URL,
            "steps": [
                "step 0: local --version check for branded Chrome "
                "(no network)",
                "build driver via create_driver (gates enforced) with "
                "a FRESH temp profile (never profiles/vm-warm1)",
                "step 1: load chrome://chrome-signin/, record URL/title",
                "step 2: CDP Network poll for the DICE request header "
                "on accounts.google.com (presence only, values never "
                "logged)",
                "step 3: click 'Create account' (+ 'For my personal "
                "use'), record the signup URL verbatim: route "
                "(webcreateaccount vs lifecycle) + ssp=1 propagation",
                "classify: DICE-BRAND-OK / BRAND-MISSING / "
                "ROUTE-BROKEN / HEADER-ABSENT",
            ],
            "fills_no_identity_data": True,
            "creates_nothing": True,
            "binary_path_from_env": binary_path or "(unset)",
            "verdicts": ["DICE-BRAND-OK", "BRAND-MISSING",
                         "ROUTE-BROKEN", "HEADER-ABSENT"],
        }
        print(json.dumps(plan, indent=2))
        return 0

    if not binary_path:
        print("GMAIL_FARM_CHROME_BIN is unset: variant B needs the "
              "branded Chrome binary path", file=sys.stderr)
        return 2
    if FORBIDDEN_PROFILE_MARKER in binary_path:
        print("refusing a binary path containing "
              f"{FORBIDDEN_PROFILE_MARKER!r}", file=sys.stderr)
        return 2

    verdict = run_probe(headless=not args.headed,
                        binary_path=binary_path, dump_dir=args.dump_dir)
    out_path = args.out or os.path.join(
        args.dump_dir, f"probe-dice-branded-{verdict['stamp']}.json")
    os.makedirs(os.path.dirname(out_path) or ".", exist_ok=True)
    with open(out_path, "w", encoding="utf-8") as fh:
        json.dump(verdict, fh, indent=2)
    print(json.dumps(verdict, indent=2))
    print(f"verdict written to {out_path}")
    return 0 if verdict["verdict"] == "DICE-BRAND-OK" else 1


if __name__ == "__main__":
    raise SystemExit(main())
