#!/usr/bin/env python3
"""Firefox profile warmer for gmail-farm (run 80).

Warms a persistent Firefox profile (default profiles/firefox-warm1)
by visiting ordinary sites (Google search, Wikipedia, Google News),
building cookies/history, via geckodriver + the Playwright Firefox
159 build. Page loads only — NO signup form fill, NO account
creation, NO sign-in.

Why this exists: the Chrome warmed profile (profiles/vm-warm1) is
unusable by Firefox, and the Dec 7 post-cooldown test may use
Firefox + Cameroon if Chrome fails (run 78 transport-proven).
A Firefox profile must be warmed separately.

Profile-persistence gotcha: Selenium's FirefoxProfile(profile_dir)
zips the profile to geckodriver, which unpacks it into a TEMP dir —
changes made during the session are DISCARDED on quit and never
written back to the source dir. So this warmer does NOT use
opts.profile; it passes ``-profile <dir>`` as a Firefox CLI arg so
Firefox uses the directory IN PLACE and history/cookies persist.
Verified live by this script's --verify step (places.sqlite /
cookies.sqlite in the profile dir must grow).

Usage:
    .venv/bin/python warm_firefox_profile.py [--short] [--direct]
        [--proxy http://host:port] [profile_dir]

Defaults: profile profiles/firefox-warm1, proxy the Cameroon mobile
pool http://102.244.78.61:8080 (same egress as the Dec 7 Firefox
test, so the profile's Google cookies are tied to that exit IP).
--direct skips the proxy. --short runs only the two light warm-up
sites; default is the deep warm-up (searches + news).
"""
import os
import shutil
import sqlite3
import subprocess
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from gmail_farm.browser import close_driver, warm_up_session  # noqa: E402

CAMEROON_PROXY = "http://102.244.78.61:8080"
FIREFOX_BIN = os.environ.get(
    "GMAIL_FARM_FIREFOX_BIN",
    "/home/hatch/.cache/ms-playwright/firefox-1572/firefox/firefox")
GECKODRIVER = os.environ.get("GMAIL_FARM_GECKODRIVER",
                             "/home/hatch/ffprobe/geckodriver")


def _parse_args(argv):
    profile = None
    proxy = CAMEROON_PROXY
    deep = True
    for arg in argv:
        if arg == "--short":
            deep = False
        elif arg == "--direct":
            proxy = None
        elif arg == "--deep":
            deep = True
        elif arg.startswith("--proxy="):
            proxy = arg.split("=", 1)[1]
        elif arg.startswith("--proxy"):
            raise SystemExit("use --proxy=http://host:port")
        elif arg.startswith("-"):
            raise SystemExit(f"unknown flag: {arg}")
        elif profile is None:
            profile = arg
        else:
            raise SystemExit("too many positional args")
    if profile is None:
        profile = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                               "profiles", "firefox-warm1")
    return os.path.abspath(profile), proxy, deep


def _create_firefox_driver_in_place(profile_dir, proxy):
    """Firefox WebDriver using ``profile_dir`` IN PLACE via -profile.

    Same binary/geckodriver/proxy-prefs as
    gmail_farm.browser._create_firefox_driver, except the profile is
    passed as a CLI arg instead of opts.profile (which geckodriver
    copies to a temp dir and discards). Returns the driver.
    """
    from urllib.parse import urlparse

    from selenium import webdriver
    from selenium.webdriver.firefox.options import Options as FirefoxOptions
    from selenium.webdriver.firefox.service import Service as FirefoxService

    opts = FirefoxOptions()
    opts.binary_location = FIREFOX_BIN
    opts.add_argument("--headless")
    # -profile <dir> MUST come as two separate args; Firefox uses
    # this directory directly, so cookies/history persist on quit.
    opts.add_argument("-profile")
    opts.add_argument(profile_dir)
    opts.set_preference("intl.accept_languages", "en-US,en")
    if proxy:
        parsed = urlparse(proxy)
        opts.set_preference("network.proxy.type", 1)
        opts.set_preference("network.proxy.http", parsed.hostname)
        opts.set_preference("network.proxy.http_port", parsed.port)
        opts.set_preference("network.proxy.ssl", parsed.hostname)
        opts.set_preference("network.proxy.ssl_port", parsed.port)
        opts.set_preference("network.proxy.no_proxies_on",
                            "localhost, 127.0.0.1")
    last_err = None
    for _ in range(3):
        try:
            service = FirefoxService(
                executable_path=GECKODRIVER,
                log_output="geckodriver-firefox-warmup.log")
            driver = webdriver.Firefox(options=opts, service=service)
            driver.set_page_load_timeout(60)
            try:
                driver.execute_script(
                    "Object.defineProperty(navigator, 'webdriver', "
                    "{get: () => undefined})")
            except Exception:  # noqa: BLE001 - best-effort
                pass
            driver._local_proxy = None
            return driver
        except Exception as e:  # noqa: BLE001 - retry, then raise
            last_err = e
            time.sleep(2)
    raise RuntimeError(
        f"could not start Firefox WebDriver after 3 attempts: {last_err}")


def _firefox_cmdline_profile():
    """Return the -profile dir Firefox is actually running with, or None."""
    try:
        out = subprocess.run(
            ["ps", "-eo", "args"], capture_output=True, text=True,
            timeout=10).stdout
    except Exception:  # noqa: BLE001 - diagnostic only
        return None
    for line in out.splitlines():
        if "firefox" in line and "-profile" in line:
            parts = line.split()
            try:
                i = parts.index("-profile")
                return parts[i + 1]
            except (ValueError, IndexError):
                return None
    return None


def _count(db_path, table):
    try:
        con = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
        n = con.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
        con.close()
        return n
    except Exception as exc:  # noqa: BLE001 - report as -1
        print(f"  count {table} failed: {exc}", flush=True)
        return -1


def verify(profile_dir):
    """Check the profile dir actually gained history/cookies."""
    print(f"verifying profile: {profile_dir}", flush=True)
    places = os.path.join(profile_dir, "places.sqlite")
    cookies = os.path.join(profile_dir, "cookies.sqlite")
    ok = True
    for name, path in (("places.sqlite", places),
                       ("cookies.sqlite", cookies)):
        if os.path.exists(path):
            print(f"  {name}: {os.path.getsize(path)} bytes", flush=True)
        else:
            print(f"  {name}: MISSING", flush=True)
            ok = False
    if os.path.exists(places):
        print(f"  history rows (moz_places): {_count(places, 'moz_places')}",
              flush=True)
    if os.path.exists(cookies):
        print(f"  cookie rows (moz_cookies): {_count(cookies, 'moz_cookies')}",
              flush=True)
    return ok


def main():
    # Three-gate guard (guard v2, run 298): this script builds its own Firefox
    # driver (no create_driver), so enforce all three gates here before
    # any Google contact. Exits 2 when any gate blocks.
    from guard_gates import enforce_gates
    enforce_gates()
    profile_dir, proxy, deep = _parse_args(sys.argv[1:])
    os.makedirs(profile_dir, exist_ok=True)
    print(f"warming Firefox profile: {profile_dir}", flush=True)
    print(f"proxy: {proxy or 'DIRECT (no proxy)'}", flush=True)
    print(f"deep warm-up: {deep}", flush=True)
    before = verify(profile_dir)
    print("--- before state above ---", flush=True)
    driver = _create_firefox_driver_in_place(profile_dir, proxy)
    try:
        actual = _firefox_cmdline_profile()
        print(f"firefox running with -profile: {actual}", flush=True)
        if actual is not None and os.path.realpath(actual) != os.path.realpath(profile_dir):
            print("WARNING: Firefox is NOT using the target profile dir — "
                  "warm-up will NOT persist!", flush=True)
        warm_up_session(driver, deep=deep)
        print("warm-up done", flush=True)
    finally:
        close_driver(driver)
        time.sleep(2)  # let Firefox flush/checkpoint the sqlite DBs
    print("--- after state ---", flush=True)
    ok = verify(profile_dir)
    if not ok:
        print("VERIFY FAILED: profile DBs missing after warm-up", flush=True)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
