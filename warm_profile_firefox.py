#!/usr/bin/env python3
"""Standalone Firefox profile warmer for gmail-farm (run 87).

Opens headless Firefox (Playwright build + geckodriver) with the
persistent profile profiles/firefox-warm1 and runs the deep
warm-up (Google searches + News via warm_up_session, plus
best-effort YouTube / Maps visits) so the profile gains real
history/cookies. No account creation attempt — warm-up only.

Why a separate script instead of extending warm_profile.py:
warm_profile.py is Chrome-only (create_driver default engine) and
warm_up_session itself is engine-agnostic (only driver.get /
sleep / execute_script scrollTo — no CDP), so the Firefox path
only needs create_driver(engine="firefox").

Usage:
    .venv/bin/python warm_profile_firefox.py [profile_dir]

Default profile: profiles/firefox-warm1.
"""
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from gmail_farm.browser import close_driver, create_driver, warm_up_session

PROFILE = sys.argv[1] if len(sys.argv) > 1 else os.path.join(
    os.path.dirname(os.path.abspath(__file__)), "profiles", "firefox-warm1")

# YouTube/Maps were dropped from the Chrome deep warm-up (browser.py:
# heavy, time out through a slow proxy). Retried here best-effort
# with short dwells — a failed visit never aborts the warm-up.
EXTRA_SITES = [
    ("https://www.youtube.com", 8),
    ("https://maps.google.com", 5),
]


def main():
    # Three-gate guard, direct (helper 481, O1 hardening): enforce
    # here instead of relying only on create_driver's default
    # google_contact=True, so a future edit adding
    # google_contact=False cannot silently unguard this warmer.
    # Exits 2 when any gate blocks.
    from guard_gates import enforce_gates
    enforce_gates()
    print(f"warming Firefox profile: {PROFILE}", flush=True)
    driver = create_driver(engine="firefox", profile_dir=PROFILE)
    try:
        warm_up_session(driver, deep=True)
        for url, dwell in EXTRA_SITES:
            try:
                print(f"extra warm-up: {url}", flush=True)
                driver.get(url)
                time.sleep(dwell)
            except Exception as exc:  # noqa: BLE001 - best-effort
                print(f"extra warm-up {url} failed (ignored): {exc}",
                      flush=True)
        print("warm-up done", flush=True)
    finally:
        close_driver(driver)


if __name__ == "__main__":
    main()
