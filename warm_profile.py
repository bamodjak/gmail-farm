#!/usr/bin/env python3
"""Standalone profile warmer for gmail-farm (v2).

Opens headless Chrome with the persistent profile and runs the
deep warm-up so the profile gains real history/cookies and ages
toward a trusted session. No account creation attempt — warm-up
only.

v2 vs v1 (run 404, Dec 10 2026; gaps from run-115 profile audit):
- v1 loaded the same 5 fixed queries by URL 35 times each, never
  clicked a result, never typed anything — the profile history
  reads as a script, not a person (run 115 §2, §6).
- v2 types queries into the search box (human keystrokes), clicks
  into 1-2 results per query and dwells on the destination page.
- v2 rotates queries from a 12-query pool, seeded per run, so no
  two runs repeat the same sequence.
- v2 re-adds YouTube (homepage only, bounded dwell) and Maps
  (one place search) — both were dropped from v1 for eating the
  300 s *attempt* timeout, but this script runs standalone, so
  that budget does not apply here.
- v2 scrolls gradually with pauses instead of one jump to 50%.
- v2 detects Google's /sorry/ "unusual traffic" page and backs
  off (60 s, skip to next phase) instead of hammering through
  it — v1 stored 30 sorry pages in vm-warm1 (run 115 §3).
- v2 loads News with hl=fr-FR&gl=FR, matching the profile's
  stored fr-FR prefs (run 115 §5); v1 loaded en-US/gl=US News.
- v2 runs a longer session (~8 min default, --duration) instead
  of v1's ~40-150 s; every step stays best-effort.

Usage:
    GMAIL_FARM_CHROME_BIN=/path/to/chrome .venv/bin/python warm_profile.py [profile_dir] [--duration 480] [--seed N] [--v1]

Default profile: profiles/vm-warm1 (the one run 4 warmed).
"""
import os
import random
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from gmail_farm.browser import close_driver, create_driver, warm_up_session

# Default profile. Do NOT read sys.argv[1] here (old bug, Dec 11
# 2026): `warm_profile.py --duration 480` set PROFILE to the flag
# string and main()'s flag-filtered args list was empty, so the
# warmer created a garbage "--duration=480" profile instead of
# warming vm-warm1. The positional profile is picked in main()
# from the flag-filtered argv.
PROFILE = os.path.join(
    os.path.dirname(os.path.abspath(__file__)), "profiles", "vm-warm1")

# Query pool: rotated per run (seeded). v1's fixed five are NOT in
# here — they already have 35 identical reloads each in vm-warm1.
QUERY_POOL = [
    "best cheap flights algeria",
    "how to make couscous",
    "meteo bousaada demain",
    "learn french online free",
    "cheap android phone 2026",
    "how to grow tomatoes at home",
    "algeria football news",
    "best laptop for students",
    "how to fix a leaking tap",
    "ramadan recipes easy",
    "train times algiers oran",
    "free online courses certificate",
]

# Locale-matched News URL (profile prefs are fr-FR; run 115 §5).
NEWS_URL = "https://news.google.com/home?hl=fr-FR&gl=FR&ceid=FR:fr"
MAPS_QUERY = "Biskra"
YOUTUBE_URL = "https://www.youtube.com"

DEFAULT_DURATION_S = 480
SORRY_BACKOFF_S = 60


def _sleep(rng, lo, hi):
    time.sleep(rng.uniform(lo, hi))


def _is_sorry_page(driver):
    """True when Google served its bot-traffic interstitial."""
    try:
        url = (driver.current_url or "").lower()
        if "/sorry/" in url:
            return True
    except Exception:  # noqa: BLE001 - best-effort probe
        pass
    try:
        title = (driver.title or "").lower()
        if "unusual traffic" in title:
            return True
    except Exception:  # noqa: BLE001 - best-effort probe
        pass
    return False


def _gradual_scroll(driver, rng, steps=None):
    """Scroll down in small steps with pauses, like reading."""
    steps = steps or rng.randint(3, 6)
    try:
        for i in range(1, steps + 1):
            driver.execute_script(
                "window.scrollTo(0, document.body.scrollHeight * %s);"
                % (i / steps,))
            _sleep(rng, 0.8, 2.0)
    except Exception:  # noqa: BLE001 - best-effort
        pass


def _typed_search(driver, rng, query):
    """Type a query into the Google search box and submit it.

    Returns True when the results page loaded, False otherwise.
    Falls back to a direct search-URL load when the box is not
    found (keeps the step best-effort).
    """
    from urllib.parse import quote_plus

    from selenium.webdriver.common.by import By
    from selenium.webdriver.common.keys import Keys

    try:
        driver.get("https://www.google.com")
        _sleep(rng, 1.5, 3.0)
        box = driver.find_element(By.NAME, "q")
        box.click()
        for ch in query:
            box.send_keys(ch)
            _sleep(rng, 0.03, 0.12)
        box.send_keys(Keys.RETURN)
        _sleep(rng, 3, 5)
        return not _is_sorry_page(driver)
    except Exception:  # noqa: BLE001 - fall back to URL load
        pass
    try:
        driver.get("https://www.google.com/search?q=" + quote_plus(query))
        _sleep(rng, 3, 5)
        return not _is_sorry_page(driver)
    except Exception:  # noqa: BLE001 - best-effort
        return False


def _click_result(driver, rng):
    """Click the first organic result and dwell on the page.

    Returns True when a result was clicked, False otherwise.
    """
    from selenium.webdriver.common.by import By

    try:
        links = driver.find_elements(By.CSS_SELECTOR, "div.g a")
        for link in links:
            try:
                href = (link.get_attribute("href") or "")
            except Exception:  # noqa: BLE001 - try next link
                continue
            if href.startswith("http") and "google.com" not in href:
                link.click()
                _sleep(rng, 20, 45)
                _gradual_scroll(driver, rng)
                return True
        return False
    except Exception:  # noqa: BLE001 - best-effort
        return False


def warm_up_session_v2(driver, duration_s=DEFAULT_DURATION_S, seed=None):
    """Warmer v2: typed, clicked-through, varied browsing.

    Phases, in order: (1) homepage + Wikipedia with gradual
    scroll; (2) 3-4 seeded queries, each typed, with a result
    click + dwell; (3) YouTube homepage, bounded dwell;
    (4) Maps place search; (5) locale-matched News. A sorry
    page at any point backs off 60 s and skips to the next
    phase. Total wall time is capped near ``duration_s`` by
    trimming the search phase; every step is best-effort.
    """
    rng = random.Random(seed)
    deadline = time.monotonic() + duration_s

    def _time_left():
        return deadline - time.monotonic()

    def _sorry_backoff(phase):
        print(f"warmer-v2: sorry page in {phase}, backing off "
              f"{SORRY_BACKOFF_S}s", flush=True)
        time.sleep(SORRY_BACKOFF_S)

    # Phase 1: neutral homepages.
    for site in ("https://www.google.com", "https://www.wikipedia.org"):
        try:
            driver.get(site)
            _sleep(rng, 2, 4)
            _gradual_scroll(driver, rng, steps=3)
        except Exception:  # noqa: BLE001 - best-effort
            pass
        if _is_sorry_page(driver):
            _sorry_backoff("phase 1")
            break

    # Phase 2: typed searches with result clicks (the core fix).
    queries = rng.sample(QUERY_POOL, k=min(4, len(QUERY_POOL)))
    for query in queries:
        if _time_left() < 90:
            break
        print(f"warmer-v2: searching {query!r}", flush=True)
        if not _typed_search(driver, rng, query):
            if _is_sorry_page(driver):
                _sorry_backoff("phase 2")
                break
            continue
        _gradual_scroll(driver, rng)
        _click_result(driver, rng)
        try:
            driver.get("https://www.google.com")
            _sleep(rng, 1, 2)
        except Exception:  # noqa: BLE001 - best-effort
            pass

    # Phase 3: YouTube homepage only (no video play — heavy
    # through a slow proxy; homepage still leaves real history).
    if _time_left() > 60:
        try:
            driver.get(YOUTUBE_URL)
            _sleep(rng, 15, 30)
            _gradual_scroll(driver, rng, steps=3)
        except Exception:  # noqa: BLE001 - best-effort
            pass
        if _is_sorry_page(driver):
            _sorry_backoff("phase 3")

    # Phase 4: Maps place search.
    if _time_left() > 45:
        try:
            from urllib.parse import quote_plus

            driver.get("https://www.google.com/maps/search/"
                       + quote_plus(MAPS_QUERY))
            _sleep(rng, 10, 20)
            _gradual_scroll(driver, rng, steps=3)
        except Exception:  # noqa: BLE001 - best-effort
            pass
        if _is_sorry_page(driver):
            _sorry_backoff("phase 4")

    # Phase 5: locale-matched News.
    if _time_left() > 20:
        try:
            driver.get(NEWS_URL)
            _sleep(rng, 8, 15)
            _gradual_scroll(driver, rng, steps=3)
        except Exception:  # noqa: BLE001 - best-effort
            pass


def main():
    # Three-gate guard, direct (helper 481, O1 hardening): enforce
    # here instead of relying only on create_driver's default
    # google_contact=True, so a future edit adding
    # google_contact=False cannot silently unguard this warmer.
    # Exits 2 when any gate blocks.
    from guard_gates import enforce_gates
    enforce_gates()
    args = [a for a in sys.argv[1:] if not a.startswith("--")]
    profile = args[0] if args else PROFILE
    use_v1 = "--v1" in sys.argv
    duration = DEFAULT_DURATION_S
    seed = None
    for a in sys.argv[1:]:
        if a.startswith("--duration="):
            try:
                duration = int(a.split("=", 1)[1])
            except ValueError:
                pass
        elif a.startswith("--seed="):
            try:
                seed = int(a.split("=", 1)[1])
            except ValueError:
                pass
    print(f"warming profile: {profile} "
          f"({'v1' if use_v1 else 'v2'})", flush=True)
    driver = create_driver(profile_dir=profile)
    try:
        if use_v1:
            warm_up_session(driver, deep=True)
        else:
            warm_up_session_v2(driver, duration_s=duration, seed=seed)
        print("warm-up done", flush=True)
    finally:
        close_driver(driver)


if __name__ == "__main__":
    main()
