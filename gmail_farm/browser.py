"""Browser route for Gmail signup (Selenium + Chrome).

Plain HTTP is blocked at Google's BotGuard attestation (see
RPC-REVERSE-2026-11-22.md), so this module drives the real signup
page in a Chrome browser with anti-detection measures. The approach
follows the one proven by the gmail-account-creator project
(github.com/vichhka-git/gmail-account-creator); this module is an
independent implementation — no code from it is imported, copied,
or run.

What it does, per attempt:
  1. Launch Chrome with anti-detection flags + a fresh random identity
     (random Chrome user-agent with a MATCHED window size, so the
     viewport never contradicts the UA's OS).
  2. Warm up the session on neutral sites (Google, Wikipedia, BBC)
     before touching any signup URL.
  3. Fill the signup form with human-like typing (random per-keystroke
     delays) and human-like clicks (ActionChains with pauses).
  4. Phone verification: first try to SKIP it (Skip / Not now).
     If Google requires a number and the caller supplied one
     (``phone``, the user's OWN number), fill it, submit, and ask
     the user for the SMS code they received (``code_prompt``) —
     the tool never pays for a number and never uses a third-party
     SMS service. If no number was supplied and the skip fails,
     the attempt is ABANDONED as stage "phone_verification".
     Google sometimes demands a QR-code scan on a real phone
     instead (crossflow verification). When that QR wall appears
     and ``qr_pause`` is on (the default for browser mode), the
     attempt PAUSES: the QR code is saved to a file the user can
     open, the console tells them to scan it with their phone and
     press Enter when done, and the flow resumes and continues to
     completion. With ``qr_pause`` off, the QR wall is abandoned
     as stage "phone_verification" like before.
  5. Verify creation by checking the page after the phone step
     (account home / welcome), not by assuming the skip worked.

Requirements (only for this module; the HTTP path does not need them):
  - Google Chrome installed.
  - selenium + webdriver-manager (pip install -r requirements.txt).

Selenium is imported LAZILY inside the functions, so importing this
module (and the rest of gmail-farm) works fine without Selenium
installed — only create_account() raises a clear error when it is
missing.
"""

from __future__ import annotations

import logging
import random
import time
from dataclasses import dataclass

from .existing_email import CodeReadError
from .identities import Identity

_log = logging.getLogger(__name__)

# ------------------------------------------------------------------ flags
# Chrome flags that hide automation. The two that matter most are
# --disable-blink-features=AutomationControlled (removes the
# AutomationControlled blink flag) and the persistent
# navigator.webdriver override installed via CDP in create_driver
# (Page.addScriptToEvaluateOnNewDocument — a one-shot execute_script
# on about:blank does NOT survive navigation, run 18). The rest
# remove automation tells (infobars, extensions, first-run) and
# headless giveaways. NOTE: --disable-webgl/--disable-webgl2 were
# removed (run 18): a real desktop Chrome has WebGL, its absence
# is itself a fingerprint anomaly; headless=new provides SwiftShader
# WebGL so pages see a normal renderer.
CHROME_FLAGS = [
    "--no-sandbox",
    "--disable-dev-shm-usage",
    "--disable-infobars",
    "--disable-notifications",
    "--disable-logging",
    "--log-level=3",
    "--ignore-certificate-errors",
    "--ignore-ssl-errors",
    "--no-experiments",
    "--no-default-browser-check",
    "--no-first-run",
    "--disable-blink-features=AutomationControlled",
    "--disable-extensions",
    "--disable-popup-blocking",
]
# NOTE (run 19): --disable-gpu and --disable-software-rasterizer were
# removed too — run 18's local probe showed WebGL is false with them
# present and true with both gone (headless=new falls back to
# SwiftShader). A real desktop Chrome has WebGL; its absence is a
# fingerprint anomaly.

# Desktop window sizes. There is deliberately NO desktop UA list
# anymore (run 18): the old USER_AGENTS claimed Chrome/131 while
# the live binary is 158.0.8127.36, so the UA header said 131 while
# Sec-CH-UA / navigator.userAgentData said 158 — a direct,
# server-visible contradiction. Desktop now sends Chrome's real
# Linux UA + matching hints (consistent by construction); only the
# window size is randomised. iPad/Android keep their spoofed UAs
# (their CDP overrides set UA + hints together, so they agree).
DESKTOP_WINDOW_SIZES = [(1920, 1080), (1366, 768), (1440, 900)]

# Neutral sites visited before any Google signup URL, so the session
# has history and cookies like a real browsing session. Kept short
# (two light pages) so a slow proxy cannot eat the whole attempt.
WARM_UP_SITES = [
    "https://www.google.com",
    "https://www.wikipedia.org",
]

SIGNUP_URL = (
    "https://accounts.google.com/signup/v2/webcreateaccount"
    "?flowName=GlifWebSignIn&flowEntry=SignUp"
)

# Account-switcher entry (run 54 §4 / run 55 anchor-create): the
# signed-in session's "Add another account" page. It is sign-in
# only — the "Create account" link on it is the entry into the
# same webcreateaccount form, but from inside an authenticated
# session (the variable under test is the anchor session, not
# the URL).
ADDSESSION_URL = "https://accounts.google.com/AddSession"

# Sign-in entry (run 107, B1 signed-in-session creation): the v2
# identifier page, proven by probe_signin.py (Dec 5). The chooser
# clicks in _create_from_anchor_session match English text only, so
# B1 loads this with hl=en (run 107 §2.3 decision (a)) even when the
# run's --lang is fr-FR — a mixed-locale session, recorded as a named
# decision; the signup form itself still takes hl from --lang.
SIGNIN_URL = (
    "https://accounts.google.com/signin/v2/identifier"
    "?flowName=GlifWebSignIn&flowEntry=ServiceLogin"
)

# Deep warm-up (ytgm "profile aging", see IDEAS.md): organic-looking
# activity that builds cookies/history in a PERSISTENT profile before
# a signup, so Google sees a lived-in browser instead of a fresh one.
# Only meaningful with --profile-dir — a fresh profile throws the
# history away when Chrome quits. Kept short (~40s); real aging
# takes days of use, this is a best-effort warm-up, not a guarantee.
WARM_UP_SEARCHES = [
    "weather today",
    "how to learn python",
    "best budget laptop 2026",
    "best free photo editor",
    "how to start a garden",
]
WARM_UP_DEEP_SITES = [
    # Light pages only. YouTube and Maps were tried and dropped:
    # they are heavy and time out (60s each) through a slow proxy,
    # eating the attempt before the signup starts. Google service
    # homepages (mail/drive/calendar) were tried the same way
    # 2026-11-23 and dropped for the same reason: the warm-up ate
    # ~280s of the 300s attempt timeout before the form even
    # loaded (Nathan Walker, drive entry test).
    ("https://news.google.com", 5),
]

# Alternative signup entry points (ytgm). Each is a Google service
# whose "Create account" link lands on the SAME signup form as the
# direct URL — there is no technical bypass, only the hypothesis
# (unverified) that starting from a service Google trusts more
# lowers the risk score. 'direct' is the plain signup URL.
# 'cloud-console' is the entry point the google-qr-sms-helper post
# names (start sign-in from Google Cloud Console / Cloud Shell):
# never tested for SIGNUP before 2026-11-23. 'play' (Play Store
# web) and 'aistudio' (AI Studio) are other untested services.
ENTRY_POINTS = {
    "direct": None,
    "youtube": "https://www.youtube.com",
    "drive": "https://drive.google.com",
    "photos": "https://photos.google.com",
    "cloud-console": "https://console.cloud.google.com",
    "play": "https://play.google.com",
    "aistudio": "https://aistudio.google.com",
    # Chrome Sync entry point (run-23 hypothesis, drfone single
    # source): chrome://settings/syncSetup -> "Turn on sync" ->
    # Create account. Untested; pass = a Skip/recovery page or the
    # "Don't have an email address..." link; fail = same form +
    # identical QR wall (risk decision is entry-point-independent).
    "chromesync": "chrome://settings/syncSetup",
    # DICE entry point (run 391 §2.2, staged run 409): the Chrome
    # profile-picker sign-in URL (kSigninChromeSyncDice in Chromium;
    # ssp=1 skips the password bubble, it is NOT a signup exemption).
    # _enter_via's generic tail clicks "Create account" ->
    # "For my personal use" on it in-session; no new branch needed.
    # Untested live — step-0 probe_dice_link.py must pass first.
    "dice": "https://accounts.google.com/signin/chrome/sync?ssp=1",
}


def _click_text(driver, text, timeout=5):
    """Click a button/link whose visible text contains ``text``.
    Returns True when something was clicked."""
    from selenium.webdriver.common.by import By
    from selenium.webdriver.support import expected_conditions as EC
    from selenium.webdriver.support.ui import WebDriverWait
    for xpath in (f"//button[contains(., '{text}')]",
                  f"//a[contains(., '{text}')]"):
        try:
            el = WebDriverWait(driver, timeout).until(
                EC.element_to_be_clickable((By.XPATH, xpath)))
            # Human-like click (run 39 helper: JS clicks carry no
            # cursor coordinates — a bot tell Google's signup JS
            # checks). JS click stays as fallback.
            try:
                human_click(driver, el)
            except Exception:  # noqa: BLE001 - JS fallback below
                driver.execute_script("arguments[0].click();", el)
            time.sleep(2)
            return True
        except Exception:  # noqa: BLE001 - try the next selector
            pass
    return False


def _click_own_address(driver):
    """Click 'Create your own Gmail address' on the chooser page.

    Google's username step sometimes offers suggested addresses as
    radios plus a 'Create your own Gmail address' option; the Username
    text field stays hidden until that option is chosen (Ella Young,
    Dec 4 2026). Returns True when something was clicked.
    """
    if _click_text(driver, "Create your own Gmail address", timeout=5):
        return True
    try:
        return bool(driver.execute_script("""
            const phrase = 'Create your own Gmail address';
            const all = Array.from(document.querySelectorAll('body *'));
            const cands = all.filter(e => {
                const own = Array.from(e.childNodes)
                    .filter(n => n.nodeType === 3)
                    .map(n => n.textContent).join(' ');
                return own.includes(phrase);
            });
            const vis = cands.filter(e => {
                const r = e.getBoundingClientRect();
                return r.width > 0 && r.height > 0;
            });
            const target = vis[vis.length - 1] || cands[cands.length - 1];
            if (!target) return false;
            target.click();
            return true;
        """))
    except Exception:
        return False


def _click_text_deep(driver, text, timeout=8):
    """Click an element whose text contains ``text``, piercing
    shadow DOMs (chrome://settings is all shadow roots, so plain
    XPath cannot see its buttons). Returns True when clicked."""
    import time as _time
    end = _time.time() + timeout
    script = """
        const needle = arguments[0];
        let best = null, bestArea = Infinity;
        function walk(root) {
            for (const el of root.querySelectorAll('*')) {
                if (el.shadowRoot) walk(el.shadowRoot);
                const t = (el.textContent || '').trim();
                if (!t || !t.includes(needle)) continue;
                if (el.offsetParent === null) continue;
                const r = el.getBoundingClientRect();
                if (r.width <= 0 || r.height <= 0) continue;
                const area = r.width * r.height;
                if (area < bestArea) { best = el; bestArea = area; }
            }
        }
        walk(document);
        if (best) { best.click(); return true; }
        return false;
    """
    while _time.time() < end:
        try:
            if driver.execute_script(script, text):
                time.sleep(2)
                return True
        except Exception:  # noqa: BLE001 - page may still be loading
            pass
        time.sleep(1)
    return False


def _is_signup_form_url(url: str | None) -> bool:
    """True when `url` is a signup-form URL: the classic
    ``webcreateaccount`` page or the lifecycle signup route (run 386
    §1a: signup may land on ``/lifecycle/flows/signup`` instead of
    ``webcreateaccount`` — without this, a DICE landing there
    false-negatives as a failed entry). Pure, unit-tested."""
    return ("webcreateaccount" in (url or "")
            or "/lifecycle/flows/signup" in (url or ""))


def _enter_via(driver, entry_point):
    """Start the signup from a Google service instead of the direct
    signup URL. Navigates to the service, clicks Sign in -> Create
    account -> For my personal use, and returns True when the
    browser lands on the signup form (the step loop takes over from
    there). Returns False when any step fails — the caller falls
    back to the direct signup URL."""
    from urllib.parse import quote_plus
    start = ENTRY_POINTS.get(entry_point)
    if not start:
        return False
    if not _load_page(driver, start, tries=3):
        _log.warning("entry point %s: %s did not load", entry_point, start)
        return False
    time.sleep(2)
    # Chrome Sync entry point: chrome://settings/syncSetup shows
    # "Turn on sync" (shadow DOM — plain XPath cannot see it).
    # Clicking it opens the Google sign-in page, where the generic
    # "Create account" -> "For my personal use" flow takes over.
    if entry_point == "chromesync":
        if not _click_text(driver, "Turn on sync", timeout=5) \
                and not _click_text_deep(driver, "Turn on sync"):
            _log.warning("entry point %s: 'Turn on sync' not found",
                         entry_point)
            return False
        time.sleep(2)
    # YouTube has a "Sign in" button; Drive/Photos have a
    # "Go to ..." button or go straight to sign-in. Either way,
    # the goal is the "Create account" link.
    _click_text(driver, "Sign in", timeout=5)
    if "Go to" in driver.page_source:
        _click_text(driver, "Go to", timeout=5)
    if not _click_text(driver, "Create account", timeout=8):
        _log.warning("entry point %s: 'Create account' not found", entry_point)
        return False
    # Cloud Console's "Create account" goes to
    # accounts.cloud.google.com/signup/email (enter an existing
    # email) — there is NO "For my personal use" choice there.
    # "Get a new email address instead" leads to the lifecycle
    # username step (service=cloudconsole, continue to the Cloud
    # free-trial ToS). Verified by probe 2026-11-23.
    if entry_point == "cloud-console":
        if not _click_text(driver, "Get a new email address instead",
                           timeout=8):
            _log.warning("entry point %s: 'Get a new email address "
                         "instead' not found", entry_point)
            return False
        time.sleep(2)
        if ("username" in (driver.current_url or "")
                or _smart_find(driver, [("id", "username"),
                                        ("xpath",
                                         "//input[@name='Username']")],
                               timeout=5) is not None):
            _log.info("entry point %s: reached the signup form "
                      "(username step)", entry_point)
            return True
        _log.warning("entry point %s: did not reach the signup form (%s)",
                     entry_point, driver.current_url)
        return False
    if not _click_text(driver, "For my personal use", timeout=8):
        _log.warning("entry point %s: 'For my personal use' not found",
                     entry_point)
        return False
    # The signup form is the same page the direct URL loads.
    if _is_signup_form_url(driver.current_url) \
            or _smart_find(driver, [("id", "firstName")], timeout=5) is not None:
        _log.info("entry point %s: reached the signup form", entry_point)
        return True
    _log.warning("entry point %s: did not reach the signup form (%s)",
                 entry_point, driver.current_url)
    return False
NEXT_BUTTON_SELECTORS = [
    "//button[.//span[contains(text(), 'Next')]]",
    "//button[@jsname='LgbsSe']",
    "//div[@jsname='QkNstf']//button",
    "//button[contains(@class, 'VfPpkd-LgbsSe')]",
]

# Phone-verification skip selectors (tried in order). ONLY explicit
# Skip / Not now controls — a generic "any non-Next button" selector
# used to be here and it clicked the wrong thing (e.g. "Use your
# existing email" or "Show password") and navigated away.
SKIP_PHONE_SELECTORS = [
    "//button[.//span[contains(text(),'Skip')]]",
    "//button[contains(text(),'Skip')]",
    "//a[contains(text(),'Skip')]",
    "//span[contains(text(),'Not now')]",
    "//button[.//span[contains(text(),'Not now')]]",
    # French (run 117) — tried only after the English selectors.
    # "Ignorer" is Google's French Skip; "Pas maintenant" is the
    # French "Not now" (recovery-phone page). Both unverified
    # against a live French phone page: they are fallbacks, and
    # _try_skip_phone's advance check (URL/body must change) is
    # what makes a wrong click harmless.
    "//button[.//span[contains(text(),'Ignorer')]]",
    "//button[contains(text(),'Ignorer')]",
    "//a[contains(text(),'Ignorer')]",
    "//span[contains(text(),'Pas maintenant')]",
    "//button[.//span[contains(text(),'Pas maintenant')]]",
]

# Phone-number field selectors (used only to DETECT that the phone
# step is present — never to fill it).
PHONE_FIELD_SELECTORS = [
    ("id", "phoneNumberId"),
    ("xpath", "//input[@type='tel']"),
]

# SMS-code field selectors (used only to detect the code step).
CODE_FIELD_SELECTORS = [
    ("id", "code"),
    ("xpath", "//input[@type='tel' and @maxlength='6']"),
    ("xpath", "//input[@name='code']"),
]

# Phone-NUMBER field selectors (run 140): like PHONE_FIELD_SELECTORS
# but excluding 6-digit code inputs. A code field is type=tel +
# maxlength=6 and matches //input[@type='tel'], so
# PHONE_FIELD_SELECTORS alone cannot tell a phone-number page from
# a code page. Used only by the _add_gmail email-code
# discrimination — never to fill anything.

PHONE_NUMBER_FIELD_SELECTORS = [
    ("id", "phoneNumberId"),
    ("xpath", "//input[@type='tel' and not(@maxlength='6')]"),
]

MONTH_NAMES = [
    "January", "February", "March", "April", "May", "June", "July",
    "August", "September", "October", "November", "December",
]

# French month names (hl=fr, run 114): Google's French birthday page
# lists lowercase months. Tried only after the language-independent
# value selection below; English behaviour unchanged.
MONTH_NAMES_FR = [
    "janvier", "février", "mars", "avril", "mai", "juin", "juillet",
    "août", "septembre", "octobre", "novembre", "décembre",
]

# French gender labels for the Material-combobox fallback only; the
# native <select> path already selects by value (1/2/3) and is
# language-independent.
GENDER_LABELS_FR = {
    "male": "Homme",
    "female": "Femme",
    "rather_not_say": "Plutôt ne pas le dire",
}


# ------------------------------------------------------------------ iPad Mini
# Device spoof that makes Google treat the browser as an iPad Mini,
# replicating the google-qr-sms-helper extension
# (github.com/havenicec/google-qr-sms-helper, MIT). The extension's
# background.js rewrites every accounts.google.com request: User-Agent
# set to the iPad Mini UA and ALL Sec-CH-UA* headers removed (a real
# iPad Safari sends none); its ua_spoof.js (document_start, MAIN
# world) aligns navigator.userAgent / appVersion / platform /
# vendor / maxTouchPoints / userAgentData. The extension also injects
# DevicePhoneVerificationUi RPCs to downgrade a SIGN-IN QR page to
# SMS — that part targets sign-in, not signup, and is not replicated
# here. What is replicated is the device spoof: if Google offers
# SMS/voice verification on the signup flow for an iPad, the
# existing --phone + SMS-code path completes the account with no QR
# scan. Chrome cannot remove Sec-CH-UA headers via a flag, so the
# profile does the closest equivalent: --disable-features=
# UserAgentClientHint (stops Chrome sending them) plus a CDP
# userAgentMetadata override that makes any hints that do get sent
# iPad-consistent instead of desktop-Chrome-consistent.
IPAD_MINI_UA = (
    "Mozilla/5.0 (iPad; CPU OS 16_6 like Mac OS X) AppleWebKit/605.1.15 "
    "(KHTML, like Gecko) Version/16.6 Mobile/15E148 Safari/604.1")
IPAD_MINI_APP_VERSION = (
    "5.0 (iPad; CPU OS 16_6 like Mac OS X) AppleWebKit/605.1.15 "
    "(KHTML, like Gecko) Version/16.6 Mobile/15E148 Safari/604.1")
IPAD_MINI_WINDOW = (768, 1024)

# Navigator overrides, adapted from the extension's ua_spoof.js.
IPAD_MINI_NAVIGATOR_SPOOF = """
(() => {
  const UA = "Mozilla/5.0 (iPad; CPU OS 16_6 like Mac OS X) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/16.6 Mobile/15E148 Safari/604.1";
  const AV = "5.0 (iPad; CPU OS 16_6 like Mac OS X) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/16.6 Mobile/15E148 Safari/604.1";
  Object.defineProperty(navigator, 'webdriver', { get: () => undefined, configurable: true });
  Object.defineProperty(navigator, 'userAgent', { get: () => UA, configurable: true });
  Object.defineProperty(navigator, 'appVersion', { get: () => AV, configurable: true });
  Object.defineProperty(navigator, 'platform', { get: () => 'iPad', configurable: true });
  Object.defineProperty(navigator, 'vendor', { get: () => 'Apple Computer, Inc.', configurable: true });
  Object.defineProperty(navigator, 'maxTouchPoints', { get: () => 5, configurable: true });
  Object.defineProperty(navigator, 'userAgentData', { get: () => undefined, configurable: true });
})();
"""

# Run-98 UA profiles: ONE atomic identity per step (header UA +
# client-hints metadata + navigator spoof + viewport). The QR
# downgrade chain used to flip identity 3-4 times (iPad header vs
# iPhone header vs iPad navigator script), so Google's page JS
# could read an iPhone header and an iPad navigator at the same
# time. Profiles are built lazily by _ua_profile(name) because
# IPHONE_UA is defined further down in the downgrade section;
# every call happens at runtime, after the module has loaded.
IPHONE_NAVIGATOR_SPOOF = """
(() => {
  const UA = "Mozilla/5.0 (iPhone; CPU iPhone OS 17_5 like Mac OS X) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/17.5 Mobile/15E148 Safari/604.1";
  const AV = "5.0 (iPhone; CPU iPhone OS 17_5 like Mac OS X) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/17.5 Mobile/15E148 Safari/604.1";
  Object.defineProperty(navigator, 'webdriver', { get: () => undefined, configurable: true });
  Object.defineProperty(navigator, 'userAgent', { get: () => UA, configurable: true });
  Object.defineProperty(navigator, 'appVersion', { get: () => AV, configurable: true });
  Object.defineProperty(navigator, 'platform', { get: () => 'iPhone', configurable: true });
  Object.defineProperty(navigator, 'vendor', { get: () => 'Apple Computer, Inc.', configurable: true });
  Object.defineProperty(navigator, 'maxTouchPoints', { get: () => 5, configurable: true });
  Object.defineProperty(navigator, 'userAgentData', { get: () => undefined, configurable: true });
})();
"""


def _ua_profile(name):
    """One UA identity: header UA + client-hints metadata + navigator
    spoof script + viewport. Keys: ua, platform, metadata,
    navigator_spoof (None = install no spoof AND remove any
    previously installed one — run 103 G-A), width, height,
    dsf, mobile, touch_points. Width None = desktop: no metrics
    override (any previous override is cleared — run 103 G-A),
    preserving _apply_desktop_stealth behaviour."""
    if name == "iphone":
        return {
            "name": "iphone", "ua": IPHONE_UA, "platform": "iPhone",
            "metadata": {
                "brands": [{"brand": "Safari", "version": "17"},
                           {"brand": "Not/A)Brand", "version": "99"}],
                "fullVersionList": [{"brand": "Safari", "version": "17.5"},
                                    {"brand": "Not/A)Brand", "version": "99.0.0.0"}],
                "platform": "iPhone", "platformVersion": "17.5",
                "architecture": "", "model": "iPhone", "mobile": True,
            },
            "navigator_spoof": IPHONE_NAVIGATOR_SPOOF,
            "width": 390, "height": 844, "dsf": 3, "mobile": True,
            "touch_points": 5,
        }
    if name == "ipad-mini":
        return {
            "name": "ipad-mini", "ua": IPAD_MINI_UA, "platform": "iPad",
            "metadata": {
                "brands": [{"brand": "Safari", "version": "16"},
                           {"brand": "Not/A)Brand", "version": "99"}],
                "fullVersionList": [{"brand": "Safari", "version": "16.6"},
                                    {"brand": "Not/A)Brand", "version": "99.0.0.0"}],
                "platform": "iPad", "platformVersion": "16.6",
                "architecture": "", "model": "iPad", "mobile": True,
            },
            "navigator_spoof": IPAD_MINI_NAVIGATOR_SPOOF,
            "width": IPAD_MINI_WINDOW[0], "height": IPAD_MINI_WINDOW[1],
            "dsf": 2, "mobile": True, "touch_points": 5,
        }
    if name == "android-phone":
        return {
            "name": "android-phone", "ua": ANDROID_PHONE_UA,
            "platform": "Android",
            "metadata": {
                "brands": [{"brand": "Google Chrome", "version": "158"},
                           {"brand": "Chromium", "version": "158"},
                           {"brand": "Not-A.Brand", "version": "99"}],
                "fullVersionList": [
                    {"brand": "Google Chrome", "version": "158.0.8127.36"},
                    {"brand": "Chromium", "version": "158.0.8127.36"},
                    {"brand": "Not-A.Brand", "version": "99.0.0.0"}],
                "platform": "Android", "platformVersion": "14",
                "architecture": "arm", "model": "Pixel 8", "mobile": True,
            },
            "navigator_spoof": ANDROID_PHONE_NAVIGATOR_SPOOF,
            "width": ANDROID_PHONE_WINDOW[0],
            "height": ANDROID_PHONE_WINDOW[1],
            "dsf": 2.625, "mobile": True, "touch_points": 5,
        }
    if name == "desktop":
        return {
            "name": "desktop", "ua": DESKTOP_UA, "platform": "Linux",
            "metadata": {
                "brands": [{"brand": "Google Chrome", "version": "158"},
                           {"brand": "Chromium", "version": "158"},
                           {"brand": "Not-A.Brand", "version": "24"}],
                "fullVersionList": [
                    {"brand": "Google Chrome", "version": "158.0.8127.36"},
                    {"brand": "Chromium", "version": "158.0.8127.36"},
                    {"brand": "Not-A.Brand", "version": "24.0.0.0"}],
                "platform": "Linux", "platformVersion": "",
                "architecture": "x86", "model": "", "mobile": False,
            },
            "navigator_spoof": None, "width": None, "height": None,
            "dsf": None, "mobile": False, "touch_points": 0,
        }
    raise ValueError(f"unknown UA profile: {name!r}")


def _apply_ua_profile(driver, profile, strict=False):
    """Apply one UA identity atomically (run 98 P1): Network UA +
    hints metadata (always, never omitted), navigator spoof script
    (removing the previously installed one first, so scripts never
    stack), and touch + device-metrics override. Records the active
    profile on driver._ua_profile and the script id on
    driver._navigator_script_id (only the id this helper installed
    is ever removed — the webdriver-hide script from create_driver
    is untouched). strict=True raises on any CDP failure (the
    downgrade chain must not proceed on a silently wrong UA);
    strict=False logs a warning and continues (driver creation
    stays best-effort)."""
    name = profile["name"]
    try:
        driver.execute_cdp_cmd("Network.enable", {})
        driver.execute_cdp_cmd("Network.setUserAgentOverride", {
            "userAgent": profile["ua"],
            "acceptLanguage": "en-US,en;q=0.9",
            "platform": profile["platform"],
            "userAgentMetadata": profile["metadata"],
        })
    except Exception as exc:  # noqa: BLE001 - see strict handling
        if strict:
            raise
        _log.warning("%s: setUserAgentOverride failed: %s", name, exc)
    spoof = profile.get("navigator_spoof")
    # Run 103 G-A: removal of the previously installed navigator
    # script is unconditional — a profile with no spoof (desktop)
    # must still clear a stale iPhone/iPad script, or a restore
    # leaves desktop headers over an iPhone navigator. The cached
    # id is cleared on removal so a later apply never tries to
    # remove a dead id while the live script survives.
    try:
        driver.execute_cdp_cmd("Page.enable", {})
        prev = getattr(driver, "_navigator_script_id", None)
        if prev:
            try:
                driver.execute_cdp_cmd(
                    "Page.removeScriptToEvaluateOnNewDocument",
                    {"identifier": prev})
            except Exception:  # noqa: BLE001 - stale id, ignore
                pass
            try:
                driver._navigator_script_id = None
            except Exception:  # noqa: BLE001 - caching is best-effort
                pass
        if spoof:
            res = driver.execute_cdp_cmd(
                "Page.addScriptToEvaluateOnNewDocument",
                {"source": _v3b_spoof_source(spoof)})
            try:
                driver._navigator_script_id = (res or {}).get("identifier")
            except Exception:  # noqa: BLE001 - caching is best-effort
                pass
    except Exception as exc:  # noqa: BLE001 - see strict handling
        if strict:
            raise
        _log.warning("%s: navigator spoof failed: %s", name, exc)
    if profile.get("width"):
        try:
            driver.execute_cdp_cmd(
                "Emulation.setTouchEmulationEnabled",
                {"enabled": True,
                 "maxTouchPoints": profile["touch_points"]})
            driver.execute_cdp_cmd(
                "Emulation.setDeviceMetricsOverride",
                {"width": profile["width"], "height": profile["height"],
                 "deviceScaleFactor": profile["dsf"],
                 "mobile": profile["mobile"]})
        except Exception as exc:  # noqa: BLE001 - see strict handling
            if strict:
                raise
            _log.warning("%s: touch/metrics override failed: %s", name, exc)
    else:
        # No metrics for this profile (desktop): clear any override
        # a previous profile installed, so a restore is atomic too
        # (run 103 G-A, same stale-state class as the script above).
        try:
            driver.execute_cdp_cmd(
                "Emulation.clearDeviceMetricsOverride", {})
        except Exception as exc:  # noqa: BLE001 - see strict handling
            if strict:
                raise
            _log.warning("%s: clear metrics override failed: %s",
                         name, exc)
    # Fingerprint spoof (H14, run 341): desktop only, env-gated.
    # Installed/removed atomically with the UA profile, so a QR
    # downgrade to iPhone/iPad (which flips the profile) never
    # leaves a desktop GPU fingerprint under a mobile UA.
    if name == "desktop":
        _apply_fingerprint_spoof(driver)
    else:
        _remove_fingerprint_spoof(driver)
    try:
        driver._ua_profile = name
    except Exception:  # noqa: BLE001 - caching is best-effort
        pass


# H14 fingerprint spoof (run 341, staged): static fingerprint values
# the desktop profile currently leaves at their automation tells.
# The webdriver-hide covers navigator.webdriver only (browser.py
# :460/:482/:707); nothing spoofs the rest of the static surface:
# navigator.plugins is empty under chrome-for-testing/headless (a
# real desktop Chrome ships PDF/Native Client/Widevine entries),
# hardwareConcurrency/deviceMemory report the VM's small values, and
# WebGL's UNMASKED_RENDERER_WEBGL names SwiftShader (run 18 kept
# WebGL on precisely so the renderer exists — but its string is a
# headless tell). All spoofed values are PLAUSIBLE-GUESS constants
# for a Linux desktop Chrome, documented as guesses: a wrong GPU
# string is itself an incoherence signal, so the mint probe must
# record the read-back values and treat any wall as killing the
# static-fingerprint mechanism, not the specific strings.
# Canvas pixels are DELIBERATELY out of scope for v1 (noise
# injection can break page rendering and makes the fingerprint
# unique-per-session in a detectable way); v2 extension only if
# v1 shows partial support. Env-gated, default OFF.
_FINGERPRINT_PLUGINS = 3  # spoofed navigator.plugins length
_FINGERPRINT_CORES = 8  # spoofed navigator.hardwareConcurrency
_FINGERPRINT_MEMORY_GB = 8  # spoofed navigator.deviceMemory
_FINGERPRINT_GL_VENDOR = "Google Inc. (Intel)"
_FINGERPRINT_GL_RENDERER = (
    "ANGLE (Intel, Mesa Intel(R) UHD Graphics 620 (KBL GT2), OpenGL 4.6)"
)
_FINGERPRINT_SPOOF_DESKTOP = """
(() => {
  try {
    Object.defineProperty(navigator, 'plugins', { get: () => {
      const mk = (name, filename, description) => ({ name, filename, description });
      const arr = [
        mk('Chrome PDF Viewer', 'internal-pdf-viewer', 'Portable Document Format'),
        mk('Chromium PDF Viewer', 'internal-pdf-viewer', 'Portable Document Format'),
        mk('Native Client', 'internal-nacl-plugin', 'Native Client Executable')
      ];
      arr.item = (i) => arr[i] || null;
      arr.namedItem = (n) => arr.find(p => p.name === n) || null;
      return arr;
    }, configurable: true });
    Object.defineProperty(navigator, 'hardwareConcurrency', { get: () => 8, configurable: true });
    Object.defineProperty(navigator, 'deviceMemory', { get: () => 8, configurable: true });
    const _origGetParameter = WebGLRenderingContext.prototype.getParameter;
    const _origGetParameter2 = WebGL2RenderingContext.prototype.getParameter;
    const _spoof = function (orig, pname) {
      if (pname === 37445) return "Google Inc. (Intel)";
      if (pname === 37446) return "ANGLE (Intel, Mesa Intel(R) UHD Graphics 620 (KBL GT2), OpenGL 4.6)";
      return orig.call(this, pname);
    };
    WebGLRenderingContext.prototype.getParameter = function (pname) { return _spoof(_origGetParameter, pname); };
    WebGL2RenderingContext.prototype.getParameter = function (pname) { return _spoof(_origGetParameter2, pname); };
  } catch (e) { /* best-effort: leave fingerprint unspoofed */ }
})();
"""


def _fingerprint_spoof_enabled() -> bool:
    """True when the H14 fingerprint spoof is switched on."""
    import os
    return os.environ.get(
        "GMAIL_FARM_FINGERPRINT_SPOOF", "").strip().lower() in (
            "1", "true", "yes")


def _apply_fingerprint_spoof(driver):
    """Install the H14 static-fingerprint spoof (desktop only).

    No-op unless enabled. Mirrors the navigator-spoof install in
    :func:`_apply_ua_profile` (Page.addScriptToEvaluateOnNewDocument,
    id cached on driver._fingerprint_script_id so a later profile
    switch can remove exactly this script).
    """
    if not _fingerprint_spoof_enabled():
        return
    try:
        driver.execute_cdp_cmd("Page.enable", {})
        prev = getattr(driver, "_fingerprint_script_id", None)
        if prev:
            try:
                driver.execute_cdp_cmd(
                    "Page.removeScriptToEvaluateOnNewDocument",
                    {"identifier": prev})
            except Exception:  # noqa: BLE001 - stale id, ignore
                pass
            try:
                driver._fingerprint_script_id = None
            except Exception:  # noqa: BLE001 - caching is best-effort
                pass
        res = driver.execute_cdp_cmd(
            "Page.addScriptToEvaluateOnNewDocument",
            {"source": _FINGERPRINT_SPOOF_DESKTOP})
        try:
            driver._fingerprint_script_id = (res or {}).get("identifier")
        except Exception:  # noqa: BLE001 - caching is best-effort
            pass
        _log.info("fingerprint spoof installed (H14)")
    except Exception as exc:  # noqa: BLE001 - best-effort
        _log.warning("fingerprint spoof failed: %s", exc)


def _remove_fingerprint_spoof(driver):
    """Remove a previously installed H14 fingerprint script, if any."""
    try:
        prev = getattr(driver, "_fingerprint_script_id", None)
        if prev:
            try:
                driver.execute_cdp_cmd("Page.enable", {})
                driver.execute_cdp_cmd(
                    "Page.removeScriptToEvaluateOnNewDocument",
                    {"identifier": prev})
            except Exception:  # noqa: BLE001 - stale id, ignore
                pass
            try:
                driver._fingerprint_script_id = None
            except Exception:  # noqa: BLE001 - caching is best-effort
                pass
    except Exception as exc:  # noqa: BLE001 - best-effort
        _log.warning("fingerprint spoof removal failed: %s", exc)


def _probe_fingerprint_spoofed(driver) -> bool | None:
    """Read back the H14 spoofed values on a real page (run 341).

    Mirrors :func:`_probe_webdriver_hidden`: navigates to
    example.com (no Google contact), reads the static fingerprint
    values, returns to about:blank. Returns True when all spoofed
    values read back as expected; raises RuntimeError when the page
    loaded but the values are unspoofed (a run must not proceed
    silently invalidated); returns None when the probe page itself
    could not load (inconclusive, not proof of failure).
    """
    try:
        driver.set_page_load_timeout(10)
        driver.get("https://example.com")
        loaded = True
    except Exception as exc:  # noqa: BLE001 - probe page unreachable
        _log.warning("fingerprint probe inconclusive "
                     "(example.com unreachable): %s", exc)
        loaded = False
    finally:
        try:
            driver.set_page_load_timeout(60)
        except Exception:  # noqa: BLE001 - best-effort restore
            pass
    if not loaded:
        return None
    try:
        value = driver.execute_script(
            "const gl = document.createElement('canvas').getContext('webgl');"
            " const ext = gl ? gl.getExtension('WEBGL_debug_renderer_info') : null;"
            " return {plugins: navigator.plugins.length,"
            " cores: navigator.hardwareConcurrency,"
            " mem: navigator.deviceMemory,"
            " renderer: ext ? gl.getParameter(ext.UNMASKED_RENDERER_WEBGL) : null};")
    except Exception as exc:  # noqa: BLE001 - read-back failed
        _log.warning("fingerprint probe inconclusive "
                     "(read-back failed): %s", exc)
        return None
    finally:
        try:
            driver.get("about:blank")
        except Exception:  # noqa: BLE001 - best-effort restore
            pass
    ok = (isinstance(value, dict)
          and value.get("plugins") == _FINGERPRINT_PLUGINS
          and value.get("cores") == _FINGERPRINT_CORES
          and value.get("mem") == _FINGERPRINT_MEMORY_GB
          and value.get("renderer") == _FINGERPRINT_GL_RENDERER)
    if ok:
        _log.info("fingerprint probe: spoofed values read back (%s)", value)
        return True
    raise RuntimeError(
        "fingerprint spoof did not take: "
        f"{value!r} on probe page (H14 run 341)"
    )


def _probe_ua_identity(driver):
    """Read back the UA identity the page actually sees (run 98 P5):
    navigator.userAgent / platform / userAgentData brands / viewport.
    Never raises — a probe failure is returned as data."""
    try:
        return driver.execute_script(
            "return {ua: navigator.userAgent, platform: navigator.platform,"
            " brands: (navigator.userAgentData ? navigator.userAgentData.brands.map("
            "b => b.brand + '/' + b.version) : 'undefined'),"
            " w: window.innerWidth, h: window.innerHeight};")
    except Exception as exc:  # noqa: BLE001 - probe is best-effort
        return {"error": str(exc)}


def _apply_ipad_mini_profile(driver):
    """Apply the iPad Mini device profile via CDP, replicating the
    google-qr-sms-helper extension's UA spoof. Called right after the
    driver is created, before any navigation, so every request and
    every page sees the iPad. Best-effort per step: a CDP call that
    fails is logged and skipped, so a Chrome version without one
    command does not kill the attempt. (Run 98: delegates to the
    atomic _apply_ua_profile helper.)"""
    _apply_ua_profile(driver, _ua_profile("ipad-mini"))


# Android-phone device profile (IDEAS.md #2): a real Android phone
# running Chrome. Unlike the iPad spoof, a real Android Chrome DOES
# send Sec-CH-UA headers, so they are not stripped — the CDP
# userAgentMetadata override makes them Android-consistent instead.
# The momoproxy guide and community reports claim Google asks for
# less (sometimes only a recovery email) on mobile; the iPad spoof
# did not change the signup page, so this is the next variant to
# test live.
ANDROID_PHONE_UA = (
    "Mozilla/5.0 (Linux; Android 14; Pixel 8) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/158.0.0.0 Mobile Safari/537.36")
ANDROID_PHONE_APP_VERSION = (
    "5.0 (Linux; Android 14; Pixel 8) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/158.0.0.0 Mobile Safari/537.36")
ANDROID_PHONE_WINDOW = (412, 915)

ANDROID_PHONE_NAVIGATOR_SPOOF = """
(() => {
  const UA = "Mozilla/5.0 (Linux; Android 14; Pixel 8) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/158.0.0.0 Mobile Safari/537.36";
  const AV = "5.0 (Linux; Android 14; Pixel 8) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/158.0.0.0 Mobile Safari/537.36";
  Object.defineProperty(navigator, 'webdriver', { get: () => undefined, configurable: true });
  Object.defineProperty(navigator, 'userAgent', { get: () => UA, configurable: true });
  Object.defineProperty(navigator, 'appVersion', { get: () => AV, configurable: true });
  Object.defineProperty(navigator, 'platform', { get: () => 'Linux armv8l', configurable: true });
  Object.defineProperty(navigator, 'vendor', { get: () => 'Google Inc.', configurable: true });
  Object.defineProperty(navigator, 'maxTouchPoints', { get: () => 5, configurable: true });
})();
"""


def _apply_android_phone_profile(driver):
    """Apply the Android-phone device profile via CDP, mirroring
    _apply_ipad_mini_profile. Called right after the driver is
    created, before any navigation. Best-effort per step.
    (Run 98: delegates to the atomic _apply_ua_profile helper.)"""
    _apply_ua_profile(driver, _ua_profile("android-phone"))


@dataclass
class BrowserResult:
    """Outcome of one browser signup attempt."""

    stage: str          # created | phone_verification | blocked | error
    email: str = ""
    detail: str = ""
    # The identity the outcome belongs to. None = the identity the
    # attempt started with. The anchor-create path (run 55) sets it
    # to the SECOND account's identity, so the caller records the
    # right credentials instead of the anchor's.
    identity: Identity | None = None
    # Which skipvpage variants actually fired this attempt (G2, run
    # 516): "A" = flag put on the entry URL, "B"/"C" = the re-GET was
    # issued at the QR wall. "" until a variant fires; the probe
    # verdict records this, not the variants requested.
    skipvpage_fired: str = ""
    # Step 1 of the two-step path verified complete (run 523): the
    # Google Account exists with the existing email. Set on the
    # _add_gmail return path so the caller records the anchor even
    # when Gmail-add ends blocked/error -- otherwise the account is
    # lost (filed under a Gmail name that does not exist, inbox left
    # unmarked though spent).
    step1_done: bool = False


def _require_selenium():
    try:
        import selenium  # noqa: F401
        from selenium import webdriver  # noqa: F401
        from webdriver_manager.chrome import ChromeDriverManager  # noqa: F401
    except ImportError as e:
        raise RuntimeError(
            "browser fallback needs selenium + webdriver-manager "
            "(pip install -r requirements.txt); Chrome must also be "
            "installed"
        ) from e


def _env_proxy():
    """System proxy from the environment, for Chrome.

    Headless Chrome does not reliably pick up http_proxy /
    https_proxy on its own — without an explicit --proxy-server the
    CONNECT tunnel fails (net::ERR_TUNNEL_CONNECTION_FAILED) even
    though the same proxy works for curl. So when the caller did not
    pass a proxy, take it from the environment. Returns the proxy
    URL or None. Callers must never log the returned value: it can
    contain credentials.
    """
    import os

    for name in ("HTTPS_PROXY", "https_proxy", "HTTP_PROXY", "http_proxy"):
        value = os.environ.get(name, "").strip()
        if value:
            return value
    return None


# Desktop stealth (run 19): headless Chrome 158 sends a
# "HeadlessChrome/158.0.0.0" UA and userAgentData brands that do not
# include "Google Chrome 158" — an automation tell run 18's
# mechanical check caught (webdriver was already undefined, but UA
# and brands still betrayed headless). Fix it the same way the
# iPad/Android profiles do: a CDP Network.setUserAgentOverride with
# a real Linux Chrome 158 UA + matching client-hints metadata, so
# the UA header, Sec-CH-UA and navigator.userAgentData all agree.
# The override is session-level, so it survives navigation.
DESKTOP_UA = (
    "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/158.0.0.0 Safari/537.36")


def _apply_desktop_stealth(driver):
    """Apply the desktop Chrome 158 UA + client-hints override via
    CDP. Called right after the driver is created, before any
    navigation. Best-effort: a failed CDP call is logged, not fatal.
    (Run 98: delegates to the atomic _apply_ua_profile helper;
    the desktop profile carries no navigator spoof and no metrics
    override, preserving the previous behaviour exactly.)"""
    _apply_ua_profile(driver, _ua_profile("desktop"))


def _build_webdriver_hide_xpi() -> str:
    """Build the navigator.webdriver-hide extension (run 89 variant D).

    Returns the path of a temporary unsigned XPI. The content script
    runs at document_start on every navigation and defines an
    ``exportFunction`` getter returning False on the page navigator,
    so ``navigator.webdriver == false`` in page context — including
    on Google sign-in, where run 88's script-injection variant failed
    (Trusted Types CSP) and the wrappedJSObject variant without
    exportFunction poisoned navigator. Proven live by the run-89
    helper: False on first load, after refresh and after re-navigation
    to accounts.google.com sign-in; about:blank stays True (the patch
    applies on navigated pages only). Temporary install bypasses AMO
    signing, which is required since the XPI is unsigned.
    """
    import json as _json
    import os as _os
    import tempfile as _tempfile
    import zipfile as _zipfile

    manifest = {
        "manifest_version": 2,
        "name": "webdriver-hide",
        "version": "1.0",
        "description": "Hide navigator.webdriver from page scripts.",
        "content_scripts": [{
            "matches": ["<all_urls>"],
            "js": ["hide.js"],
            "run_at": "document_start",
        }],
    }
    script = (
        "try {\n"
        "  var nav = window.wrappedJSObject.navigator;\n"
        "  var getFalse = exportFunction(function () { return false; }, window);\n"
        "  Object.defineProperty(nav, 'webdriver', "
        "{ get: getFalse, configurable: true });\n"
        "} catch (e) { /* best-effort: leave webdriver exposed */ }\n"
    )
    workdir = _tempfile.mkdtemp(prefix="gmail-farm-wdhide-")
    xpi_path = _os.path.join(workdir, "wdhide.xpi")
    with _zipfile.ZipFile(xpi_path, "w") as zf:
        zf.writestr("manifest.json", _json.dumps(manifest))
        zf.writestr("hide.js", script)
    return xpi_path


def _probe_webdriver_hidden(driver) -> bool | None:
    """Read back ``navigator.webdriver`` on a real page (run 104 G-C).

    Returns True when the hide took (``False`` on the probe page),
    False is never returned — a page that loaded but still exposes
    webdriver raises RuntimeError instead, so a run cannot proceed
    silently invalidated. Returns None when the probe page itself
    could not load or the read-back failed (inconclusive, not proof
    of failure — the driver keeps going with a warning).

    The probe page must be a real http(s) page: the XPI content
    script does not run on about:blank (webdriver stays True) or on
    data: URLs (proven by the run-104 probe: True on data:, False
    on example.com). example.com is used — no Google contact.
    The driver is left on about:blank afterwards, as before.
    """
    loaded = False
    try:
        driver.set_page_load_timeout(10)
        driver.get("https://example.com")
        loaded = True
    except Exception as exc:  # noqa: BLE001 - probe page unreachable
        _log.warning("webdriver-hide probe inconclusive "
                     "(example.com unreachable): %s", exc)
    finally:
        driver.set_page_load_timeout(60)
    if not loaded:
        return None
    try:
        value = driver.execute_script("return navigator.webdriver")
    except Exception as exc:  # noqa: BLE001 - read-back failed
        _log.warning("webdriver-hide probe inconclusive "
                     "(read-back failed): %s", exc)
        return None
    finally:
        try:
            driver.get("about:blank")
        except Exception:  # noqa: BLE001 - best-effort restore
            pass
    if value is False:
        _log.info("webdriver-hide probe: navigator.webdriver is False")
        return True
    raise RuntimeError(
        "webdriver-hide XPI did not take: navigator.webdriver="
        f"{value!r} on probe page (run 104 G-C)"
    )


def _firefox_accept_languages(lang: str | None) -> str:
    """Accept-Languages value for Firefox from a BCP-47 tag (run 96).

    Mirrors the Chrome path's computation in :func:`create_driver`:
    "fr-FR" -> "fr-FR,fr", "fr" -> "fr". None/"" keeps the previous
    hardcoded default "en-US,en". Pure function.
    """
    if not lang:
        return "en-US,en"
    if "-" in lang:
        return f"{lang},{lang.split('-')[0]}"
    return lang


def _firefox_service_env(timezone: str | None):
    """Env for the geckodriver service carrying a TZ override (run 96).

    Firefox has no CDP timezone override; it reads the system zone
    from libc, which honors the TZ variable. The service env REPLACES
    the environment in Popen (verified against selenium 4.54
    ``Service._start_process``: ``env=self.env``), so the dict must
    be os.environ merged with TZ — never TZ alone. An invalid IANA
    id is rejected with a warning: an invalid TZ silently falls
    back to UTC inside Firefox, which would look like the override
    worked. Returns None when no override, so Popen inherits the
    parent environment exactly as before. Pure except for logging.
    """
    import os as _os

    if not timezone:
        return None
    try:
        from zoneinfo import ZoneInfo
        ZoneInfo(timezone)
    except Exception:  # noqa: BLE001 - invalid id or missing tzdata
        _log.warning("firefox timezone %r is not a valid IANA id; ignored",
                     timezone)
        return None
    env = dict(_os.environ)
    env["TZ"] = timezone
    return env


def _create_firefox_driver(proxy: str | None, headless: bool,
                           profile_dir: str | None, device: str,
                           lang: str | None = None,
                           timezone: str | None = None):
    """Build a Firefox WebDriver (run 79; transport-proven run 78).

    Returns ``(driver, local_proxy)`` — the local auth proxy when the
    upstream proxy carries credentials (same LocalAuthProxy trick as
    Chrome: Firefox prefs cannot take proxy credentials either, so
    the prefs point at 127.0.0.1:<fwd port>). The Cameroon pool needs
    no auth, so the forwarder is skipped there, same as Chrome.

    Differences from the Chrome path (no CDP in Firefox/geckodriver):
    ``navigator.webdriver`` is hidden by a temporary extension built
    at runtime (run 89 variant D: exportFunction getter, re-applied
    per navigation at document_start) — the run-88 one-shot patch on
    about:blank alone re-exposed webdriver=true on every navigation.
    Device spoofs (ipad-mini / android-phone) are Chrome/CDP-only
    and are ignored here with a warning. ``lang`` is honored via
    the ``intl.accept_languages`` pref (run 96 — was hardcoded
    "en-US,en", so --lang was silently dropped) and ``timezone``
    via the TZ variable on the geckodriver service (run 96 —
    Firefox reads its zone from libc; an invalid IANA id is
    rejected with a warning). A Firefox profile must be warmed
    separately — a Chrome profile directory is unusable by Firefox.
    """
    import os as _os
    from urllib.parse import urlparse

    from selenium import webdriver
    from selenium.webdriver.firefox.options import Options as FirefoxOptions
    from selenium.webdriver.firefox.service import Service as FirefoxService

    proxy = proxy or _env_proxy()
    local_proxy = None
    firefox_proxy = proxy
    if proxy:
        parsed = urlparse(proxy)
        if parsed.username is not None:
            from gmail_farm.local_proxy import LocalAuthProxy
            local_proxy = LocalAuthProxy(proxy).start()
            firefox_proxy = local_proxy.proxy_url
            _log.info("local auth proxy on %s for upstream %s",
                      local_proxy.proxy_url,
                      f"{parsed.scheme}://{parsed.hostname}:{parsed.port}")
    if device != "desktop":
        _log.warning("device %s is Chrome/CDP-only; ignored on Firefox",
                     device)
    firefox_bin = (_os.environ.get("GMAIL_FARM_FIREFOX_BIN") or
                   _os.path.expanduser(
                       "~/.cache/ms-playwright/firefox-1572/firefox/firefox"))
    geckodriver = (_os.environ.get("GMAIL_FARM_GECKODRIVER") or
                   _os.path.expanduser("~/ffprobe/geckodriver"))
    opts = FirefoxOptions()
    opts.binary_location = firefox_bin
    if headless:
        opts.add_argument("--headless")
    opts.set_preference("intl.accept_languages",
                        _firefox_accept_languages(lang))
    if lang:
        _log.info("Firefox language: %s", lang)
    service_env = _firefox_service_env(timezone)
    if service_env is not None:
        _log.info("Firefox timezone override: %s (TZ env)", timezone)
    if profile_dir:
        # In-place profile (run 80): Selenium's
        # FirefoxProfile(profile_dir) zips the profile to geckodriver,
        # which unpacks it into a TEMP dir — changes made during the
        # session are discarded on quit, so the profile never gets
        # warmer across attempts. Passing -profile as two CLI args
        # makes Firefox use the directory directly (proven by the
        # run-80 warmer: places.sqlite/cookies.sqlite grow on quit).
        opts.add_argument("-profile")
        opts.add_argument(_os.path.abspath(profile_dir))
        _log.info("using Firefox profile in place: %s", profile_dir)
    if firefox_proxy:
        parsed = urlparse(firefox_proxy)
        if parsed.scheme not in ("http", "https"):
            raise ValueError(
                f"Firefox proxy scheme {parsed.scheme!r} unsupported: "
                "use http(s) (SOCKS5 is not wired into the Firefox prefs)")
        host, port = parsed.hostname, parsed.port
        opts.set_preference("network.proxy.type", 1)
        opts.set_preference("network.proxy.http", host)
        opts.set_preference("network.proxy.http_port", port)
        opts.set_preference("network.proxy.ssl", host)
        opts.set_preference("network.proxy.ssl_port", port)
        opts.set_preference("network.proxy.no_proxies_on",
                            "localhost, 127.0.0.1")
        _log.info("Firefox proxy: %s:%s", host, port)
    last_err = None
    for _ in range(3):
        try:
            service = FirefoxService(executable_path=geckodriver,
                                     log_output="geckodriver.log",
                                     env=service_env)
            driver = webdriver.Firefox(options=opts, service=service)
            driver.set_page_load_timeout(60)
            try:
                xpi = _build_webdriver_hide_xpi()
                # Run 103 G-B: install_addon is deprecated since
                # Selenium 4.52; install_web_extension with
                # permanent=False is the temporary install.
                driver.install_web_extension(xpi, permanent=False)
                _log.info("webdriver-hide extension installed (run 89 D)")
            except Exception as exc:  # noqa: BLE001 - best-effort
                _log.warning("webdriver-hide install failed: %s", exc)
            # Run 104 G-C: read the hide back on a real page. Raises
            # (and retries the launch) when the page loaded but the
            # hide did not take; warns and continues only when the
            # probe page itself was unreachable (inconclusive).
            _probe_webdriver_hidden(driver)
            try:
                driver.execute_script(
                    "Object.defineProperty(navigator, 'webdriver', "
                    "{get: () => undefined})"
                )
            except Exception as exc:  # noqa: BLE001 - best-effort
                _log.warning("webdriver override failed: %s", exc)
            driver._local_proxy = local_proxy
            return driver
        except Exception as e:  # noqa: BLE001 - retry, then raise
            last_err = e
            time.sleep(2)
    if local_proxy is not None:
        local_proxy.stop()
    raise RuntimeError(
        f"could not start Firefox WebDriver after 3 attempts: {last_err}")


def _with_hl(url: str, lang: str | None) -> str:
    """Append Google's ``hl`` (interface language) to a signup URL.

    ``lang`` is a BCP-47 tag (e.g. "fr-FR"); ``hl`` takes the primary
    subtag ("fr"). No-op when ``lang`` is empty or the URL already
    carries ``hl``. Pure function (run 83, coherent-locale package).
    """
    if not lang:
        return url
    from urllib.parse import urlparse, parse_qsl, urlencode, urlunparse
    parts = urlparse(url)
    query = dict(parse_qsl(parts.query))
    if "hl" in query:
        return url
    query["hl"] = lang.split("-")[0].lower()
    return urlunparse(parts._replace(query=urlencode(query)))


def _with_param(url: str, key: str, value: str) -> str:
    """Append (or replace) one query parameter, preserving the rest.

    G1 (run 516): parse_qsl keeps blank values and duplicate keys —
    the old dict() dropped blank params and collapsed duplicates,
    silently corrupting TL/dsh/continue tokens. The target key is
    replaced (all its occurrences removed, one appended at the end);
    every other pair passes through unchanged, in order. Pure
    function (run 198, skipvpage probe).
    """
    from urllib.parse import urlparse, parse_qsl, urlencode, urlunparse
    parts = urlparse(url)
    pairs = [(k, v) for k, v in
             parse_qsl(parts.query, keep_blank_values=True)
             if k != key]
    pairs.append((key, value))
    return urlunparse(parts._replace(query=urlencode(pairs)))


def _skipvpage_mode(skipvpage: str) -> str:
    """Effective skipvpage probe mode (run 198/222, audit gap 2).

    The --skipvpage flag value wins when non-empty; otherwise the
    GMAIL_FARM_SKIPVPAGE env var applies (legacy, lenient: only
    A/B/C letters survive, so a garbage env value is inert exactly
    as before). Returns the canonical subset of "ABC" ("" = probe
    off). Pure function — no browser, no network.
    """
    import os as _os
    _raw = (skipvpage or _os.environ.get("GMAIL_FARM_SKIPVPAGE", "")
            or "").upper()
    return "".join(c for c in "ABC" if c in _raw)


def _with_legacy_param(url: str) -> str:
    """Append the legacy-param rider ``gmb=exp&biz=false`` to a signup URL.

    Run 309 (H4): the only signup-URL params run282's sweep did not
    cover. They appear in a 2021-era signup URL
    (``signup/v2/webcreateaccount?service=mail&continue=...&gmb=exp
    &biz=false&flowName=GlifWebSignIn&flowEntry=SignUp``,
    trader-tools README). ``gmb`` is the Google My Business marker,
    ``biz=false`` selects the personal (non-business) flow. No-op
    when the URL already carries ``gmb`` or ``biz``. Pure function
    (run 83 style) — no browser, no network.
    """
    from urllib.parse import urlparse, parse_qsl, urlencode, urlunparse
    parts = urlparse(url)
    query = dict(parse_qsl(parts.query))
    if "gmb" in query or "biz" in query:
        return url
    query["gmb"] = "exp"
    query["biz"] = "false"
    return urlunparse(parts._replace(query=urlencode(query)))


def _legacy_param_enabled() -> bool:
    """Env gate for the H4 legacy-param rider (run 309). Default OFF."""
    import os as _os
    return _os.environ.get("GMAIL_FARM_LEGACY_PARAM") == "1"


def _has_nid_cookie(driver) -> bool:
    """Pre-flight check (run 82 finding): a cookieless signup open
    lands on unknownerror; a single Google NID cookie flips it to
    the name form. Returns True when a NID cookie for a Google
    domain is present in the current session. Best-effort — any
    error returns False instead of raising.
    """
    try:
        for cookie in driver.get_cookies():
            if cookie.get("name") == "NID" and "google" in cookie.get(
                    "domain", ""):
                return True
    except Exception:  # noqa: BLE001 - best-effort probe
        pass
    return False


# V3b navigator.webdriver hide (run 222, Probe 5 / H1). Port of the
# Firefox BiDi preload proven in run 62: a Proxy over the original
# native getter, with a brand-checking apply trap returning False,
# defined on Navigator.prototype — NOT an own property on navigator
# returning undefined (the current preload's three defects: own
# property, undefined value, arrow getter that stringifies as JS).
# Run 62 measured V3b == native on value, getter name ("get
# webdriver"), own keys, instanceof, brand-check TypeError; the only
# remaining deviation is the toString text, unclosable in JS.
# Env-gated: GMAIL_FARM_V3B_WEBDRIVER=1 enables it; unset = current
# behaviour unchanged. Live proof still needed: the verify gate
# below must log webdriver=false + no own descriptor + getter name
# "get webdriver" + toString "[native code]" on the live signup page
# before any form is filled; a FAIL means contaminated, not a clean
# negative of H1.
WEBDRIVER_HIDE_V3B = """(() => {
  const d = Object.getOwnPropertyDescriptor(
    Object.getPrototypeOf(navigator), 'webdriver');
  if (!d || !d.get) return;
  const orig = d.get;
  const g = new Proxy(orig, {
    apply: (t, thisArg, args) => {
      if (Object.prototype.toString.call(thisArg) !== '[object Navigator]') {
        throw new TypeError("'get webdriver' called on an object that does not implement interface Navigator.");
      }
      return false;
    }
  });
  Object.defineProperty(Object.getPrototypeOf(navigator), 'webdriver',
    {get: g, configurable: true});
})();"""

# The defective webdriver line carried by all three device-spoof
# scripts (iPad / iPhone / Android): same text in each, so one
# replacement covers all three in _v3b_spoof_source.
_V3B_WEBDRIVER_LINE = ("  Object.defineProperty(navigator, 'webdriver', "
                       "{ get: () => undefined, configurable: true });")


def _v3b_webdriver_enabled() -> bool:
    """True when the V3b webdriver hide is switched on (run 222 H1)."""
    import os as _os

    return _os.environ.get(
        "GMAIL_FARM_V3B_WEBDRIVER", "").strip().lower() in (
            "1", "true", "yes", "on")


def _webdriver_hide_preload_source() -> str:
    """CDP preload source for the navigator.webdriver hide.

    V3b form when GMAIL_FARM_V3B_WEBDRIVER=1, else the legacy arrow
    form shipped since run 18 (unchanged default behaviour).
    """
    if _v3b_webdriver_enabled():
        return WEBDRIVER_HIDE_V3B
    return ("Object.defineProperty(navigator, 'webdriver', "
            "{get: () => undefined, configurable: true})")


def _v3b_spoof_source(spoof: str) -> str:
    """Device-spoof source with the V3b webdriver hide substituted.

    The iPad/iPhone/Android spoof scripts each carry the defective
    webdriver line and are installed AFTER the create_driver preload,
    so they would re-shadow the prototype hide with an own-property
    undefined. When V3b is on, swap that line for the V3b snippet;
    when off, return the spoof unchanged.
    """
    if not _v3b_webdriver_enabled():
        return spoof
    return spoof.replace(_V3B_WEBDRIVER_LINE, WEBDRIVER_HIDE_V3B)


_V3B_VERIFY_SCRIPT = """return (() => {
  const d = Object.getOwnPropertyDescriptor(navigator, 'webdriver');
  const pd = Object.getOwnPropertyDescriptor(
    Object.getPrototypeOf(navigator), 'webdriver');
  const g = pd ? pd.get : null;
  return {
    value: navigator.webdriver,
    own: !!d,
    getter_name: g ? g.name : null,
    tostring_native: g ? Function.prototype.toString.call(g)
      .indexOf('[native code]') !== -1 : false,
    is_function: g ? (g instanceof Function) : false
  };
})();"""


def _verify_webdriver_hide_v3b(driver) -> tuple[bool, dict]:
    """In-page verification of the V3b hide (run 222 H1 gate).

    Must run on the live signup page BEFORE any form is filled.
    Returns (ok, probe): ok is True only when webdriver is False,
    no own-property descriptor exists on navigator, the prototype
    getter is named "get webdriver" and stringifies with
    "[native code]". ``is_function`` is reported but NOT gating:
    run 62 §5 proved the execute_script harness lies about
    instanceof/getPrototypeOf (false even for the untouched native
    getter), so it is informational only. Never raises — a probe
    failure returns (False, {"error": ...}). A False result means
    the attempt is CONTAMINATED (hide did not take), not a clean
    negative of H1.
    """
    try:
        probe = driver.execute_script(_V3B_VERIFY_SCRIPT)
    except Exception as exc:  # noqa: BLE001 - probe is best-effort
        return False, {"error": f"{type(exc).__name__}: {exc}"}
    if not isinstance(probe, dict):
        return False, {"error": f"probe returned {type(probe).__name__}"}
    ok = (probe.get("value") is False and probe.get("own") is False
          and probe.get("getter_name") == "get webdriver"
          and probe.get("tostring_native") is True)
    return ok, probe


def _version_number(text: str) -> str:
    """First dotted-quad version token in `text`, or "".

    "Google Chrome for Testing 158.0.8127.36" -> "158.0.8127.36".
    """
    for tok in (text or "").replace(",", " ").split():
        parts = tok.split(".")
        if len(parts) == 4 and all(p.isdigit() for p in parts):
            return tok
    return ""


def _installed_chrome_version(binary_path: str) -> str:
    """Version of the Chrome binary at `binary_path`, or "".

    Runs `<binary> --version` locally (no network, no Google
    contact). Used to pin ChromeDriver to the installed Chrome:
    a bare ChromeDriverManager() resolves LATEST stable, which
    mismatches a pinned chrome-for-testing binary and fails every
    session creation with HTTP 500 (proven live Dec 11 12:50 CET:
    driver 159 vs Chrome 158.0.8127.36).
    """
    import subprocess

    try:
        out = subprocess.run([binary_path, "--version"],
                             capture_output=True, text=True, timeout=15)
    except Exception:  # noqa: BLE001 - binary missing / not runnable
        return ""
    if out.returncode != 0:
        return ""
    return _version_number(out.stdout or "")


def create_driver(proxy: str | None = None, headless: bool = True,
                  device: str = "desktop", profile_dir: str | None = None,
                  timezone: str | None = None, engine: str = "chrome",
                  proxy_mode: str = "direct",
                  lang: str | None = None,
                  *, google_contact: bool = True,
                  enable_performance_log: bool = False):
    """Build an anti-detection Chrome WebDriver instance (3 tries).

    ``proxy`` is an optional http(s) proxy URL (the CLI --proxy
    flag). ``headless`` defaults to True: a farm runs on servers with
    no display, and modern headless Chrome passes BotGuard; pass
    False to watch the browser (needs a display). ``device`` is
    'desktop' (default: Chrome's real UA + matching hints, random
    window size — no UA spoof since run 18), 'ipad-mini' (the iPad Mini profile from
    google-qr-sms-helper: iPad UA, 768x1024 touch viewport, CDP
    UA/navigator/touch overrides, and an attempt to stop Chrome
    sending Sec-CH-UA headers at all) or 'android-phone' (Pixel 8 /
    Android 14 Chrome UA, 412x915 touch viewport, Android-consistent
    Sec-CH-UA metadata — a real Android Chrome sends those headers).

    Proxy handling: when the proxy URL carries credentials
    (``http://user:pass@host:port``), Chrome is NOT given the
    credentialed URL — Chrome silently ignores
    ``--proxy-server`` with embedded credentials (proven by its own
    net log: ``proxy_chain: [direct://]``) and the ``https_proxy``
    env var is only picked up intermittently. Instead a tiny local
    forwarding proxy (``gmail_farm.local_proxy``) is started on
    127.0.0.1 and Chrome is pointed at it with no credentials; the
    local proxy adds ``Proxy-Authorization`` upstream. The local
    proxy is attached to the driver as ``driver._local_proxy`` and
    must be stopped with :func:`close_driver`.

    ``profile_dir`` is a persistent Chrome profile directory
    (``--user-data-dir``). When set, cookies/history survive across
    attempts, so the profile warms up over time (the ytgm aging
    idea) instead of starting fresh every time. When unset, Chrome
    uses a fresh temporary profile per attempt.

    ``timezone`` (run 76, locale/geo alignment): an IANA timezone id
    (e.g. "America/New_York") that must match the egress IP's
    country — the VM runs UTC while the exit IP geolocates to the
    US, a 5 h discrepancy Google's risk check can see via
    ``Intl.DateTimeFormat().resolvedOptions().timeZone``. When set,
    Chrome gets ``--lang=en-US`` and a CDP
    ``Emulation.setTimezoneOverride`` so JS reports the exit IP's
    zone instead of the VM's. Empty = no override.

    ``lang`` (run 83, coherent-locale package): a BCP-47 tag
    (e.g. "fr-FR") that overrides the ``--lang=en-US`` default
    above and adds ``hl=<primary>`` to the signup entry URL, so
    browser language, signup-page language and timezone can all
    agree with a francophone exit IP.

    ``engine`` (run 79): 'chrome' (default) or 'firefox'. Firefox
    is the only engine that survives the Cameroon mobile proxy
    (Chrome gets ERR_CONNECTION_RESET through it — runs 42/72/77;
    Firefox loads accounts.google.com — run 78 transport probe).
    Device spoofs are Chrome-only and are ignored on Firefox;
    ``lang`` and ``timezone`` are honored there too since run 96
    (see :func:`_create_firefox_driver`).

    ``proxy_mode`` (run 80): 'direct' (default) or 'mitm'. With
    'mitm' (Chrome only) the proxy is reached through a local MITM
    forwarder (:mod:`gmail_farm.mitm_proxy`) that re-originates the
    upstream TLS with a small classical ClientHello — the only way
    Chrome survives the Cameroon mobile proxy (run 79 transport
    probe: direct Chrome -> ERR_CONNECTION_RESET, MITM Chrome ->
    full Google sign-in page). Chrome gets
    --ignore-certificate-errors because the forwarder terminates
    TLS with a self-signed per-host certificate.

    ``google_contact`` (three-gate guard, run 298): when True
    (default) all three gates are enforced before the driver is
    built — :func:`guard_gates.enforce_gates` exits 2 when any gate
    is red, stale, unverifiable, or the dormancy floor has not
    been reached. Pass False ONLY for drivers that never touch a
    Google host (stealth_check / probe_fingerprint local pages,
    the Yandex-only probe). Default True is fail-closed: a new
    caller that forgets the flag is guarded, not exempt.

    ``enable_performance_log`` (DICE probe, run 518): when True,
    Chrome starts with ``goog:loggingPrefs`` performance ALL, so
    ``driver.get_log("performance")`` returns CDP network events.
    Without it the performance log is empty and a header-observing
    probe can never see anything. Opt-in only — the farm engine
    never needs it, so the default is False.
    """
    if google_contact:
        try:
            from guard_gates import enforce_gates as _enforce_gates
        except ImportError:
            import sys as _sys
            print("gates guard: BLOCKED — guard_gates.py not "
                  "importable (run from the gmail-farm clone root); "
                  "refusing to contact Google without the three-gate "
                  "guard", file=_sys.stderr, flush=True)
            raise SystemExit(2)
        _enforce_gates()
    _require_selenium()
    if proxy_mode not in ("direct", "mitm"):
        raise ValueError(f"unknown proxy mode: {proxy_mode!r}")
    if engine == "firefox":
        if proxy_mode == "mitm":
            raise ValueError("proxy_mode 'mitm' is Chrome-only; "
                             "Firefox reaches the Cameroon proxy directly")
        return _create_firefox_driver(proxy, headless, profile_dir,
                                      device, lang, timezone)
    if engine != "chrome":
        raise ValueError(f"unknown browser engine: {engine!r}")
    from selenium import webdriver
    from selenium.webdriver.chrome.options import Options as ChromeOptions
    from selenium.webdriver.chrome.service import Service as ChromeService
    from webdriver_manager.chrome import ChromeDriverManager

    # No proxy given: take the system proxy from the environment.
    # Chrome needs --proxy-server explicitly (see _env_proxy).
    proxy = proxy or _env_proxy()
    local_proxy = None
    chrome_proxy = proxy
    mitm_active = False
    if proxy and proxy_mode == "mitm":
        # MITM mode (run 80): Chrome cannot speak to the Cameroon
        # mobile proxy directly (ERR_CONNECTION_RESET — the
        # middlebox rejects Chrome's ClientHello). Route through a
        # local forwarder that re-originates TLS with a small
        # classical ClientHello (run 79 transport probe).
        from gmail_farm.mitm_proxy import MitmProxy
        local_proxy = MitmProxy(proxy).start()
        chrome_proxy = local_proxy.proxy_url
        mitm_active = True
        _log.info("MITM proxy on %s for upstream %s",
                  local_proxy.proxy_url, proxy)
    elif proxy:
        from urllib.parse import urlparse
        parsed = urlparse(proxy)
        if parsed.username is not None:
            # Authenticated upstream: route through a local proxy
            # that adds Proxy-Authorization, so Chrome never sees
            # the credentials (it ignores them in --proxy-server).
            from gmail_farm.local_proxy import LocalAuthProxy
            local_proxy = LocalAuthProxy(proxy).start()
            chrome_proxy = local_proxy.proxy_url
            _log.info("local auth proxy on %s for upstream %s",
                      local_proxy.proxy_url,
                      f"{parsed.scheme}://{parsed.hostname}:{parsed.port}")
    if device == "ipad-mini":
        ua_string, (width, height) = IPAD_MINI_UA, IPAD_MINI_WINDOW
    elif device == "android-phone":
        ua_string, (width, height) = ANDROID_PHONE_UA, ANDROID_PHONE_WINDOW
    else:
        # Desktop: no UA spoof (run 18) — Chrome sends its real
        # Linux UA + matching hints; only the window size varies.
        ua_string, (width, height) = None, random.choice(
            DESKTOP_WINDOW_SIZES)
    options = ChromeOptions()
    # Chrome in a nonstandard location (e.g. /opt/meta-chromium/chrome
    # on this VM, or a portable install): let the user point at it
    # with GMAIL_FARM_CHROME_BIN / CHROME_BIN. Without this,
    # ChromeDriver only looks in the standard install locations and
    # the session fails with "Chrome instance exited".
    import os as _os
    chrome_bin = (_os.environ.get("GMAIL_FARM_CHROME_BIN")
                  or _os.environ.get("CHROME_BIN") or "").strip()
    if chrome_bin:
        options.binary_location = chrome_bin
        _log.info("using Chrome binary from env: %s", chrome_bin)
    # Pin ChromeDriver to the installed Chrome version (run 515):
    # a bare ChromeDriverManager() resolves LATEST stable, which
    # mismatches a pinned chrome-for-testing binary and fails every
    # session with HTTP 500. Without an env binary the driver
    # resolves latest, matching a standard auto-updating Chrome.
    chrome_version = (_installed_chrome_version(chrome_bin)
                      if chrome_bin else "")
    if chrome_version:
        _log.info("pinning ChromeDriver to installed Chrome %s",
                  chrome_version)
    if chrome_bin and not chrome_version:
        # Finding 5 (two-step audit, Dec 11): a silent fallback to
        # latest here is exactly the Dec 11 12:50 failure mode
        # (driver 159 vs Chrome 158, HTTP 500 on every session
        # creation). When the operator points at a binary, a
        # version-read failure means the binary is broken — fail
        # fast with the cause instead of dying later as HTTP 500.
        raise RuntimeError(
            "cannot determine Chrome version from "
            f"{chrome_bin!r} (`<binary> --version` failed); refusing "
            "silent fallback to latest ChromeDriver")
    for flag in CHROME_FLAGS:
        options.add_argument(flag)
    if mitm_active:
        # The MITM forwarder terminates Chrome's TLS with a
        # self-signed per-host certificate (run 79 probe).
        options.add_argument("--ignore-certificate-errors")
    if profile_dir:
        options.add_argument(f"--user-data-dir={profile_dir}")
    if device == "ipad-mini":
        # A real iPad Safari sends no Sec-CH-UA headers; stop Chrome
        # sending its desktop ones (best-effort: the flag may not
        # exist in every Chrome version, and the CDP metadata
        # override below covers the rest).
        options.add_argument("--disable-features=UserAgentClientHint")
    if headless:
        options.add_argument("--headless=new")
    if chrome_proxy:
        options.add_argument(f"--proxy-server={chrome_proxy}")
    if lang:
        # Coherent-locale package (run 83): an explicit language
        # overrides the timezone default — fr-FR + Africa/Douala
        # must agree instead of contradicting each other.
        options.add_argument(f"--lang={lang}")
        _lang_for_prefs = lang
    elif timezone:
        # Locale/geo alignment (run 76): the exit IP is US, so the
        # browser must look US — en-US language + the exit zone.
        options.add_argument("--lang=en-US")
        _lang_for_prefs = "en-US"
    else:
        _lang_for_prefs = None
    if _lang_for_prefs:
        # Run 87: a warmed profile's stored locale (Preferences
        # intl.selected_languages) silently beats --lang — the Dec 7
        # preflight showed navigator.language stuck at en-US with
        # --lang=fr-FR on profiles/vm-warm1. The prefs capability
        # overrides the stored value for the session.
        accept = _lang_for_prefs
        if "-" in _lang_for_prefs:
            accept = f"{_lang_for_prefs},{_lang_for_prefs.split('-')[0]}"
        options.add_experimental_option(
            "prefs", {"intl.accept_languages": accept})
    options.add_argument(f"--window-size={width},{height}")
    if ua_string:
        options.add_argument(f"--user-agent={ua_string}")
    options.add_experimental_option("excludeSwitches", ["enable-automation"])
    options.add_experimental_option("useAutomationExtension", False)
    if enable_performance_log:
        # DICE probe (run 518): driver.get_log("performance") is
        # empty unless Chrome starts with performance logging
        # enabled — without this the DICE header is unobservable
        # and _dice_header_seen can only ever return False.
        options.set_capability("goog:loggingPrefs",
                               {"performance": "ALL"})

    last_err = None
    for _ in range(3):
        try:
            manager = (ChromeDriverManager(driver_version=chrome_version)
                       if chrome_version else ChromeDriverManager())
            service = ChromeService(manager.install())
            driver = webdriver.Chrome(service=service, options=options)
            driver.set_page_load_timeout(60)
            driver.execute_script(
                _webdriver_hide_preload_source())
            # Persistent webdriver override for ALL devices (run 18):
            # the one-shot execute_script above only patches the
            # initial about:blank — every navigation creates a fresh
            # navigator with webdriver=true again. This CDP script
            # runs before page scripts on EVERY new document.
            try:
                driver.execute_cdp_cmd("Page.enable", {})
                driver.execute_cdp_cmd(
                    "Page.addScriptToEvaluateOnNewDocument",
                    {"source": _webdriver_hide_preload_source()})
            except Exception as exc:  # noqa: BLE001 - best-effort
                _log.warning("webdriver override failed: %s", exc)
            if device == "ipad-mini":
                _apply_ipad_mini_profile(driver)
            elif device == "android-phone":
                _apply_android_phone_profile(driver)
            else:
                # Desktop: CDP UA + hints override (run 19) — kills
                # the "HeadlessChrome" UA and aligns brands to 158.
                _apply_desktop_stealth(driver)
                # H14 (run 341): read the spoofed fingerprint back
                # on a real page when the spoof is switched on; a
                # silent no-take invalidates the probe, not the run.
                if _fingerprint_spoof_enabled():
                    _probe_fingerprint_spoofed(driver)
            if timezone:
                # Locale/geo alignment (run 76): override the JS
                # timezone so it matches the egress IP's zone
                # instead of the VM's UTC. Best-effort: a bad id
                # must not kill the driver.
                try:
                    driver.execute_cdp_cmd(
                        "Emulation.setTimezoneOverride",
                        {"timezoneId": timezone})
                    _log.info("timezone override: %s", timezone)
                except Exception as exc:  # noqa: BLE001
                    _log.warning("timezone override failed: %s", exc)
            driver._local_proxy = local_proxy
            return driver
        except Exception as e:  # noqa: BLE001 - retry, then raise
            last_err = e
            time.sleep(2)
    if local_proxy is not None:
        local_proxy.stop()
    raise RuntimeError(
        f"could not start Chrome WebDriver after 3 attempts: {last_err}")


def close_driver(driver):
    """Quit a driver from :func:`create_driver` and stop its local
    auth proxy (if any). Always use this instead of ``driver.quit()``
    so no localhost proxy is left listening after the attempt."""
    try:
        driver.quit()
    finally:
        local_proxy = getattr(driver, "_local_proxy", None)
        if local_proxy is not None:
            local_proxy.stop()


def human_typing(element, text, delay_range=(0.05, 0.18)):
    """Type with human-like random per-keystroke delays.

    Robustness (learned live 2026-11-22): the username field
    sometimes is not interactable when first found (page still
    transitioning) — two attempts died with
    ElementNotInteractableException. And a JS value-set fallback
    silently breaks Google's form state (the field shows the text
    but the form never accepts it, looping on the username page
    for all 8 steps — Sophia Wilson, 2026-11-22). So: retry real
    keystrokes first (wait + retry, then ActionChains click +
    type); JS value-setting is the last resort, and the value is
    verified afterwards either way.
    """
    from selenium.webdriver.common.action_chains import ActionChains

    last_exc = None
    for _attempt in range(3):
        try:
            if _attempt > 0:
                try:
                    element.clear()
                except Exception:  # noqa: BLE001 - typing overwrites below
                    pass
            for char in text:
                element.send_keys(char)
                time.sleep(random.uniform(*delay_range))
            if (element.get_attribute("value") or "") == text:
                return
        except Exception as exc:  # noqa: BLE001 - retry below
            last_exc = exc
        time.sleep(1.0)
        try:
            ActionChains(element.parent).move_to_element(
                element).click().perform()
        except Exception:  # noqa: BLE001 - retry the keystrokes
            pass
    # Last resort: JS value + input/change events.
    try:
        element.parent.execute_script(
            "arguments[0].value = arguments[1]; "
            "arguments[0].dispatchEvent(new Event('input', "
            "{bubbles: true})); "
            "arguments[0].dispatchEvent(new Event('change', "
            "{bubbles: true}));",
            element, text)
        if (element.get_attribute("value") or "") == text:
            return
    except Exception:  # noqa: BLE001 - report the original failure
        pass
    if last_exc is not None:
        raise last_exc
    raise RuntimeError(f"could not type into field (value mismatch)")


def human_click(driver, element):
    """Click with human-like mouse motion + pauses."""
    from selenium.webdriver.common.action_chains import ActionChains

    ActionChains(driver).move_to_element(element).pause(
        random.uniform(0.2, 0.5)).click().perform()
    time.sleep(random.uniform(0.5, 1.2))


def _is_error_page(driver):
    """True when Chrome is showing its network-error interstitial
    instead of the requested page (a transient proxy/egress blip —
    the page body is Chrome's "This site can't be reached" text
    with an ERR_ code). The signup form is never an error page, so
    this is safe to use as a retry signal."""
    try:
        title = (driver.title or "").lower()
        body = driver.find_element("tag name", "body").text.lower()
    except Exception:  # noqa: BLE001 - no readable page at all
        return False
    # Chrome's error page uses a curly apostrophe in "can't"
    # (U+2019); normalise it before matching, or the check below
    # silently never fires.
    title = title.replace("\u2019", "'").replace("\u2018", "'")
    body = body.replace("\u2019", "'").replace("\u2018", "'")
    if "can't be reached" in title or "can't be reached" in body:
        return True
    # Any ERR_ code (ERR_TUNNEL_CONNECTION_FAILED,
    # ERR_NO_SUPPORTED_PROXIES, ...) is Chrome's error page — a
    # real Google page never contains one.
    if "err_" in body or "err_" in title:
        return True
    return False


def _load_page(driver, url, tries=3):
    """Load a URL, retrying when Chrome shows a network-error page
    (transient proxy/egress blip). Returns True when the page loaded
    (not an error page)."""
    for attempt in range(tries):
        try:
            driver.get(url)
        except Exception:  # noqa: BLE001 - retry below
            pass
        time.sleep(2)
        if not _is_error_page(driver):
            return True
        _log.warning("page load %d/%d showed a network-error page; "
                     "retrying %s", attempt + 1, tries, url)
        time.sleep(3)
    return False


def warm_up_session(driver, deep: bool = False):
    """Visit neutral sites before any Google signup URL, so the
    session has history and cookies like a real browsing session.

    ``deep`` runs the ytgm-style warm-up: a few Google searches
    (with a scroll), YouTube, Maps and News. Only useful with a
    persistent profile (``--profile-dir``) — without one the
    history is discarded when Chrome quits, so deep warm-up is
    skipped then. Best-effort: a failed site never aborts the
    attempt."""
    from urllib.parse import quote_plus
    for site in WARM_UP_SITES:
        try:
            driver.get(site)
            time.sleep(random.uniform(1.5, 3.0))
        except Exception:  # noqa: BLE001 - warm-up is best-effort
            pass
    if not deep:
        return
    for query in WARM_UP_SEARCHES:
        try:
            driver.get("https://www.google.com/search?q="
                       + quote_plus(query))
            time.sleep(random.uniform(3, 5))
            driver.execute_script(
                "window.scrollTo(0, document.body.scrollHeight * 0.5);")
            time.sleep(random.uniform(1, 2))
        except Exception:  # noqa: BLE001 - warm-up is best-effort
            pass
    for site, dwell in WARM_UP_DEEP_SITES:
        try:
            driver.get(site)
            time.sleep(dwell + random.uniform(0, 2))
        except Exception:  # noqa: BLE001 - warm-up is best-effort
            pass


def _smart_find(driver, selectors, timeout=5):
    """Try multiple (by, value) selectors; return the first element
    found, or None. ``by`` is 'id', 'xpath', 'name' or 'css'."""
    from selenium.webdriver.common.by import By
    from selenium.webdriver.support import expected_conditions as EC
    from selenium.webdriver.support.ui import WebDriverWait

    by_map = {"id": By.ID, "xpath": By.XPATH,
              "name": By.NAME, "css": By.CSS_SELECTOR}
    for by, value in selectors:
        try:
            return WebDriverWait(driver, timeout).until(
                EC.presence_of_element_located((by_map[by], value)))
        except Exception:  # noqa: BLE001 - try the next selector
            pass
    return None


def _smart_find_visible(driver, selectors, timeout=5):
    """Like _smart_find, but only returns a VISIBLE element. Typing
    into a merely-present element fails when Google's page has a
    hidden duplicate input (seen live 2026-11-22: the username step
    found a present-but-hidden input twice in a row and died with
    ElementNotInteractableException). Detection-only lookups keep
    using _smart_find; anything that gets typed into uses this."""
    from selenium.webdriver.common.by import By
    from selenium.webdriver.support import expected_conditions as EC
    from selenium.webdriver.support.ui import WebDriverWait

    by_map = {"id": By.ID, "xpath": By.XPATH,
              "name": By.NAME, "css": By.CSS_SELECTOR}
    for by, value in selectors:
        try:
            return WebDriverWait(driver, timeout).until(
                EC.visibility_of_element_located((by_map[by], value)))
        except Exception:  # noqa: BLE001 - try the next selector
            pass
    return None


def _find_visible_robust(driver, selectors, timeout=20, poll=0.25):
    """Robust visible-field find (Antigravity pattern, adapted live
    2026-12-01 from its mock-signup helper). Tries EVERY selector on
    each poll tick instead of waiting the full timeout per selector,
    so a late-rendered field is found as soon as ANY locator matches.
    Catches NoSuchElement/Stale per locator so a missing primary
    falls through immediately. Returns the first visible+enabled
    element, or None after ``timeout``. This replaces the old
    3x-retry loop for the username step, which died with
    'username field not found' (attempt 16, Dec 1 12:43 run) when the
    field rendered late and each locator burned a full 5s wait."""
    from selenium.common.exceptions import (
        NoSuchElementException, StaleElementReferenceException)
    from selenium.webdriver.common.by import By
    from selenium.webdriver.support.ui import WebDriverWait

    by_map = {"id": By.ID, "xpath": By.XPATH,
              "name": By.NAME, "css": By.CSS_SELECTOR}
    mapped = [(by_map[by], value) for by, value in selectors]
    deadline = time.monotonic() + timeout

    def _predicate(drv):
        for by, value in mapped:
            try:
                el = drv.find_element(by, value)
            except (NoSuchElementException,
                    StaleElementReferenceException):
                continue
            try:
                if el.is_displayed() and el.is_enabled():
                    return el
            except StaleElementReferenceException:
                continue
        return False

    try:
        return WebDriverWait(driver, timeout,
                             poll_frequency=poll).until(_predicate)
    except Exception:  # noqa: BLE001 - timeout or driver error
        return None


def _fill_field_smart(driver, element, value):
    """Fill a field with fallbacks: human typing (real keystrokes
    with per-key delays), then bulk send_keys, then JS value +
    input/change events, then ActionChains click + type."""
    try:
        human_typing(element, value)
        return True
    except Exception:  # noqa: BLE001 - try the next strategy
        pass
    try:
        element.clear()
        element.send_keys(value)
        return True
    except Exception:  # noqa: BLE001 - try the next strategy
        pass
    try:
        driver.execute_script(
            "arguments[0].value = arguments[1]; "
            "arguments[0].dispatchEvent(new Event('input', "
            "{bubbles: true})); "
            "arguments[0].dispatchEvent(new Event('change', "
            "{bubbles: true}));",
            element, value)
        return True
    except Exception:  # noqa: BLE001 - try the next strategy
        pass
    try:
        from selenium.webdriver.common.action_chains import ActionChains

        ActionChains(driver).move_to_element(element).click().send_keys(
            value).perform()
        return True
    except Exception:  # noqa: BLE001 - all strategies failed
        return False


def _click_next(driver):
    """Click the Next / Continue button (several selector fallbacks)."""
    from selenium.webdriver.common.by import By
    from selenium.webdriver.support import expected_conditions as EC
    from selenium.webdriver.support.ui import WebDriverWait

    for xpath in NEXT_BUTTON_SELECTORS:
        try:
            btn = WebDriverWait(driver, 5).until(
                EC.element_to_be_clickable((By.XPATH, xpath)))
            # Think-time: a human reads the page before Next.
            time.sleep(random.uniform(0.8, 2.0))
            # Human-like click (run 39 helper: JS clicks carry no
            # cursor coordinates — a bot tell Google's signup JS
            # checks). JS click stays as fallback.
            try:
                human_click(driver, btn)
            except Exception:  # noqa: BLE001 - JS fallback below
                driver.execute_script("arguments[0].click();", btn)
            time.sleep(1.5)
            return True
        except Exception:  # noqa: BLE001 - try the next selector
            pass
    return False


def _try_skip_phone(driver):
    """Try to skip phone verification (Skip / Not now). True ONLY when
    a skip button was clicked AND the page actually advanced (URL or
    body changed). A click that changes nothing is NOT a skip — the
    QR-verification page has elements that match a skip selector but
    do nothing when clicked. The absence of a phone field does NOT
    mean we are through (it may be a QR wall instead); the caller
    must verify creation separately."""
    from selenium.webdriver.common.by import By
    from selenium.webdriver.support import expected_conditions as EC
    from selenium.webdriver.support.ui import WebDriverWait

    for xpath in SKIP_PHONE_SELECTORS:
        try:
            btn = WebDriverWait(driver, 2).until(
                EC.element_to_be_clickable((By.XPATH, xpath)))
        except Exception:  # noqa: BLE001 - try the next selector
            continue
        before_url = driver.current_url or ""
        try:
            before_body = driver.find_element(By.TAG_NAME, "body").text[:200]
        except Exception:  # noqa: BLE001 - body text is best-effort
            before_body = ""
        try:
            human_click(driver, btn)
        except Exception:  # noqa: BLE001 - JS fallback below
            try:
                driver.execute_script("arguments[0].click();", btn)
            except Exception:  # noqa: BLE001 - try the next selector
                continue
        time.sleep(2)
        after_url = driver.current_url or ""
        try:
            after_body = driver.find_element(By.TAG_NAME, "body").text[:200]
        except Exception:  # noqa: BLE001 - body text is best-effort
            after_body = ""
        if after_url != before_url or after_body != before_body:
            return True
    return False


# Recovery-email markers (run 182): the kocpc-style phone-optional
# page variant (single anecdote, run 106 §B3, author says it stopped
# working — NEVER observed in any run) marks the phone OPTIONAL and
# offers a recovery-email field instead of demanding a number. The
# markers are the page text that proves the variant; the field
# presence is the second check. French forms included because the
# Dec-8 mint runs in fr-FR.
RECOVERY_EMAIL_MARKERS = (
    "recovery email",
    "recovery e-mail",
    "email de récupération",
    "adresse e-mail de récupération",
    "adresse email de récupération",
)
# "Optional" next to the phone field is what makes the variant
# phone-optional rather than a phone demand (Google's English pages
# write "(optional)"; French writes "(facultatif)").
OPTIONAL_MARKERS = ("optional", "facultatif")


def _try_recovery_email(driver, recovery_address: str) -> bool:
    """Fill a recovery-email field on a phone-optional page and submit.

    Run 182 (run 178 §4.3): if Google ever shows the kocpc-style
    variant — phone marked optional, recovery-email field offered —
    the current tree misreports it as a phone wall: _try_skip_phone
    looks only for Skip / Not now and there is no recovery-email
    filler anywhere in the main loop. This fills the recovery field
    with ``recovery_address`` (the existing-email inbox — the tool
    can read its IMAP, so a code Google sends there is retrievable)
    and submits.

    True ONLY when a recovery-email field was filled AND submitted
    AND the page actually advanced (URL or body changed) — the same
    advance check _try_skip_phone uses. False when there is no
    recovery address, no recovery/optional marker in the page text,
    no email field, a phone-number field is present WITHOUT an
    optional marker (a real phone demand — never touch it), or the
    page does not advance after submit. Never fills a phone field,
    never supplies a number.
    """
    if not recovery_address:
        return False
    from selenium.webdriver.common.by import By
    try:
        body = driver.find_element(By.TAG_NAME, "body").text or ""
    except Exception:  # noqa: BLE001 - no body text, no variant
        return False
    lowered = body.lower()
    has_recovery_marker = any(m in lowered
                              for m in RECOVERY_EMAIL_MARKERS)
    has_optional_marker = any(m in lowered for m in OPTIONAL_MARKERS)
    if not (has_recovery_marker or has_optional_marker):
        return False
    if (_smart_find(driver, PHONE_NUMBER_FIELD_SELECTORS, timeout=2)
            is not None and not has_optional_marker):
        return False
    field = _find_visible_robust(
        driver, EXISTING_EMAIL_FIELD_SELECTORS, timeout=10)
    if field is None:
        return False
    before_url = driver.current_url or ""
    before_body = body[:200]
    try:
        field.clear()
    except Exception:  # noqa: BLE001 - typing overwrites
        pass
    human_typing(field, recovery_address)
    if not _click_next(driver):
        return False
    time.sleep(2)
    after_url = driver.current_url or ""
    try:
        after_body = driver.find_element(By.TAG_NAME, "body").text[:200]
    except Exception:  # noqa: BLE001 - body text is best-effort
        after_body = ""
    return after_url != before_url or after_body != before_body


# ------------------------------------------------------------------ QR wall
# Google's crossflow verification page shows a QR code to scan with a
# real phone and has no Skip button and no phone-number field. The
# QR-pause flow saves that code to a file, waits for the user to scan
# it on their own phone, and resumes when they confirm. The QR element
# selectors are tried in order; a plain <img> with a data: URI, a
# <canvas> (toDataURL), or an <img> served from a URL are all handled.
# If no QR element is found, the fallback is a full-page screenshot —
# the QR is still readable from that file.
QR_ELEMENT_SELECTORS = [
    ("xpath", "//canvas"),
    ("xpath", "//img[contains(translate(@alt, 'ABCDEFGHIJKLMNOPQRSTUVWXYZ', "
              "'abcdefghijklmnopqrstuvwxyz'), 'qr')]"),
    ("xpath", "//img[contains(@src, 'data:image')]"),
    ("xpath", "//img[contains(@src, 'chart.googleapis') or "
              "contains(@src, '/qr') or contains(@src, 'qr-code') "
              "or contains(@src, 'qr_code')]"),
    ("xpath", "//*[@aria-label and contains(translate(@aria-label, "
              "'ABCDEFGHIJKLMNOPQRSTUVWXYZ', 'abcdefghijklmnopqrstuvwxyz'), "
              "'qr')]"),
]

QR_DIR_NAME = "qr_codes"


# Verify-page "Try Again" selectors (run 403, T402-1). Primary pins
# the button by both its jsname and its label (run 402 §1: the only
# actionable button on the verify page is <button jsname="LgbsSe">
# whose inner span reads "Try Again"); fallback is the text-only
# selector run 183 used, in case Google drops the jsname.
VERIFY_RETRY_SELECTORS = [
    "//button[@jsname='LgbsSe'][.//span[contains(text(), 'Try Again')]]",
    "//button[contains(., 'Try Again')]",
]

# MTflnb SMS-pair pattern (run 403): same shape as
# gmail_farm/sms_gateway.py _SMS_PAIR_RE, generalised to any 4-6 digit
# short code (observed: 244444, 96831 — run 402 §3). The MTflnb
# response body carries ["<code>","Send this message without
# editing. (<token>)"].
_VERIFY_SMS_PAIR_PATTERN = (
    r'\[\s*"(\d{4,6})"\s*,\s*"Send this message without editing\.?\s*\(([^)]+)\)"\s*\]')


def _extract_verify_short_code(body):
    """Return (short_code, token) from an MTflnb response body.

    Run 403: pure function, no driver. (None, None) when the body has
    no SMS pair — the caller treats that as "unparseable", never as a
    code. The token is returned for comparison only and must never be
    logged.
    """
    if not body:
        return (None, None)
    import re as _re
    _m = _re.search(_VERIFY_SMS_PAIR_PATTERN, str(body))
    if _m:
        return (_m.group(1), _m.group(2))
    return (None, None)


def _classify_verify_retry(pre_pair, post_pair, new_mtflnb, navigated):
    """Classify one Try Again click (run 403, T402-1).

    Each pair is (short_code, token) from one MTflnb response. The
    short code alone is NOT the comparison: it is Google's regional
    number (244444 for ella, 96831 for james — run 402 §3), so the
    same code with a different token is still a freshly armed send.
    "retry-live": a NEW MTflnb call returned a DIFFERENT (code, token)
    pair — the retry loop re-armed the send. "same-code": a new MTflnb
    call returned the IDENTICAL pair — the loop re-fired but nothing
    changed. "no-new-rpc": no MTflnb call fired after the click — dead
    loop. "navigated": the click left devicephoneverification —
    unexpected, needs a human look (creation is NOT claimed here).
    "unknown": a new MTflnb call fired but either pair did not parse —
    read the saved netlog.
    """
    if navigated:
        return "navigated"
    if not new_mtflnb:
        return "no-new-rpc"
    if pre_pair[0] and post_pair[0] and pre_pair != post_pair:
        return "retry-live"
    if pre_pair[0] and post_pair[0] and pre_pair == post_pair:
        return "same-code"
    return "unknown"


def _try_verify_retry(driver, identity):
    """Click the verify page's "Try Again" button ONCE and classify it.

    Run 403 (T402-1; supersedes staged run 183 + run 250 — do NOT
    stack them: same helper name and call site, so applying both fails
    loudly at patch time instead of double-clicking live). Run 402 §1
    proved the verify page's only actionable control is "Try Again"
    and no code path ever clicks it in the live tree; run 183 staged
    the click (8 s wait, verify-retry- dump) and run 250 staged a
    pre-click netlog hook + 60 s wait on top of it. This helper folds
    both into one self-contained implementation against HEAD: it reads
    the pre-click netlog (the consent probe's hook already captured the
    Send SMS MTflnb call), installs the netlog hook ONLY if absent —
    reinstalling would wipe window.__netlog and double-wrap fetch —
    clicks once, waits 2 s + 6 s (run 183's 8 s total; run 60 killed
    any longer wait), then classifies the outcome from the short code
    before/after (see _classify_verify_retry).

    Always returns (url, body, outcome) — never None — so the caller
    can log the outcome even when the button is absent ("no-button"),
    the click fails ("click-failed"), or the page is not a
    devicephoneverification page ("wrong-page"). One click only; no
    number is entered (no input exists on the page), no SMS is sent,
    no payment. The dump uses a distinct "verify-retry-" prefix and
    the netlog a distinct "netlog-verify-retry-" prefix, so neither
    overwrites the pre-click "verify-" / "netlog-" files.
    """
    def _read_body():
        try:
            return driver.find_element("tag name", "body").text[:300]
        except Exception:  # noqa: BLE001 - body text is best-effort
            return ""

    def _read_netlog():
        try:
            _entries = driver.execute_script(
                "return window.__netlog || []")
            return list(_entries or [])
        except Exception:  # noqa: BLE001 - netlog is best-effort
            return []

    def _is_mtflnb(_entry):
        return ("MTflnb" in str(_entry.get("url", ""))
                or "MTflnb" in str(_entry.get("body", "")))

    _url_now = driver.current_url or ""
    _body_now = _read_body()
    if "devicephoneverification" not in _url_now:
        _log.info("verify probe: not on a devicephoneverification page "
                  "(%s); no retry", _url_now)
        return (_url_now, _body_now, "wrong-page")
    _pre_entries = _read_netlog()
    _pre_pair = (None, None)
    for _e in reversed(_pre_entries):
        if _is_mtflnb(_e):
            _pre_pair = _extract_verify_short_code(_e.get("body", ""))
            if _pre_pair[0]:
                break
    # Install the netlog hook ONLY if absent: the consent probe already
    # installed it before the Send SMS click, and reinstalling resets
    # window.__netlog = [] (wiping the pre-click MTflnb baseline) and
    # double-wraps fetch (every request logged twice).
    try:
        _hook_present = (driver.execute_script(
            "return typeof window.__netlog") == "object")
    except Exception:  # noqa: BLE001 - assume absent, install below
        _hook_present = False
    if not _hook_present:
        try:
            from gmail_farm.sms_gateway import NETLOG_HOOK
            driver.execute_script(NETLOG_HOOK)
            _log.info("verify probe: netlog hook installed (was absent)")
        except Exception as _exc:  # noqa: BLE001 - click still runs
            _log.warning("verify probe: netlog hook install failed: %s",
                         _exc)
    _btn = None
    for _sel in VERIFY_RETRY_SELECTORS:
        try:
            _btn = driver.find_element("xpath", _sel)
            break
        except Exception:  # noqa: BLE001 - try the next selector
            continue
    if _btn is None:
        _log.info("verify probe: Try Again button absent")
        return (_url_now, _body_now, "no-button")
    try:
        human_click(driver, _btn)
    except Exception:  # noqa: BLE001 - JS fallback, as _try_skip_phone
        try:
            driver.execute_script("arguments[0].click();", _btn)
        except Exception as _exc:  # noqa: BLE001 - click failed: no retry
            _log.info("verify probe: Try Again click failed: %s", _exc)
            return (_url_now, _body_now, "click-failed")
    _log.info("verify probe: clicked 'Try Again'")
    time.sleep(2)
    _mid_entries = _read_netlog()
    time.sleep(6)
    _post_entries = _read_netlog()
    _log.info("verify probe netlog +2s: %d entries; +8s: %d entries",
              len(_mid_entries), len(_post_entries))
    _retry_url = driver.current_url or ""
    _retry_body = _read_body()
    _navigated = "devicephoneverification" not in _retry_url
    # Positional diff, NOT value diff: a re-fired MTflnb response can
    # be byte-identical to the first (same pair), so `_e not in
    # _pre_entries` would silently drop it. The hook is append-only,
    # so everything past the pre-click length is new by construction.
    _new_entries = _post_entries[len(_pre_entries):]
    _new_mtflnb = [_e for _e in _new_entries if _is_mtflnb(_e)]
    _post_pair = (None, None)
    for _e in reversed(_new_mtflnb):
        _post_pair = _extract_verify_short_code(_e.get("body", ""))
        if _post_pair[0]:
            break
    _outcome = _classify_verify_retry(_pre_pair, _post_pair,
                                      bool(_new_mtflnb), _navigated)
    # Log short codes only — never the SMS token.
    _log.info("verify probe: Try Again outcome=%s pre_code=%s "
              "post_code=%s new_mtflnb=%d", _outcome, _pre_pair[0],
              _post_pair[0], len(_new_mtflnb))
    try:
        import os as _os5
        _dump_dir = _os5.path.join(_os5.getcwd(), "runs")
        _os5.makedirs(_dump_dir, exist_ok=True)
        _stamp = time.strftime("%Y%m%d-%H%M%S")
        _dump = _os5.path.join(
            _dump_dir, f"verify-retry-{identity.username}-{_stamp}.html")
        with open(_dump, "w", encoding="utf-8") as _f:
            _f.write(driver.page_source or "")
        _log.info("verify retry page source saved to %s", _dump)
        _v_inputs = driver.find_elements(
            "xpath", "//input | //button | //a")
        _v_desc = []
        for _el in _v_inputs[:20]:
            try:
                _v_desc.append(
                    f"{_el.tag_name}[type="
                    f"{_el.get_attribute('type') or ''} "
                    f"id={_el.get_attribute('id') or ''} "
                    f"name={_el.get_attribute('name') or ''} "
                    f"text={(_el.text or '')[:40]!r}]")
            except Exception:  # noqa: BLE001
                pass
        _log.info("verify retry page controls: %s", " | ".join(_v_desc))
        if _post_entries:
            import json as _json5
            _npath = _os5.path.join(
                _dump_dir,
                f"netlog-verify-retry-{identity.username}-{_stamp}.json")
            with open(_npath, "w", encoding="utf-8") as _f:
                _json5.dump(_post_entries, _f, indent=1)
            _log.info("verify retry netlog saved to %s (%d entries)",
                      _npath, len(_post_entries))
    except Exception as _exc:  # noqa: BLE001
        _log.warning("verify retry diagnostics failed: %s", _exc)
    return (_retry_url, _retry_body, _outcome)


def _find_qr_element(driver):
    """Return the first visible QR element of a usable size, or None."""
    from selenium.webdriver.common.by import By

    for by, value in QR_ELEMENT_SELECTORS:
        try:
            if by == "xpath":
                el = driver.find_element(By.XPATH, value)
            else:  # pragma: no cover - only xpath selectors are listed
                continue
        except Exception:  # noqa: BLE001 - try the next selector
            continue
        try:
            if not el.is_displayed():
                continue
            size = el.size or {}
            if size.get("width", 0) >= 40 and size.get("height", 0) >= 40:
                return el
        except Exception:  # noqa: BLE001 - element is unusable, try next
            continue
    return None


def _capture_qr_image(driver):
    """Capture the QR code as PNG bytes. Returns (png_bytes, source)
    or (None, None). ``source`` is one of 'img-data-uri', 'img-url',
    'canvas', 'element'. A data: URI or a served image URL is decoded
    directly (sharpest result); otherwise the element is screenshotted.
    """
    import base64
    import urllib.request

    el = _find_qr_element(driver)
    if el is None:
        return None, None
    tag = (el.tag_name or "").lower()
    # <canvas>: read the pixels back as a PNG data URI.
    if tag == "canvas":
        try:
            data_uri = driver.execute_script(
                "return arguments[0].toDataURL('image/png');", el)
            if data_uri and data_uri.startswith("data:image/png;base64,"):
                return base64.b64decode(
                    data_uri.split(",", 1)[1]), "canvas"
        except Exception:  # noqa: BLE001 - fall through to screenshot
            pass
    # <img>: prefer the raw image (data: URI decoded, URL fetched).
    if tag == "img":
        try:
            src = el.get_attribute("src") or ""
        except Exception:  # noqa: BLE001 - fall through to screenshot
            src = ""
        if src.startswith("data:image/"):
            try:
                return base64.b64decode(src.split(",", 1)[1]), "img-data-uri"
            except Exception:  # noqa: BLE001 - fall through to screenshot
                pass
        elif src.startswith(("http://", "https://")):
            try:
                req = urllib.request.Request(
                    src, headers={"User-Agent": "Mozilla/5.0"})
                with urllib.request.urlopen(req, timeout=15) as resp:
                    data = resp.read()
                if data[:8] == b"\x89PNG\r\n\x1a\n":
                    return data, "img-url"
            except Exception:  # noqa: BLE001 - fall through to screenshot
                pass
    # Any element: screenshot just that element.
    try:
        return el.screenshot_as_png, "element"
    except Exception:  # noqa: BLE001 - caller falls back to full page
        return None, None


def _save_qr(driver, identity, qr_dir=None):
    """Save the QR code to a file. Returns (path, source) where source
    is the capture method ('img-data-uri' | 'img-url' | 'canvas' |
    'element' | 'full-page'). The file is always a readable PNG in a
    ``qr_codes`` directory in the current working directory (or
    ``qr_dir`` when given). Falls back to a full-page screenshot when
    no QR element can be captured cleanly."""
    import os

    directory = qr_dir or QR_DIR_NAME
    os.makedirs(directory, exist_ok=True)
    stamp = time.strftime("%Y%m%d-%H%M%S")
    path = os.path.join(directory, f"qr-{identity.username}-{stamp}.png")
    png, source = _capture_qr_image(driver)
    if png:
        with open(path, "wb") as f:
            f.write(png)
        return os.path.abspath(path), source
    # Fallback: full-page screenshot — the QR is still readable.
    try:
        driver.save_screenshot(path)
        return os.path.abspath(path), "full-page"
    except Exception as exc:  # noqa: BLE001 - nothing more to try
        return "", f"failed to save QR screenshot: {exc}"


def _default_qr_confirm(qr_path: str) -> str:
    """Ask the user to scan the QR code and confirm. Returns 'done'
    on Enter (or any non-abort text), 'abort' on an abort word, EOF
    or Ctrl+C."""
    print()
    print("=" * 64)
    print("GOOGLE NEEDS A PHONE SCAN — QR VERIFICATION")
    print("=" * 64)
    print()
    print("  Google wants you to verify this signup on a real phone.")
    print("  There is no Skip button and no phone-number field here —")
    print("  the QR code is the only way forward.")
    print()
    print(f"  1. Open this file and scan the QR code with your phone:")
    print(f"     {qr_path}")
    print()
    print("  2. Complete the verification on your phone (Google app")
    print("     or camera). Wait until the phone says it is done.")
    print()
    print("  3. Come back here and press Enter to continue.")
    print()
    print("     (Type 'abort' and press Enter to give up this attempt.)")
    print("=" * 64)
    try:
        answer = input("Press Enter once you have scanned the code "
                       "and finished on your phone: ").strip().lower()
    except (EOFError, KeyboardInterrupt):
        return "abort"
    if answer in ("abort", "quit", "exit", "q", "no"):
        return "abort"
    return "done"


def _pause_for_qr_scan(driver, identity, qr_dir=None, confirm=None,
                       wait_after_confirm: float = 180.0):
    """Pause the attempt at the QR wall and resume after the user
    scans the code on their own phone.

    Saves the QR code to a file, prints instructions, waits for the
    user to confirm (``confirm`` callable, or the console prompt),
    then polls for the verification page to advance. Returns
    (status, detail, qr_path) where status is:
      'advanced'     — the QR page is gone (verification done);
                       the caller should continue the signup loop.
      'not_advanced' — the page is still the QR wall after the wait;
                       the account was not created.
      'aborted'      — the user gave up (or input is unavailable).
    """
    qr_path, source = _save_qr(driver, identity, qr_dir)
    _log.info("QR wall: saved QR (%s) to %s", source, qr_path)
    prompt = confirm or _default_qr_confirm
    try:
        answer = (prompt(qr_path) or "").strip().lower()
    except (EOFError, KeyboardInterrupt):
        answer = "abort"
    if answer in ("abort", "quit", "exit", "q", "no"):
        return ("aborted",
                "user aborted at the QR pause (QR saved at "
                f"{qr_path})", qr_path)
    # The user confirmed: poll until the page moves on (or not).
    deadline = time.monotonic() + wait_after_confirm
    while time.monotonic() < deadline:
        time.sleep(2)
        try:
            url = driver.current_url or ""
        except Exception:  # noqa: BLE001 - driver died mid-poll
            return ("not_advanced",
                    "browser died while waiting for the QR page to "
                    "advance", qr_path)
        if "crossflowverification" not in url:
            created, detail = _verify_created(driver)
            return ("advanced",
                    detail or "left the QR verification page", qr_path)
        try:
            body = driver.find_element("tag name", "body").text.lower()
        except Exception:  # noqa: BLE001 - body text is best-effort
            body = ""
        # The QR wall is gone even though the URL slug stayed: the
        # flow moved to a phone/code field or another signup step.
        if "qr code" not in body and (
                _smart_find(driver, PHONE_FIELD_SELECTORS, timeout=1)
                is not None
                or _smart_find(driver, CODE_FIELD_SELECTORS, timeout=1)
                is not None):
            return ("advanced",
                    "QR page replaced by a phone/code step", qr_path)
    return ("not_advanced",
            "QR page did not advance after confirmation "
            f"(QR saved at {qr_path}); the account was not created",
            qr_path)


# ------------------------------------------------------- QR downgrade
# The signup QR wall is Google's DevicePhoneVerification service:
# the QR decodes to accounts.google.com/devicephoneverification/
# begin?... and the samedevice page carries the same begin URL in
# its Continue link (as an Android intent URL). google-qr-sms-helper
# (havenicec/google-qr-sms-helper, MIT) downgrades the SIGN-IN QR
# page to SMS by calling the DevicePhoneVerificationUi batchexecute
# RPCs — MypxBd, then YDtwf after fetching the consent UUID — which
# return [3,null,4] (the non-Android fallback), and then redirecting
# to the uplevelingstep/selection page with idv_xdevice=1. The RPCs
# run in the browser tab itself (same origin, same cookies, same
# TLS as the extension's fetch), with the tab's UA temporarily
# switched to the iPhone UA the extension uses for
# /devicephoneverification/* (its DNR rule 2). On success the tab
# is switched to the iPad Mini UA (the selection endpoint rejects
# desktop UAs, per the extension's README Q2) and navigated to the
# selection page; the step loop then observes what Google shows.
# Honest limit: the downgrade changes a QR scan into an SMS-code
# step — it does NOT remove verification, so it still needs a phone
# number per account. It converts a dead-end wall into the
# phone-field flow the --phone + SMS-code path already handles.
IPHONE_UA = (
    "Mozilla/5.0 (iPhone; CPU iPhone OS 17_5 like Mac OS X) "
    "AppleWebKit/605.1.15 (KHTML, like Gecko) Version/17.5 "
    "Mobile/15E148 Safari/604.1")

# In-page JS (execute_async_script): fetch the begin page, extract
# the SNlM0e / Qzxixc / TL tokens, call MypxBd, fetch the consent
# page for its UUID, call YDtwf, and report whether the response
# contains the [3,null,4] fallback state. Same calls, same order
# as the extension's background.js handleDowngrade().
_DOWNGRADE_JS = """
const beginUrl = arguments[0];
const done = arguments[arguments.length - 1];
(async () => {
  try {
    const r1 = await fetch(beginUrl, { credentials: 'include' });
    const html = await r1.text();
    const at = (html.match(/"SNlM0e":"([^"]+)"/) || [])[1];
    const dsh = (html.match(/"Qzxixc":"([^"]+)"/) || [])[1];
    let tl = '';
    const ds0 = html.match(/key:\\s*['"]ds:0['"][^}]*data:\\["([^"]+)"\\]/);
    if (ds0) { tl = ds0[1]; }
    else { const t = html.match(/ADG-[A-Za-z0-9_-]+/); if (t) tl = t[0]; }
    if (!at || !dsh || !tl) {
      return done({ ok: false, tl: tl || '',
        detail: 'begin page missing tokens (at=' + !!at +
          ' dsh=' + !!dsh + ' tl=' + !!tl + ')' });
    }
    async function rpc(rpcid, payload, sourcePath) {
      const url = 'https://accounts.google.com/devicephoneverification/_/DevicePhoneVerificationUi/data/batchexecute'
        + '?rpcids=' + rpcid + '&source-path=' + sourcePath
        + '&hl=en&tl=' + encodeURIComponent(tl) + '&rt=c';
      const body = new URLSearchParams({
        'f.req': JSON.stringify([[[rpcid, JSON.stringify(payload), null, 'generic']]]),
        'at': at });
      const r = await fetch(url, { method: 'POST', credentials: 'include',
        headers: { 'Content-Type': 'application/x-www-form-urlencoded;charset=UTF-8' },
        body: body.toString() });
      return await r.text();
    }
    const mypx = await rpc('MypxBd', [tl, dsh, false, null, null, false, null, null, 'browser'],
      '%2Fdevicephoneverification%2Finitiate');
    const cr = await fetch('https://accounts.google.com/devicephoneverification/consent'
      + '?flow=browser&plt&dsh=' + encodeURIComponent(dsh)
      + '&hl=en&tl=' + encodeURIComponent(tl), { credentials: 'include' });
    const cHtml = await cr.text();
    const uuid = (cHtml.match(/[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}/) || [])[0];
    if (!uuid) {
      return done({ ok: false, tl: tl, detail: 'consent page gave no UUID' });
    }
    const yd = await rpc('YDtwf', [null, uuid, dsh, 7, null, tl, false],
      '%2Fdevicephoneverification%2Fmodacintro');
    const flat = yd.replace(/\\s/g, '');
    return done({ ok: flat.indexOf('[3,null,4]') !== -1, tl: tl, dsh: dsh,
      detail: 'YDtwf: ' + yd.slice(0, 200),
      mypx: (mypx || '').slice(0, 4000), yd: yd.slice(0, 4000) });
  } catch (e) {
    return done({ ok: false, tl: '', detail: 'downgrade error: ' + e });
  }
})();
"""


def _extract_begin_url(page_source: str) -> str:
    """Extract the DevicePhoneVerification begin URL from a
    crossflow page's HTML. The QR variant carries it as a plain
    https URL; the samedevice variant carries it inside the
    Continue link as an Android intent:// URL. Returns the full
    https URL, or '' when the page has none."""
    import re as _re

    m = _re.search(r"devicephoneverification/begin\?[^\"'#\s<>]+",
                   page_source or "")
    if not m:
        return ""
    path = (m.group(0)
            .replace("&amp;", "&")
            .replace("\\u003d", "=")
            .replace("\\u0026", "&"))
    return "https://accounts.google.com/" + path


def _decode_qr_begin_url(driver) -> str:
    """Decode the QR code shown on the current page and return the
    devicephoneverification begin URL it encodes, or ''.

    The QR wall's begin URL is NOT in the page HTML — the QR is an
    inline data:image/png whose pixels encode the URL (attempt #29,
    Samuel Green, died here: "no devicephoneverification/begin URL
    on the page"). Capture the QR image the same way _save_qr does
    and decode it with OpenCV's QRCodeDetector (used before in this
    repo for the same QR codes). Returns the full https URL, or ''
    when there is no decodable QR (OpenCV missing, no QR element,
    decode failure)."""
    png, _source = _capture_qr_image(driver)
    if not png:
        return ""
    try:
        import cv2
        import numpy as np
    except ImportError:
        _log.warning("QR decode: OpenCV (cv2) not available")
        return ""
    try:
        arr = np.frombuffer(png, dtype=np.uint8)
        img = cv2.imdecode(arr, cv2.IMREAD_GRAYSCALE)
        if img is None:
            return ""
        detector = cv2.QRCodeDetector()
        candidates = [img]
        try:
            candidates.append(cv2.resize(
                img, None, fx=2, fy=2,
                interpolation=cv2.INTER_CUBIC))
        except Exception:  # noqa: BLE001 - 1x decode may still work
            pass
        # Run-56 QR is 240x240 with modules running to the edge (no
        # quiet zone): raw and 2x both fail to decode, but a 20px
        # white border decodes fine (verified on
        # qr-lucas.neumann199803-20261206-031255.png). Try padded
        # variants too — decode only, never changes the flow.
        for base in list(candidates):
            try:
                candidates.append(cv2.copyMakeBorder(
                    base, 20, 20, 20, 20, cv2.BORDER_CONSTANT,
                    value=255))
            except Exception:  # noqa: BLE001 - unpadded may still work
                pass
        for attempt_img in candidates:
            data, _pts, _straight = detector.detectAndDecode(attempt_img)
            data = (data or "").strip()
            if "devicephoneverification/begin?" in data:
                if data.startswith("https://"):
                    return data
                if data.startswith("accounts.google.com/"):
                    return "https://" + data
                return "https://accounts.google.com/" + data.lstrip("/")
    except Exception as exc:  # noqa: BLE001 - decode is best-effort
        _log.warning("QR decode failed: %s", exc)
    return ""


def _try_qr_downgrade(driver, device: str):
    """Attempt the google-qr-sms-helper downgrade on the current
    crossflow page. Returns (status, detail) where status is
    'downgraded' — the [3,null,4] fallback was returned and the
    tab was navigated to the verification-method selection page
    (the caller should continue the step loop and observe what
    Google shows there) — or 'failed' (detail says why; the
    caller falls through to the QR pause / phone flow)."""
    html = driver.page_source or ""
    begin_url = _extract_begin_url(html)
    if not begin_url:
        # The QR wall's begin URL is encoded in the QR image, not
        # in the page HTML — decode the QR and use that.
        begin_url = _decode_qr_begin_url(driver)
        if begin_url:
            _log.info("QR downgrade: begin URL decoded from the QR "
                      "image (%s...)", begin_url[:80])
    if not begin_url:
        # Retry rounds run on the crossflow page the previous round
        # reloaded, which no longer shows a QR to decode (the
        # [3,null,4] state consumed it) — fall back to the begin URL
        # cached from round 1, if any. It may be stale (the reload
        # minted a new TL), in which case the RPC below fails and
        # the round is a miss, but a stale URL costs nothing to try.
        begin_url = getattr(driver, "_qr_begin_url", "") or ""
        if begin_url:
            _log.info("QR downgrade: begin URL reused from an "
                      "earlier round (%s...)", begin_url[:80])
    if not begin_url:
        return ("failed",
                "no devicephoneverification/begin URL on the page "
                "(HTML has none and the QR image did not decode)")
    try:
        driver._qr_begin_url = begin_url
    except Exception:  # noqa: BLE001 - caching is best-effort
        pass
    _log.info("QR downgrade: begin URL found (%s...)",
              begin_url[:80])
    # The extension uses the iPhone UA for /devicephoneverification/*
    # requests (it simulates the phone that scanned the QR). Run 98:
    # apply it as ONE atomic identity (header + navigator + metrics)
    # and fail hard if the override does not take — a silent UA
    # failure invalidates the whole downgrade (G6).
    try:
        _apply_ua_profile(driver, _ua_profile("iphone"), strict=True)
        _log.info("QR downgrade: UA identity probe: %s",
                  _probe_ua_identity(driver))
    except Exception as exc:  # noqa: BLE001 - hard fail, see above
        return ("failed", f"iPhone UA profile failed: {exc}")
    try:
        driver.set_script_timeout(90)
        result = driver.execute_async_script(_DOWNGRADE_JS, begin_url)
    except Exception as exc:  # noqa: BLE001 - downgrade failed, fall through
        return ("failed", f"downgrade script error: {exc}")
    finally:
        try:
            driver.set_script_timeout(30)
        except Exception:  # noqa: BLE001 - best-effort
            pass
    if not isinstance(result, dict) or not result.get("ok"):
        return ("failed",
                (result or {}).get("detail", "downgrade RPCs failed"))
    tl = result.get("tl") or ""
    _log.info("QR downgrade: [3,null,4] returned (%s)",
              result.get("detail", ""))
    # Full RPC responses (capped at 4000 chars in the JS): the
    # truncated 200-char detail never showed whether MypxBd/YDtwf
    # carried an error or a selection hint — log them whole for
    # the next audit.
    if result.get("mypx"):
        _log.info("QR downgrade: MypxBd full response: %s",
                  result.get("mypx"))
    if result.get("yd"):
        _log.info("QR downgrade: YDtwf full response: %s",
                  result.get("yd"))
    # Run 98: stay on the iPhone identity for the selection
    # candidates — the extension README Q2 only says the selection
    # endpoint rejects *desktop* UAs, and iPhone is not desktop.
    # The old code flipped iPhone -> iPad -> iPhone here, leaving
    # the header and the navigator disagreeing for the whole chain.
    _log.info("QR downgrade: staying on iPhone UA identity for "
              "selection candidates (run 98: single identity)")
    # Which URL shows the SMS/voice selection for a SIGNUP session
    # is not documented (the extension only covers sign-in, where
    # the QR page's `continue` param already points at the
    # selection page). Try the candidates in order and stop at the
    # first page that actually offers SMS/voice — a redirect to the
    # sign-in identifier page means the candidate was rejected.
    from urllib.parse import urlparse as _urlparse, parse_qs as _parse_qs
    from urllib.parse import quote as _quote
    crossflow_url = driver.current_url or ""
    _cq = _parse_qs(_urlparse(crossflow_url).query)
    crossflow_tl = (_cq.get("TL") or [""])[0]
    crossflow_continue = (_cq.get("continue") or [""])[0]
    # The selection candidates never carried the dsh session
    # handle that every devicephoneverification URL has — the
    # begin page's own dsh (returned by the downgrade JS) is
    # authoritative; fall back to the crossflow URL's dsh.
    downgrade_dsh = (result.get("dsh") or ""
                     or (_cq.get("dsh") or [""])[0])
    dsh_qs = (f"&dsh={_quote(downgrade_dsh)}" if downgrade_dsh
              else "")
    candidates = [
        ("begin-TL + sarp/scc + dsh",
         "https://accounts.google.com/uplevelingstep/selection"
         f"?TL={tl}&authuser=0&flowName=GlifWebSignIn&sarp=1&scc=1"
         f"&idv_xdevice=1{dsh_qs}"),
        ("crossflow-TL + continue + dsh",
         "https://accounts.google.com/uplevelingstep/selection"
         f"?TL={crossflow_tl}&continue={_quote(crossflow_continue)}"
         f"&flowName=GlifWebSignIn&idv_xdevice=1{dsh_qs}"),
        # The begin page itself, now that the [3,null,4] fallback
        # state is set: on sign-in it renders the QR; with the
        # fallback it may render the SMS/phone option instead.
        # (The samedevice page's Continue button opens this URL
        # via an Android intent — a desktop browser cannot fire
        # the intent, so navigate to the https URL directly.)
        ("begin page after downgrade",
         begin_url),
        ("reload crossflow page",
         crossflow_url),
    ]
    # The candidate navigations often "time out" at the renderer's
    # 60s page-load timeout even though the redirect already
    # happened (the load event is just slow through the proxy).
    # A short timeout during the loop cuts ~90s off the downgrade
    # without losing the result (current_url/body are read after
    # every navigation, timeout or not).
    try:
        driver.set_page_load_timeout(20)
    except Exception:  # noqa: BLE001 - best-effort
        pass
    for label, selection_url in candidates:
        if not selection_url:
            continue
        try:
            driver.get(selection_url)
            time.sleep(3)
        except Exception as exc:  # noqa: BLE001 - read the URL anyway
            _log.warning("QR downgrade: selection navigation (%s) "
                         "timed out: %s", label, exc)
            time.sleep(2)
        try:
            now_url = driver.current_url or ""
            now_body = driver.find_element(
                "tag name", "body").text.lower()
        except Exception:  # noqa: BLE001 - treat as a miss
            now_url, now_body = "", ""
        offers_sms = (("text message" in now_body
                       or "voice call" in now_body
                       or "sms" in now_body)
                      or _smart_find(driver, PHONE_FIELD_SELECTORS,
                                     timeout=1) is not None)
        # A landing on the consent page IS the downgrade working:
        # the [3,null,4] fallback moved this session to the SMS
        # step. Do NOT judge it by body text — the consent page's
        # only control is a "Send SMS" button, and whether "sms"
        # is in the body at read time is a render race (Evelyn
        # Jackson, Dec 4: the IDENTICAL consent URL read False in
        # round 1 and True in round 2). On a False read the loop
        # used to continue to "reload crossflow page" and throw the
        # consent page away. The URL alone decides.
        landed_on_consent = ("devicephoneverification/consent"
                             in now_url)
        _log.info("QR downgrade: selection candidate %s -> %s "
                  "(offers SMS/voice: %s, consent page: %s)",
                  label, now_url, offers_sms, landed_on_consent)
        if offers_sms or landed_on_consent:
            try:
                driver.set_page_load_timeout(60)
            except Exception:  # noqa: BLE001 - best-effort
                pass
            _why = ("consent page reached"
                    if landed_on_consent and not offers_sms
                    else "selection page offers SMS/voice")
            return ("downgraded",
                    f"[3,null,4] fallback returned; {_why} via "
                    f"{label} ({now_url})")
    try:
        driver.set_page_load_timeout(60)
    except Exception:  # noqa: BLE001 - best-effort
        pass
    return ("downgraded",
            "[3,null,4] fallback returned but no selection candidate "
            "showed SMS/voice options; last page: "
            f"{driver.current_url}")


def _select_combobox(driver, field_id: str, option_text: str,
                     tries: int = 3) -> bool:
    """Select an option in Google's Material combobox (a div with
    role=combobox, NOT a <select>). Click the combobox with a real
    mouse click to open its listbox, then click the displayed option
    whose text matches. Verifies the selection took (the combobox
    shows the chosen value) and retries. Returns True on success."""
    from selenium.webdriver.common.action_chains import ActionChains
    from selenium.webdriver.common.by import By

    for _ in range(tries):
        try:
            combo = driver.find_element(
                By.XPATH, f"//div[@id='{field_id}']//div[@role='combobox']")
        except Exception:  # noqa: BLE001 - no combobox with this id
            return False
        try:
            ActionChains(driver).move_to_element(combo).click().perform()
        except Exception:  # noqa: BLE001 - fall through to JS click
            try:
                driver.execute_script("arguments[0].click();", combo)
            except Exception:  # noqa: BLE001 - retry
                continue
        time.sleep(1.0)
        clicked = False
        for option in driver.find_elements(By.XPATH, "//*[@role='option']"):
            try:
                if (option.text or "").strip() == option_text and option.is_displayed():
                    ActionChains(driver).move_to_element(option).click().perform()
                    clicked = True
                    break
            except Exception:  # noqa: BLE001 - try the next option
                continue
        time.sleep(0.8)
        # Verify: the combobox now shows the chosen value.
        try:
            combo = driver.find_element(
                By.XPATH, f"//div[@id='{field_id}']//div[@role='combobox']")
            if option_text in (combo.text or ""):
                return True
        except Exception:  # noqa: BLE001 - retry
            pass
        if not clicked:
            # Menu never opened or option never found — retry.
            continue
    return False


def _select_combobox_by_value(driver, field_id: str, value: str,
                              tries: int = 3) -> bool:
    """Like _select_combobox, but match the option by its data-value
    attribute instead of visible text — language-independent.
    Google's Material listbox options carry data-value (proven by the
    language-picker dump in gmail-farm.log: role=option with
    data-value="zh-TW"); the month listbox is expected to carry
    data-value="1".."12". Returns False when no option carries the
    value, so callers fall through to visible-text matching."""
    from selenium.webdriver.common.action_chains import ActionChains
    from selenium.webdriver.common.by import By

    for _ in range(tries):
        try:
            combo = driver.find_element(
                By.XPATH, f"//div[@id='{field_id}']//div[@role='combobox']")
        except Exception:  # noqa: BLE001 - no combobox with this id
            return False
        try:
            ActionChains(driver).move_to_element(combo).click().perform()
        except Exception:  # noqa: BLE001 - fall through to JS click
            try:
                driver.execute_script("arguments[0].click();", combo)
            except Exception:  # noqa: BLE001 - retry
                continue
        time.sleep(1.0)
        clicked = False
        for option in driver.find_elements(
                By.XPATH,
                f"//*[@role='option' and @data-value='{value}']"):
            try:
                if option.is_displayed():
                    ActionChains(driver).move_to_element(option).click().perform()
                    clicked = True
                    break
            except Exception:  # noqa: BLE001 - try the next option
                continue
        time.sleep(0.8)
        # Verify: the combobox now shows a selection, not the
        # placeholder ("Month" / "Mois").
        try:
            combo = driver.find_element(
                By.XPATH, f"//div[@id='{field_id}']//div[@role='combobox']")
            if (combo.text or "").strip() not in ("", "Month", "Mois"):
                return True
        except Exception:  # noqa: BLE001 - retry
            pass
        if not clicked:
            # Menu never opened or option never found — retry.
            continue
    return False


def _select_month_gender(driver, identity) -> None:
    """Fill the month and gender comboboxes on the birthday step.
    Google A/B-tests the form: the fields are either native <select>
    elements or Material combobox divs. Both are handled."""
    from selenium.webdriver.support.ui import Select

    month = _smart_find(driver, [("id", "month"),
                                 ("xpath", "//select[@id='month']")])
    if month is not None:
        month_num = identity.birth_month
        month_name = MONTH_NAMES[month_num - 1]
        month_name_fr = MONTH_NAMES_FR[month_num - 1]
        done = False
        if month.tag_name == "select":
            # Language-independent first: Google's month <select>
            # options carry numeric values 1-12 (run 114). Visible
            # text is the fallback, English then French.
            for _pick in (
                    lambda: Select(month).select_by_value(str(month_num)),
                    lambda: Select(month).select_by_visible_text(month_name),
                    lambda: Select(month).select_by_visible_text(month_name_fr)):
                try:
                    _pick()
                    done = True
                    break
                except Exception:  # noqa: BLE001 - try the next form
                    pass
        if not done:
            done = _select_combobox_by_value(driver, "month", str(month_num))
        if not done:
            done = _select_combobox(driver, "month", month_name_fr)
        if not done:
            done = _select_combobox(driver, "month", month_name)
        if not done:
            _fill_field_smart(driver, month, str(month_num))
    day = _smart_find(driver, [("id", "day"),
                               ("xpath", "//input[@name='day']")])
    if day is not None:
        _fill_field_smart(driver, day, str(identity.birth_day))
    year = _smart_find(driver, [("id", "year"),
                                ("xpath", "//input[@name='year']")])
    if year is not None:
        _fill_field_smart(driver, year, str(identity.birth_year))
    gender = _smart_find(driver, [("id", "gender"),
                                  ("xpath", "//select[@id='gender']")])
    if gender is not None:
        gender_label = {"male": "Male", "female": "Female",
                        "rather_not_say": "Rather not say"}.get(
                            identity.gender, "Rather not say")
        done = False
        if gender.tag_name == "select":
            try:
                # Google gender select values: 1=Male, 2=Female,
                # 3=Rather not say (run-47 audit: the old code sent
                # "2" for rather_not_say, i.e. Female).
                Select(gender).select_by_value(
                    {"male": "1", "female": "2",
                     "rather_not_say": "3"}.get(identity.gender, "3"))
                done = True
            except Exception:  # noqa: BLE001 - try the combobox path
                pass
        if not done:
            done = _select_combobox(driver, "gender", gender_label)
        if not done:
            _select_combobox(driver, "gender",
                             GENDER_LABELS_FR.get(identity.gender,
                                                  "Plutôt ne pas le dire"))


# Buttons/links that switch from the "use your existing email" page
# back to creating a Gmail address (Google A/B-tests which page the
# flow lands on after the birthday step).
GMAIL_SWITCH_SELECTORS = [
    "//button[.//span[contains(text(),'Create a Gmail address')]]",
    "//button[contains(text(),'Create a Gmail address')]",
    "//a[contains(text(),'Create a Gmail address')]",
    "//button[.//span[contains(text(),'Get a Gmail address')]]",
    "//button[contains(text(),'Get a Gmail address')]",
    "//span[contains(text(),'Create a Gmail address')]",
]


def _switch_to_gmail_address(driver) -> bool:
    """On the 'use your existing email' page, click through to the
    Gmail-address (username) form. True when the switch was clicked."""
    from selenium.webdriver.common.by import By
    from selenium.webdriver.support import expected_conditions as EC
    from selenium.webdriver.support.ui import WebDriverWait

    for xpath in GMAIL_SWITCH_SELECTORS:
        try:
            btn = WebDriverWait(driver, 3).until(
                EC.element_to_be_clickable((By.XPATH, xpath)))
            try:
                human_click(driver, btn)
            except Exception:  # noqa: BLE001 - JS fallback below
                driver.execute_script("arguments[0].click();", btn)
            time.sleep(2)
            return True
        except Exception:  # noqa: BLE001 - try the next selector
            pass
    return False


# ------------------------------------------------- two-step existing-email
# (EXPERIMENTAL, Dec 4 2026): create the Google Account with an
# existing email address, verify it by email code, then add Gmail at
# mail.google.com. See gmail_farm/existing_email.py.
USE_EXISTING_EMAIL_TEXTS = (
    "Use your existing email",
    # Current Google label (support.google.com/accounts/answer/27441,
    # verified Dec 11 2026 — helper 508; was missing, slug fallback only).
    "Use your existing email or phone number",
    "Use my current email address instead",
    # French (hl=fr, run 114) — the same two controls.
    "Utiliser votre adresse e-mail existante",
    "Utiliser mon adresse e-mail actuelle",
)

EXISTING_EMAIL_FIELD_SELECTORS = [
    ("id", "email"),
    ("name", "email"),
    ("css", "input[type='email']"),
    ("xpath", "//input[contains(@aria-label, 'email')"
              " or contains(@aria-label, 'Email')]"),
]

EMAIL_CODE_FIELD_SELECTORS = [
    ("id", "code"),
    ("name", "code"),
    ("xpath", "//input[@maxlength='6']"),
    ("xpath", "//input[contains(@aria-label, 'code')"
              " or contains(@aria-label, 'Code')]"),
]


def _click_use_existing_email(driver) -> bool:
    """On the username chooser, click 'Use your existing email' (or
    the 'Use my current email address instead' variant). True when
    something was clicked."""
    # Language-independent first (run 114): the control navigates to
    # the emailsignup step, so any anchor carrying that slug is the
    # control whatever the UI language is. The slug is proven by the
    # post-click URL in runs 69-71; if the control is a JS button
    # with no href, the text list below still applies.
    try:
        anchor = driver.execute_script(
            "return document.querySelector('a[href*=\"emailsignup\"]');")
        if anchor is not None:
            # Human-like click first (run 39: JS clicks carry no
            # cursor coordinates — a bot tell Google's signup JS
            # checks); JS click stays as fallback, mirroring
            # _click_text. (Helper Dec 11: the old raw JS click
            # bypassed that discipline on the first navigation of
            # the two-step flow.)
            try:
                human_click(driver, anchor)
            except Exception:  # noqa: BLE001 - JS fallback below
                driver.execute_script("arguments[0].click();", anchor)
            time.sleep(2)
            return True
    except Exception:  # noqa: BLE001 - fall through to text matching
        pass
    for text in USE_EXISTING_EMAIL_TEXTS:
        if _click_text(driver, text, timeout=5):
            return True
    return False


def _fill_existing_email(driver, address: str) -> bool:
    """On the 'use your existing email' page, fill the email field
    with ``address`` and submit. True when submitted."""
    field = _find_visible_robust(
        driver, EXISTING_EMAIL_FIELD_SELECTORS, timeout=15)
    if field is None:
        return False
    try:
        field.clear()
    except Exception:  # noqa: BLE001 - typing overwrites
        pass
    human_typing(field, address)
    if not _click_next(driver):
        return False
    time.sleep(2)
    return True


def _fill_email_code(driver, code: str) -> bool:
    """On the email-verification-code page, fill the 6-digit code and
    submit. True when submitted."""
    field = _find_visible_robust(
        driver, EMAIL_CODE_FIELD_SELECTORS, timeout=15)
    if field is None:
        return False
    try:
        field.clear()
    except Exception:  # noqa: BLE001 - typing overwrites
        pass
    human_typing(field, code)
    if not _click_next(driver):
        return False
    time.sleep(2)
    return True


def _username_field_absent(driver):
    """Run 143: the 'no username form' probe in _add_gmail. A single
    2 s absence probe is a race on a slow render (run 142 §2.3):
    probe twice with a settle gap, so a late-loading Gmail-add
    form is not misread as an existing inbox. Returns True only
    when both probes find no username field."""
    selectors = [("id", "username"),
                 ("xpath", "//input[@name='Username']")]
    if _smart_find(driver, selectors, timeout=2) is not None:
        return False
    time.sleep(2)
    return _smart_find(driver, selectors, timeout=2) is None


def _add_gmail(driver, identity, email_code_reader=None,
               email_code_since=None, anchor_email=None,
               timeout=None, started=None, email_code_timeout=600.0):
    """Step 2 of the two-step path: the Google Account exists (signed
    in with the existing email). Open mail.google.com and take the
    Gmail-add form: choose the generated Gmail username, submit, and
    classify the outcome. Returns a BrowserResult: 'created' with the
    new Gmail address, 'gmail_add_phone' when Google demands a phone
    at this step, or 'blocked' with the page state.

    ``email_code_reader`` (run 140): when Google offers a verification
    code by EMAIL at this step instead of a phone, the reader
    (same call shape as the step-1 emailcode step) fetches it from
    the anchor inbox and it is submitted. ``anchor_email`` names the
    anchor login for the page-text check and for the detail line.
    ``email_code_since`` defaults to now at the branch (the Gmail-add
    code is requested at Submit — the step-1 code time must NOT be
    reused or the step-1 code mail could be re-read). ``timeout`` /
    ``started`` clamp the code wait to the remaining attempt budget
    (run 138 race); without them the full ``email_code_timeout``
    is used."""
    import re as _re
    # Run 74: mail.google.com redirected to the workspace marketing
    # page (no username form). That means either the post-signup
    # session never carried over (H1) or mail.google.com is not the
    # add-Gmail entry for this account (H2). Probe myaccount first:
    # a sign-in page there proves H1; the account page proves H2.
    _log.info("Gmail-add: post-step-1 landing %s", driver.current_url)
    # Run 140: hl=en on both entries (run 139 P0). The bare
    # mail.google.com host (not /mail/u/0/, the inbox route for
    # accounts that already have Gmail) is the add-Gmail entry
    # per answer/76194; hl pins the page language so the
    # English markers below are authoritative.
    # H3 (run 523): navigate via _load_page(tries=3) -- a raw
    # driver.get() on a flaky-egress error page became "blocked: no
    # username form" instead of a retry. This is step 2 of the
    # staged test, the untested half.
    if not _load_page(driver, _with_hl(
            "https://myaccount.google.com/", "en"), tries=3):
        return BrowserResult("blocked", identity.email,
                             "Gmail-add: myaccount.google.com did not "
                             "load (error page after retries)")
    time.sleep(3)
    try:
        acct_url = driver.current_url or ""
        acct_body = driver.find_element("tag name", "body").text
    except Exception:  # noqa: BLE001 - classify below
        return BrowserResult("blocked", identity.email,
                             "Gmail-add: myaccount.google.com unreadable")
    from urllib.parse import urlparse as _urlparse
    # Signed in ONLY if myaccount itself serves the dashboard. The old
    # heuristic ("signin" not in URL) counted a redirect to the public
    # google.com/account/about/ product page as signed in (run 75).
    signed_in = (_urlparse(acct_url).netloc.lower()
                 == "myaccount.google.com")
    _log.info("Gmail-add: myaccount probe url=%s signed_in=%s",
              acct_url, signed_in)
    if not signed_in:
        return BrowserResult(
            "blocked", identity.email,
            "Gmail-add: session NOT established after step 1 — "
            f"myaccount.google.com did not show the account dashboard ({acct_url}); "
            "mail.google.com cannot see the account. Next: sign in "
            "with the anchor credentials before mail.google.com")
    # H3 (run 523): same _load_page retry as the myaccount probe
    # above -- a flaky-egress error page must retry, not block.
    if not _load_page(driver, "https://mail.google.com/?hl=en",
                      tries=3):
        return BrowserResult("blocked", identity.email,
                             "Gmail-add: mail.google.com did not load "
                             "(error page after retries)")
    time.sleep(3)
    try:
        url = driver.current_url or ""
        body = driver.find_element("tag name", "body").text
    except Exception:  # noqa: BLE001 - classify below
        return BrowserResult("blocked", identity.email,
                             "Gmail-add: page unreadable after mail.google.com")
    low = body.lower()
    # Already a Gmail inbox (Compose button / inbox UI, no form).
    # French pair (run 117; same pair as _verify_created): Gmail's
    # French compose button reads "Nouveau message", the inbox nav
    # "Boîte de réception". The username-field guard applies to both
    # pairs (and binds tighter than or — the extra parens are load-bearing).
    if ((("compose" in low and "inbox" in low)
            or ("nouveau message" in low and "boîte de réception" in low))
            and _username_field_absent(driver)):
        # Run 143: the ungated-created hole (run 142 §2). Markers +
        # a missing username field are NOT a created claim: the
        # mail.google.com navigation can land on a marketing /
        # redirect page whose prose contains the same words (run 74).
        # Gate on the landing host (mail.google.com only — host
        # parsed from the URL, never a substring of it, run 75) AND
        # on _verify_created, exactly like every other created
        # return. Either failure is blocked, never created.
        host = _urlparse(url).netloc.lower()
        if host != "mail.google.com":
            return BrowserResult(
                "blocked", identity.email,
                "Gmail-add: inbox markers on a non-mail landing "
                f"({url}) — not a created inbox")
        return _claim_created(driver, identity,
                              "Gmail-add: inbox already present")
    # The Gmail-add form: a username field. Fill the generated name.
    username = _find_visible_robust(
        driver, [("id", "username"),
                 ("name", "Username"),
                 ("css", "input[name='Username']"),
                 ("css", "input[autocomplete='username']")],
        timeout=10)
    if username is None:
        _snippet = _re.sub(r"\s+", " ", body)[:300]
        return BrowserResult(
            "blocked", identity.email,
            "Gmail-add: no username form on mail.google.com "
            f"({url} | {_snippet})")
    try:
        username.clear()
    except Exception:  # noqa: BLE001 - typing overwrites
        pass
    human_typing(username, identity.username)
    # Submit: the form's button reads Submit / Create / Next.
    # French (run 117): "Créer" / "Envoyer". _click_next below is
    # the language-independent backstop (jsname LgbsSe).
    submitted = (_click_text(driver, "Submit", timeout=3)
                 or _click_text(driver, "Create", timeout=3)
                 or _click_text(driver, "Créer", timeout=3)
                 or _click_text(driver, "Envoyer", timeout=3)
                 or _click_next(driver))
    if not submitted:
        return BrowserResult("blocked", identity.email,
                             "Gmail-add: no Submit button after username")
    time.sleep(3)
    # P1 (run 142): username-taken retry. A rejected username stays
    # on the username form with "that username is taken" — the old
    # code fell through to "unknown page after Submit" and the
    # anchor's Gmail-add chance was lost. Mutate exactly like the
    # main create path (Google's "Available:" suggestion first,
    # else strip trailing digits + 5 random alphanumerics), refill,
    # wait for the async availability check to clear, resubmit —
    # up to 3 usernames total. Runs before the classification below,
    # so a taken page never reaches the phone/email-code branches.
    for _username_try in range(3):
        try:
            url = driver.current_url or ""
            body = driver.find_element("tag name", "body").text
        except Exception:  # noqa: BLE001 - classify below
            return BrowserResult("blocked", identity.email,
                                 "Gmail-add: page unreadable after Submit")
        low = body.lower()
        if "that username is taken" not in low:
            break
        if _username_try == 2:
            return BrowserResult(
                "blocked", identity.email,
                "Gmail-add: username taken 3 times; last tried "
                f"{identity.username}")
        _sugg = _re.search(r"available:\s*([a-z0-9][a-z0-9._]*)", low)
        if _sugg:
            identity.username = _sugg.group(1)
            _log.info("Gmail-add: username taken; using Google's "
                      "suggested name %s", identity.username)
        else:
            base = _re.sub(r"\d+$", "", identity.username)
            identity.username = (
                base + "".join(random.choice(
                    "abcdefghijklmnopqrstuvwxyz0123456789")
                    for _ in range(5)))
            _log.info("Gmail-add: username taken; retrying as %s",
                      identity.username)
        username = _find_visible_robust(
            driver, [("id", "username"),
                     ("name", "Username"),
                     ("css", "input[name='Username']"),
                     ("css", "input[autocomplete='username']")],
            timeout=10)
        if username is None:
            return BrowserResult(
                "blocked", identity.email,
                "Gmail-add: no username field on taken retry")
        try:
            username.clear()
        except Exception:  # noqa: BLE001 - typing overwrites
            pass
        human_typing(username, identity.username)
        # Settle: same async availability check as the main path —
        # wait for the stale "taken" error to clear before submitting.
        for _ in range(12):
            time.sleep(0.5)
            try:
                _live_body = driver.find_element(
                    "tag name", "body").text.lower()
            except Exception:  # noqa: BLE001 - proceed anyway
                break
            if "that username is taken" not in _live_body:
                break
        submitted = (_click_text(driver, "Submit", timeout=3)
                     or _click_text(driver, "Create", timeout=3)
                     or _click_text(driver, "Créer", timeout=3)
                     or _click_text(driver, "Envoyer", timeout=3)
                     or _click_next(driver))
        if not submitted:
            return BrowserResult(
                "blocked", identity.email,
                "Gmail-add: no Submit button on taken retry")
        time.sleep(3)
    try:
        url = driver.current_url or ""
        body = driver.find_element("tag name", "body").text
    except Exception:  # noqa: BLE001 - classify below
        return BrowserResult("blocked", identity.email,
                             "Gmail-add: page unreadable after Submit")
    low = body.lower()
    # Verify first (run 117): a success page that mentions a phone
    # number (e.g. an inbox recovery-phone upsell) must not be
    # misclassified as a phone demand. _verify_created already
    # detects phone/code fields, so no signal is lost by checking
    # creation before the phone branch.
    created, detail = _verify_created(driver)
    if created:
        # Run 143: same gate + artifact as the inbox-present
        # branch; the precomputed gate is passed so the page is
        # not re-read.
        return _claim_created(
            driver, identity,
            f"Gmail {identity.email} added to the Google Account",
            gate=(created, detail))
    # Email-code offer (run 140, P0 step 2; run 141 hardening): a
    # 6-digit code field alone does NOT prove a phone demand — Google
    # can send the Gmail-add code to the anchor's recovery inbox
    # instead, and the old classifier routed that to gmail_add_phone
    # (run 31). Discriminate on page text: the anchor address in the
    # body is language-independent evidence; otherwise an email marker
    # with NO phone marker. The phone-marker veto guards BOTH
    # disjuncts (run 141 §3.1): a phone-code page also shows the
    # signed-in anchor address in its body, so anchor-in-body alone
    # must not over-fire when phone words are present. Ambiguity
    # falls through to the phone branch (conservative: a wrong
    # email-code wait wastes budget, a wrong phone verdict only loses
    # this run — the anchor is still recorded for the follow-on).
    # The French markers are best-effort translations (run 139) —
    # the first live B1b page dump must be checked against them.
    # The phone-number check uses PHONE_NUMBER_FIELD_SELECTORS, not
    # PHONE_FIELD_SELECTORS: a code input (type=tel, maxlength=6)
    # matches //input[@type='tel'], so the plain selectors cannot
    # tell a code page from a phone-number page.
    email_markers = ("verification code", "sent to", "we sent a code",
                     "recovery email", "code de vérification",
                     "code de validation",
                     "envoyé à", "nous avons envoyé",
                     "adresse e-mail de récupération")
    phone_markers = ("phone", "téléphone", "sms", "text message")
    code_field = (_smart_find(driver, CODE_FIELD_SELECTORS,
                               timeout=2) is not None)
    phone_field = (_smart_find(driver, PHONE_NUMBER_FIELD_SELECTORS,
                                timeout=2) is not None)
    email_code_offer = (
        code_field and not phone_field
        and not any(m in low for m in phone_markers)
        and ((anchor_email and anchor_email.lower() in low)
             or any(m in low for m in email_markers)))
    if email_code_offer:
        _snippet = _re.sub(r"\s+", " ", body)[:500]
        _log.info("Gmail-add: email-code offer page (%s | %s)",
                  url, _snippet)
        if email_code_reader is None:
            return BrowserResult(
                "blocked", identity.email,
                "Gmail-add: email verification code offered but no "
                "code reader is configured (anchor email "
                f"{anchor_email or 'unknown'})")
        if timeout is not None and started is not None:
            code_wait = _clamp_code_wait(email_code_timeout, timeout,
                                         started)
        else:
            code_wait = float(email_code_timeout)
        if code_wait <= 0:
            return BrowserResult(
                "blocked", identity.email,
                "Gmail-add: attempt budget nearly exhausted before "
                "the email-code wait; not waiting for a code that "
                "could not be submitted in time")
        since = (email_code_since if email_code_since is not None
                 else time.time())
        _log.info("Gmail-add: waiting up to %.0fs for Google's "
                  "verification code in %s", code_wait,
                  anchor_email or "the recovery inbox")
        try:
            code = email_code_reader(since_epoch=since,
                                     timeout=code_wait)
        except CodeReadError as exc:  # noqa: BLE001 - stage it
            return BrowserResult(
                "error", identity.email,
                f"Gmail-add: code reader {exc.kind}: "
                f"{exc.detail}"[:200])
        except Exception as exc:  # noqa: BLE001 - stage it
            return BrowserResult(
                "error", identity.email,
                f"Gmail-add: code reader failed: {exc}"[:200])
        if not code:
            return BrowserResult(
                "blocked", identity.email,
                "Gmail-add: no verification code arrived in "
                f"{anchor_email or 'the recovery inbox'} within "
                f"{int(code_wait)}s")
        _log.info("Gmail-add: code received, submitting")
        if _fill_email_code(driver, code):
            time.sleep(2)
            created, detail = _verify_created(driver)
            if created:
                # Run 143: same gate + artifact (precomputed gate).
                return _claim_created(
                    driver, identity,
                    f"Gmail {identity.email} added to the "
                    "Google Account",
                    gate=(created, detail))
            return BrowserResult(
                "blocked", identity.email,
                "Gmail-add: email-code submitted, still on code page")
        return BrowserResult(
            "blocked", identity.email,
            "Gmail-add: email-code field not found on the "
            "verification page")
    if (_smart_find(driver, PHONE_FIELD_SELECTORS, timeout=2) is not None
            or _smart_find(driver, CODE_FIELD_SELECTORS, timeout=2) is not None
            or "phone number" in low or "verify your phone" in low
            or "numéro de téléphone" in low
            or "vérifier votre numéro" in low
            or "valider votre numéro" in low):
        return BrowserResult(
            "gmail_add_phone", identity.email,
            "Gmail-add: Google demands a phone at the Gmail-add step "
            f"({url}) — Google Account itself was created with the "
            "existing email"
            + (f" ({anchor_email})" if anchor_email else "")
            + ", Gmail was NOT added")
    _snippet = _re.sub(r"\s+", " ", body)[:300]
    return BrowserResult(
        "blocked", identity.email,
        "Gmail-add: unknown page after Submit "
        f"({url} | {_snippet})")


# ------------------------------------------------- anchor-create (run 55)
# EXPERIMENTAL Dec 6 2026: after the two-step flow's step 1 creates
# a Google Account with an existing email, create a SECOND account
# from inside that signed-in session (account switcher -> "Create
# account") instead of adding Gmail. Run 54 §4: the anchor must be
# a farm-created account (never Bachir's); the variable under test
# is the authenticated session, not the URL — the landing form is
# still webcreateaccount. The loop below is a compact copy of the
# step handlers in create_account's main loop (that loop is inline
# and cannot be re-entered); it reuses the same helpers
# (_click_text, _select_month_gender, _try_skip_phone,
# _try_qr_downgrade, _verify_created). It never pauses for a QR
# scan: a QR wall is recorded and the attempt ends as
# phone_verification, so a non-interactive run cannot hang on
# stdin. Every result carries identity=new_identity so the caller
# records the SECOND account's credentials, and the detail names
# the anchor email so the anchor account stays recoverable.
def _create_from_anchor_session(driver, anchor_identity, anchor_email,
                                qr_downgrade: bool = True,
                                device: str = "desktop",
                                timeout: float = 600.0,
                                started: float | None = None,
                                password_length: int = 14,
                                birth_year_min: int = 1985,
                                birth_year_max: int = 2005,
                                clean: bool = False,
                                origin: str = "",
                                email_code_reader=None,
                                email_code_since=None,
                                email_code_timeout: float = 600.0,
                                skipvpage: str = ""):
    """Create a second account from the signed-in anchor session.
    Returns a BrowserResult for the SECOND account (its identity
    in ``.identity``); the anchor account itself is recorded by the
    caller from the ``anchor_email`` named in the detail.

    ``email_code_reader`` (run 222, F1): optional code reader for
    the anchor inbox, same call shape as the main loop's
    (``reader(since_epoch=..., timeout=...)``). Only used if the
    flow ever lands on the ``verifyemail`` code page — not expected
    (run 168: the anchor flow submits no existing email, so Google
    has no address to send a code to); with no reader the branch
    reports the page precisely instead of misclassifying it as a
    phone demand. No caller passes one today.

    ``clean`` (run 107 §4.2, B1 named change): the second identity
    is generated clean — gender matches the first name, username
    firstname.lastname<birth-year> with no random suffix — so the
    risk check sees no random characters. ``origin`` draws the name
    from that locale's pools (run 83 coherent-locale). The AddSession
    chooser is loaded with hl=en (run 107 §2.3 (a)): the chooser
    clicks below match English text only."""
    import random as _random
    import re as _re

    from selenium.webdriver.common.by import By

    from .identities import generate_identity

    if started is None:
        started = time.monotonic()
    new_identity = generate_identity(
        _random.Random(), password_length=password_length,
        birth_year_min=birth_year_min, birth_year_max=birth_year_max,
        clean=clean, origin=origin)
    _log.info("anchor-create: anchor %s session claimed (unverified); "
              "creating second account as %s", anchor_email,
              new_identity.public_summary())

    def _result(stage, detail):
        return BrowserResult(stage, new_identity.email,
                             f"anchor-create (anchor {anchor_email}): "
                             f"{detail}",
                             identity=new_identity)

    def _snippet(body, n=300):
        return _re.sub(r"\s+", " ", body)[:n]

    # --- 1. Switcher entry: AddSession -> "Create account" ->
    # "For my personal use". Record the URL at each hop. The chooser
    # is forced to English (hl=en, run 107 §2.3 (a)): the clicks
    # below match English text only, whatever --lang the run uses.
    if not _load_page(driver, _with_hl(ADDSESSION_URL, "en"), tries=3):
        return _result("blocked", "AddSession did not load")
    time.sleep(2)
    _log.info("anchor-create: AddSession url=%s",
              driver.current_url or "")
    if not (_click_text(driver, "Create account", timeout=8)
            or _click_text_deep(driver, "Create account", timeout=8)):
        try:
            _body = driver.find_element(By.TAG_NAME, "body").text
        except Exception:  # noqa: BLE001 - best-effort
            _body = ""
        return _result(
            "blocked",
            "no 'Create account' link on the switcher page "
            f"({driver.current_url or ''} | {_snippet(_body)})")
    time.sleep(2)
    _log.info("anchor-create: after Create account url=%s",
              driver.current_url or "")
    # Root cause (run 73): on the v3 sign-in page the chooser items
    # are menuitems/divs, not <button>/<a> — _click_text only
    # matches button/a, so it returns False even though the text is
    # visible in body.text. _click_text_deep clicks the smallest
    # visible element containing the text, which covers menuitems.
    if not (_click_text(driver, "For my personal use", timeout=8)
            or _click_text(driver, "For myself", timeout=5)
            or _click_text_deep(driver, "For my personal use",
                                timeout=8)):
        try:
            _body = driver.find_element(By.TAG_NAME, "body").text
        except Exception:  # noqa: BLE001 - best-effort
            _body = ""
        return _result(
            "blocked",
            "no 'For my personal use' chooser after Create account "
            f"({driver.current_url or ''} | {_snippet(_body)})")
    time.sleep(2)

    # --- 2. Compact step loop for the second account.
    downgrade_rounds = 0
    # One-shot guards for the env-gated skipvpage probe (run 222):
    # same semantics as the main loop (run 198) — variant B (live
    # crossflow URL) and variant C (cached begin URL) fire at most
    # once each per attempt, after the QR downgrade rounds are
    # exhausted. Env unset -> inert.
    skipvpage_b_tried = False
    skipvpage_c_tried = False
    # One-shot guard for the F1 email-code branch (run 222): a code
    # is tried at most once per attempt.
    email_code_tried = False
    last_step = ""
    same_step_count = 0
    # Run 401: set by the ToS handler after "I agree" is clicked; the
    # unknown-step branch spends it on one myaccount probe.
    tos_accepted = False
    for _step in range(12):
        if time.monotonic() - started > timeout:
            return _result("error",
                           f"attempt timed out after {timeout:.0f}s")
        try:
            url = driver.current_url or ""
        except Exception as e:  # noqa: BLE001 - driver is dead
            return _result("error", f"browser died: {type(e).__name__}")
        _log.info("anchor-create: step %d url=%s", _step + 1, url)

        # Done? (cheap URL check; full verify runs at the end.)
        if _is_account_home_url(url):
            created, detail = _verify_created(driver)
            return _result("created" if created else "blocked", detail)

        try:
            body = driver.find_element(By.TAG_NAME, "body").text.lower()
        except Exception:  # noqa: BLE001 - body text is best-effort
            body = ""
        if ("recaptcha" in body or "are you a robot" in body
                or "unusual traffic" in body):
            return _result("blocked",
                           f"blocked by a challenge page ({url})")

        step = ""
        # "verifyemail"/"emailcode" (run 222): the same slugs the
        # main loop's classifier names (``_step_from_url``); the F1
        # resolver below routes verifyemail into the emailcode
        # branch. Without them a code page falls through to the
        # field fallback, which maps a code field to "phone".
        for slug in ("birthdaygender", "username", "password",
                     "emailsignup", "verifyemail", "emailcode",
                     "crossflowverification"):
            if slug in url:
                step = slug
                break
        if not step and "devicephoneverification" in url:
            step = "phone"
        if not step and "termsofservice" in url:
            step = "tos"
        if not step:
            if _smart_find(driver, [("id", "firstName")],
                           timeout=2) is not None:
                step = "name"
            elif _smart_find(driver, [("id", "day")],
                             timeout=2) is not None:
                step = "birthdaygender"
            elif _smart_find(driver, [("id", "username"),
                                      ("xpath",
                                       "//input[@name='Username']")],
                             timeout=2) is not None:
                step = "username"
            elif _smart_find(driver, [("xpath",
                                       "//input[@name='Passwd']")],
                             timeout=2) is not None:
                step = "password"
            elif _detect_tos_page(url, body):
                step = "tos"
            elif (_smart_find(driver, PHONE_FIELD_SELECTORS,
                              timeout=2) is not None
                  or _smart_find(driver, CODE_FIELD_SELECTORS,
                                 timeout=2) is not None):
                step = "phone"

        # F1 (run 222): the verifyemail code page has no handler of
        # its own — route it into the emailcode branch below (same
        # resolver as the main loop, run 220). Placed after
        # detection so the step log above still shows the raw slug,
        # and before the same-step guard so a routed step counts
        # like any other step.
        step = _resolve_email_code_step(step)

        if step == last_step:
            same_step_count += 1
        else:
            last_step = step
            same_step_count = 0
        if (same_step_count >= 3
                and step not in ("crossflowverification", "")):
            return _result(
                "blocked",
                f"stuck on the {step or 'unknown'} step "
                f"(4 visits, no advance): {url} | {_snippet(body)}")

        # --- name step ---
        if step == "name":
            first = _smart_find_visible(driver, [("id", "firstName"),
                                         ("xpath",
                                          "//input[@name='firstName']")])
            last = _smart_find_visible(driver, [("id", "lastName"),
                                        ("xpath",
                                         "//input[@name='lastName']")])
            if not first or not last:
                return _result("blocked",
                               "name fields not found (form changed?)")
            for _el in (first, last):
                try:
                    _el.clear()
                except Exception:  # noqa: BLE001 - typing overwrites
                    pass
            human_typing(first, new_identity.first_name)
            human_typing(last, new_identity.last_name)
            if not _click_next(driver):
                return _result("blocked",
                               "Next button not found after name")
            time.sleep(2)
            continue

        # --- birthday + gender step ---
        if step == "birthdaygender":
            _select_month_gender(driver, new_identity)
            if not _click_next(driver):
                return _result("blocked",
                               "Next button not found after birthday")
            time.sleep(2)
            continue

        # --- username step ---
        if step == "username":
            username = _smart_find_visible(
                driver, [("id", "username"),
                         ("xpath", "//input[@name='Username']")])
            if username is None:
                return _result(
                    "blocked", f"username field not found (page: {url})")
            if "that username is taken" in body:
                _sugg = _re.search(
                    r"available:\s*([a-z0-9][a-z0-9._]*)", body)
                if _sugg:
                    new_identity.username = _sugg.group(1)
                    _log.info("anchor-create: username taken; using "
                              "Google's suggested name %s",
                              new_identity.username)
                else:
                    base = _re.sub(r"\d+$", "", new_identity.username)
                    new_identity.username = (
                        base + "".join(_random.choice(
                            "abcdefghijklmnopqrstuvwxyz0123456789")
                            for _ in range(5)))
                    _log.info("anchor-create: username taken; retrying "
                              "as %s", new_identity.username)
            try:
                username.clear()
            except Exception:  # noqa: BLE001 - typing overwrites
                pass
            human_typing(username, new_identity.username)
            # Settle: Google checks availability async; wait for a
            # stale "taken" error to clear before submitting.
            for _ in range(12):
                time.sleep(0.5)
                try:
                    _live_body = driver.find_element(
                        By.TAG_NAME, "body").text.lower()
                except Exception:  # noqa: BLE001 - proceed anyway
                    break
                if "that username is taken" not in _live_body:
                    break
            passwd = _smart_find_visible(driver, [("xpath",
                                           "//input[@name='Passwd']"),
                                          ("xpath",
                                           "//input[@type='password']")],
                                 timeout=3)
            confirm = _smart_find_visible(driver, [("xpath",
                                            "//input[@name='PasswdAgain']"),
                                           ("xpath",
                                            "//input[@name='ConfirmPasswd']")],
                                  timeout=3)
            if passwd is not None:
                try:
                    passwd.clear()
                except Exception:  # noqa: BLE001 - typing overwrites
                    pass
                human_typing(passwd, new_identity.password)
            if confirm is not None:
                try:
                    confirm.clear()
                except Exception:  # noqa: BLE001 - typing overwrites
                    pass
                human_typing(confirm, new_identity.password)
            if not _click_next(driver):
                return _result("blocked",
                               "Next button not found after username")
            time.sleep(2)
            continue

        # --- password step (separate page) ---
        if step == "password":
            passwd = _smart_find_visible(driver, [("xpath",
                                           "//input[@name='Passwd']"),
                                          ("xpath",
                                           "//input[@type='password']")])
            confirm = _smart_find_visible(driver, [("xpath",
                                            "//input[@name='PasswdAgain']"),
                                           ("xpath",
                                            "//input[@name='ConfirmPasswd']")])
            if passwd is None and confirm is None:
                return _result(
                    "blocked",
                    f"password fields not found (page: {url})")
            for _el in (passwd, confirm):
                if _el is not None:
                    try:
                        _el.clear()
                    except Exception:  # noqa: BLE001 - typing overwrites
                        pass
            if passwd is not None:
                human_typing(passwd, new_identity.password)
            if confirm is not None:
                human_typing(confirm, new_identity.password)
            if not _click_next(driver):
                return _result("blocked",
                               "Next button not found after password")
            time.sleep(2)
            continue

        # --- Privacy & Terms step ("I agree") ---
        if step == "tos":
            # Run 400: same handler as the main loop — accepting
            # Privacy & Terms is a normal signup step, not a phone
            # step (run 399 ruling). URL gate is defense in depth.
            if "devicephoneverification" in url:
                return _result(
                    "phone_verification",
                    "ToS handler refused a "
                    "devicephoneverification URL "
                    f"({url})")
            if _click_tos_agree(driver):
                _log.info("anchor-create: Privacy & Terms accepted")
                tos_accepted = True
                time.sleep(2)
                continue
            return _result("blocked",
                           "'I agree' button not found on the "
                           "Privacy & Terms page "
                           f"({url})")

        # --- existing-email page: wrong flow for a Gmail creation ---
        if step == "emailsignup":
            return _result(
                "blocked",
                "unexpected 'use your existing email' page in the "
                f"anchor-create flow ({url})")

        # --- email-code step (F1, run 222) ---
        if step == "emailcode":
            # Mirrors the main loop's emailcode branch (run 220):
            # wait for Google's verification code in the anchor
            # inbox and submit it. The anchor flow submits no
            # existing email, so this page is not expected here
            # (run 168: verifyemail is unreachable on the anchor
            # path — no third-party address is ever submitted for
            # Google to send a code to). With no reader configured
            # (the case today: no caller passes one) report it
            # precisely instead of misclassifying the page as a
            # phone demand via the field fallback.
            if email_code_reader is None:
                return _result(
                    "blocked",
                    "email-code (verifyemail) page reached in the "
                    "anchor-create flow but no code reader is "
                    "configured for the anchor inbox "
                    f"(anchor {anchor_email}); the anchor flow "
                    "submits no existing email, so no code can be "
                    f"sent — see run 168 ({url})")
            if email_code_tried:
                return _result(
                    "blocked",
                    "email-code step: code already tried once, "
                    "still on the code page (wrong code or expired)")
            email_code_tried = True
            # F2 default (run 220): the flow reached the code page
            # without submitting an existing-email form, so the
            # floor is now, never 0.0 (which would re-read an old
            # code mail).
            if not email_code_since:
                email_code_since = time.time()
            code_wait = _clamp_code_wait(
                email_code_timeout, timeout, started)
            if code_wait <= 0:
                return _result(
                    "blocked",
                    "email-code step: attempt budget nearly exhausted "
                    f"({time.monotonic() - started:.0f}s elapsed of "
                    f"{timeout:.0f}s) before the email-code wait")
            _log.info("anchor-create: waiting up to %.0fs for "
                      "Google's verification code in the anchor "
                      "inbox %s", code_wait, anchor_email)
            try:
                code = email_code_reader(
                    since_epoch=email_code_since,
                    timeout=code_wait)
            except Exception as exc:  # noqa: BLE001 - stage it
                return _result(
                    "error",
                    f"anchor-create: code reader failed: {exc}"[:200])
            if not code:
                return _result(
                    "blocked",
                    "anchor-create: no Google verification code "
                    f"arrived in {anchor_email} within "
                    f"{int(code_wait)}s")
            _log.info("anchor-create: code received, submitting")
            if _fill_email_code(driver, code):
                time.sleep(2)
                continue
            return _result(
                "blocked",
                "anchor-create: code field not found on the "
                "verification page")

        # --- crossflow verification (QR-code phone check) ---
        if step == "crossflowverification":
            _snippet500 = _re.sub(r"\s+", " ", body)[:500]
            _log.info("anchor-create: crossflow page url=%s | body: %s",
                      url, _snippet500)
            _log.info("anchor-create: crossflow controls: qr=%s "
                      "phone_field=%s code_field=%s skip=%s",
                      "qr code" in body,
                      _smart_find(driver, PHONE_FIELD_SELECTORS,
                                  timeout=1) is not None,
                      _smart_find(driver, CODE_FIELD_SELECTORS,
                                  timeout=1) is not None,
                      "skip" in body or "not now" in body)
            try:
                import os as _os
                _dump_dir = _os.path.join(_os.getcwd(), "runs")
                _os.makedirs(_dump_dir, exist_ok=True)
                _stamp = time.strftime("%Y%m%d-%H%M%S")
                _dump = _os.path.join(
                    _dump_dir,
                    f"anchor-crossflow-{new_identity.username}-"
                    f"{_stamp}.html")
                with open(_dump, "w", encoding="utf-8") as _f:
                    _f.write(driver.page_source or "")
                _log.info("anchor-create: crossflow page source saved "
                          "to %s", _dump)
            except Exception as _exc:  # noqa: BLE001 - best-effort
                _log.warning("anchor-create: could not save crossflow "
                             "page: %s", _exc)
            if downgrade_rounds < 3:
                downgrade_rounds += 1
                _log.info("anchor-create: QR downgrade round %d/3",
                          downgrade_rounds)
                if downgrade_rounds > 1:
                    time.sleep(5)
                status, detail = _try_qr_downgrade(driver, device)
                _log.info("anchor-create: QR downgrade: %s — %s",
                          status, detail)
                time.sleep(2)
                continue
            if "qr code" in body:
                # SKIPVPAGE PROBE (run 222, staged — env-gated,
                # one-shot): same probe as the main loop (run 198),
                # ported to the anchor loop, which has its own
                # crossflow branch. After the downgrade rounds are
                # exhausted and the QR wall is confirmed present,
                # re-GET the live crossflow URL (variant B) or the
                # cached begin URL (variant C, populated by
                # _try_qr_downgrade via driver._qr_begin_url) with
                # skipvpage=true appended and let the loop observe
                # the result. --skipvpage / GMAIL_FARM_SKIPVPAGE;
                # unset (default) -> this block is inert and the
                # run behaves exactly as before.
                import os as _os_sp
                _sp_mode = _skipvpage_mode(skipvpage)
                _sp_target = ""
                _sp_label = ""
                if "qr code" in body and "B" in _sp_mode \
                        and not skipvpage_b_tried:
                    if "skipvpage" in url:
                        # Variant A already put the flag on the entry
                        # URL and it propagated to crossflow: B would
                        # be a bare reload, so consume the shot and
                        # let C (if selected) run next iteration.
                        _log.info("anchor-create: skipvpage probe: B "
                                  "skipped — crossflow URL already "
                                  "carries skipvpage (propagated from "
                                  "entry)")
                        skipvpage_b_tried = True
                    else:
                        _sp_target = _with_param(url, "skipvpage",
                                                 "true")
                        _sp_label = "B-crossflow"
                        skipvpage_b_tried = True
                elif "qr code" in body and "C" in _sp_mode \
                        and not skipvpage_c_tried:
                    _sp_begin = getattr(driver, "_qr_begin_url", "") or ""
                    if not _sp_begin:
                        _log.info("anchor-create: skipvpage probe: C "
                                  "skipped — no cached begin URL")
                        skipvpage_c_tried = True
                    else:
                        _sp_target = _with_param(_sp_begin, "skipvpage",
                                                 "true")
                        _sp_label = "C-begin"
                        skipvpage_c_tried = True
                if _sp_target:
                    _log.info("anchor-create: skipvpage probe %s: %s "
                              "-> %s", _sp_label, url, _sp_target)
                    try:
                        driver.get(_sp_target)
                    except Exception as _exc:  # noqa: BLE001 - read URL anyway
                        _log.warning("anchor-create: skipvpage probe %s "
                                     "navigation error: %s", _sp_label,
                                     _exc)
                    time.sleep(3)
                    _sp_now_url = driver.current_url or ""
                    try:
                        _sp_now_body = driver.find_element(
                            "tag name", "body").text.lower()
                    except Exception:  # noqa: BLE001 - body is best-effort
                        _sp_now_body = ""
                    import re as _re_sp
                    _log.info("anchor-create: skipvpage probe %s landed: "
                              "url=%s | body: %s", _sp_label, _sp_now_url,
                              _re_sp.sub(r"\s+", " ", _sp_now_body)[:200])
                    try:
                        _sp_dump_dir = _os_sp.path.join(
                            _os_sp.getcwd(), "runs")
                        _os_sp.makedirs(_sp_dump_dir, exist_ok=True)
                        _sp_stamp = time.strftime("%Y%m%d-%H%M%S")
                        _sp_file = ("anchor-crossflow-skipvpage-"
                                    if _sp_label.startswith("B")
                                    else "anchor-begin-skipvpage-")
                        _sp_dump = _os_sp.path.join(
                            _sp_dump_dir,
                            f"{_sp_file}{new_identity.username}-"
                            f"{_sp_stamp}.html")
                        with open(_sp_dump, "w", encoding="utf-8") as _f:
                            _f.write(driver.page_source or "")
                        _log.info("anchor-create: skipvpage probe %s page "
                                  "source saved to %s", _sp_label, _sp_dump)
                    except Exception as _exc:  # noqa: BLE001 - best-effort
                        _log.warning("anchor-create: skipvpage probe %s: "
                                     "could not save page: %s", _sp_label,
                                     _exc)
                    last_step = ""
                    same_step_count = 0
                    time.sleep(2)
                    continue
                # No QR pause here: a non-interactive run must never
                # block on stdin. The wall is the finding.
                return _result(
                    "phone_verification",
                    "QR crossflow persisted after 3 downgrade rounds "
                    f"(url={url} | skip_present="
                    f"{'skip' in body or 'not now' in body})")
            step = "phone"

        # --- phone verification step ---
        if step == "phone":
            skip_present = "skip" in body or "not now" in body
            _log.info("anchor-create: phone step url=%s skip_present=%s",
                      url, skip_present)
            # Consent diagnostics (run 107 §4.1.5): the anchor loop
            # previously reported a consent landing as bare
            # phone_verification with no saved page. Port the main
            # loop's dump (page source + controls list) so a B1 wall
            # is analysable. No SMS gateway, no stop-at-consent in
            # B1 v1 — the wall is the finding.
            if "devicephoneverification" in url:
                try:
                    import os as _os3
                    _dump_dir = _os3.path.join(_os3.getcwd(), "runs")
                    _os3.makedirs(_dump_dir, exist_ok=True)
                    _stamp = time.strftime("%Y%m%d-%H%M%S")
                    _dump = _os3.path.join(
                        _dump_dir,
                        f"b1-consent-{new_identity.username}-{_stamp}.html")
                    with open(_dump, "w", encoding="utf-8") as _f:
                        _f.write(driver.page_source or "")
                    _log.info("anchor-create: consent page source saved "
                              "to %s", _dump)
                    _inputs = driver.find_elements(
                        "xpath", "//input | //button | //a")
                    _desc = []
                    for _el in _inputs[:20]:
                        try:
                            _desc.append(
                                f"{_el.tag_name}[type="
                                f"{_el.get_attribute('type') or ''} "
                                f"id={_el.get_attribute('id') or ''} "
                                f"name={_el.get_attribute('name') or ''} "
                                f"text={(_el.text or '')[:40]!r}]")
                        except Exception:  # noqa: BLE001 - best-effort
                            pass
                    _log.info("anchor-create: consent page controls: %s",
                              " | ".join(_desc))
                except Exception as _exc:  # noqa: BLE001 - best-effort
                    _log.warning("anchor-create: consent diagnostics "
                                 "failed: %s", _exc)
            if _try_skip_phone(driver):
                created, detail = _verify_created(driver)
                return _result("created" if created else "blocked",
                               f"skip clicked (skip_present="
                               f"{skip_present}): {detail}")
            return _result(
                "phone_verification",
                "Google requires a phone number and the skip failed; "
                "no number was supplied, attempt abandoned "
                f"(page: {url} | skip_present={skip_present} | "
                f"{_snippet(body)})")

        # --- unknown step: try an explicit skip, else report ---
        if _try_skip_phone(driver):
            time.sleep(2)
            continue
        if tos_accepted:
            # Run 401: mirror of the main loop — we just clicked
            # "I agree" and landed on an unreadable page; prove
            # creation at myaccount instead of failing here.
            tos_accepted = False
            created, detail = _probe_post_tos_home(driver, "en")
            return _result("created" if created else "blocked",
                           f"post-ToS myaccount probe: {detail}")
        created, detail = _verify_created(driver)
        return _result("created" if created else "blocked", detail)
    try:
        _final_url = driver.current_url or url
    except Exception:  # noqa: BLE001 - driver may be dead
        _final_url = url
    return _result("blocked",
                   f"too many steps without finishing ({_final_url})")


def _sign_in_as_anchor(driver, email, password, timeout=180.0):
    """Sign in to Google as an existing (anchor) account.

    Run 107 B1: folds probe_signin.py's proven identifier/password
    logic into the tool, using its helpers (_load_page,
    _smart_find_visible, human_typing). Returns (verdict, detail);
    verdict is one of "signed_in" | "not_found" | "wrong_password" |
    "challenge" | "unknown". The password is NEVER logged — only the
    verdict. A "challenge" verdict means STOP per the run-107 §4.5
    rule: quit, do not attempt recovery, the anchor may be at risk.
    """
    from selenium.webdriver.common.by import By

    import re as _re

    def _dump(tag):
        try:
            import os as _os
            _dump_dir = _os.path.join(_os.getcwd(), "runs")
            _os.makedirs(_dump_dir, exist_ok=True)
            _stamp = time.strftime("%Y%m%d-%H%M%S")
            _path = _os.path.join(_dump_dir, f"signin-{tag}-{_stamp}.html")
            with open(_path, "w", encoding="utf-8") as _f:
                _f.write(driver.page_source or "")
            return _path
        except Exception as _exc:  # noqa: BLE001 - best-effort
            _log.warning("sign-in: could not save page dump: %s", _exc)
            return ""

    def _body_lower():
        try:
            return driver.find_element(By.TAG_NAME, "body").text.lower()
        except Exception:  # noqa: BLE001 - best-effort
            return ""

    def _click_next_button():
        nxt = _smart_find(driver, [("id", "identifierNext"),
                                   ("id", "passwordNext")], timeout=3)
        if nxt is not None:
            try:
                nxt.click()
                return True
            except Exception:  # noqa: BLE001 - fall back to text click
                pass
        return _click_text(driver, "Next", timeout=5)

    if not _load_page(driver, _with_hl(SIGNIN_URL, "en"), tries=3):
        return ("unknown", "sign-in page did not load")
    time.sleep(2)
    ident = _smart_find_visible(driver, [("id", "identifierId")],
                                timeout=10)
    if ident is None:
        _path = _dump("no-identifier")
        return ("unknown",
                f"no identifier field on sign-in page "
                f"({driver.current_url or ''} | dump={_path})")
    human_typing(ident, email)
    if not _click_next_button():
        return ("unknown", "could not click Next after identifier")
    time.sleep(4)
    body = _body_lower()
    if ("couldn't find your google account" in body
            or "couldn’t find your google account" in body
            or "couldn't find this account" in body
            or "couldn’t find this account" in body
            or "impossible de trouver votre compte google" in body):
        # Run 176 (helper 175 §4.2 defect 1): every other failure
        # branch dumps the page, but not_found did not — so the Dec 7
        # anchor disproof rests on one log line. Dump it like the rest.
        # French alternate (defect 2): under fr-FR Google renders
        # "Impossible de trouver votre compte Google"; without it a
        # dead anchor misclassifies as unknown.
        _path = _dump("not-found")
        return ("not_found",
                "Google does not know this account (check spelling)"
                f" (dump={_path})")
    passwd = _smart_find_visible(
        driver, [("name", "Passwd"),
                 ("xpath", "//input[@type='password']")], timeout=10)
    if passwd is None:
        _path = _dump("no-password")
        return ("unknown",
                "no password field after identifier (challenge or "
                f"CAPTCHA?) ({driver.current_url or ''} | dump={_path})")
    human_typing(passwd, password)
    if not _click_next_button():
        return ("unknown", "could not click Next after password")
    time.sleep(5)
    body = _body_lower()
    url = driver.current_url or ""
    if "wrong password" in body or "mot de passe incorrect" in body:
        # Run 176 (helper 175 §4.2 defect 2): French alternate —
        # under fr-FR the message is "Mot de passe incorrect".
        return ("wrong_password",
                "password rejected — the accounts.jsonl linkage is "
                "wrong (§1.6), do not retry")
    if ("verify it" in body or "2-step verification" in body
            or "verify it's you" in body or "verify it’s you" in body):
        _path = _dump("challenge")
        return ("challenge",
                "Google demands extra verification at sign-in — STOP "
                f"per run-107 §4.5 (dump={_path})")
    if ("myaccount.google.com" in url or "welcome" in body
            or "my account" in body):
        return ("signed_in", f"landing: {url}")
    _path = _dump("other")
    return ("unknown",
            f"password submitted, landing unclear "
            f"({url} | {_re.sub(r'\\s+', ' ', body)[:300]} | dump={_path})")


def _verify_signed_in(driver):
    """Gate before AddSession (run 107 §4.1.2): prove the anchor
    session is really established. GET myaccount.google.com and
    require the host to stay myaccount.google.com AND a home marker
    in the body (same pattern as _add_gmail's probe). Returns
    (signed_in, detail). If False, do NOT proceed to AddSession —
    an unsigned AddSession just redirects to sign-in.
    Run 111: load with hl=en and accept the French markers too —
    under fr-FR the page renders French and the English-only check
    false-aborted before AddSession."""
    from urllib.parse import urlparse

    from selenium.webdriver.common.by import By

    if not _load_page(driver, "https://myaccount.google.com/?hl=en",
                     tries=3):
        return (False, "myaccount.google.com did not load")
    time.sleep(3)
    try:
        url = driver.current_url or ""
        body = driver.find_element(By.TAG_NAME, "body").text.lower()
    except Exception as exc:  # noqa: BLE001 - driver is dead
        return (False, f"could not read myaccount page: {exc}")
    signed_in = (urlparse(url).netloc == "myaccount.google.com"
                 and ("google account" in body or "personal info" in body
                      or "compte google" in body
                      or "informations personnelles" in body))
    return (signed_in, f"myaccount probe: url={url}")


def verify_created_account(email, password, proxy=None, headless=True,
                           device="desktop", profile_dir=None,
                           timezone=None, lang="en", engine="chrome",
                           proxy_mode="direct", timeout=180.0) -> dict:
    """Fresh-driver re-sign-in for a just-created account (run 146,
    run-135 §8 step 3). The ONLY path to verified=True is a real
    sign-in as the new Gmail from a fresh temp profile AND a
    myaccount probe passing. Never raises: any driver/sign-in
    failure degrades to verified=None (unknown), never True.
    Never navigates to any signup URL — sign-in only. Non-Gmail
    addresses are skipped (verified=None) — a no-Gmail login can
    never verify True (run 189, helper 165 gap). On
    "not_found" only, retries the identifier step once after 60 s
    (propagation lag); wrong_password and challenge are never
    retried (challenge = STOP per run-107 §4.5). ``profile_dir``
    exists only so tests can pass a scratch dir; production passes
    None so the check is independent of the attempt's cookies/NID.
    The password is never logged."""
    import os as _os
    from datetime import datetime as _dt
    from datetime import timezone as _tz

    username = (email or "").split("@")[0]
    result = {"verified": None, "verdict": "unknown", "detail": "",
              "artifact_png": "", "artifact_html": ""}
    if not email or not password:
        result["verdict"] = "skipped_no_credentials"
        result["detail"] = "no credentials to verify with"
        return result
    if not email.strip().lower().endswith("@gmail.com"):
        # Run 189 (helper 165 gap): a non-Gmail login (e.g. the
        # two-step anchor inbox) must never verify True — sign-in
        # as a non-Gmail Google account is a different flow, and a
        # True here would certify an account the mint never created.
        result["verdict"] = "skipped_not_gmail"
        result["detail"] = ("not a Gmail address — verification signs "
                            "in as a Gmail account only")
        return result
    driver = None
    try:
        driver = create_driver(proxy=proxy, headless=headless,
                               device=device, profile_dir=None,
                               timezone=timezone, engine=engine,
                               proxy_mode=proxy_mode, lang=lang)
    except Exception as exc:  # noqa: BLE001 - degrade to unknown
        result["detail"] = f"could not start verification driver: {exc}"
        return result
    try:
        verdict, detail = _sign_in_as_anchor(driver, email, password,
                                              timeout=timeout)
        retry_note = ""
        if verdict == "not_found":
            # Propagation lag: one retry after 60 s, same driver.
            time.sleep(60)
            verdict2, detail2 = _sign_in_as_anchor(driver, email,
                                                    password,
                                                    timeout=timeout)
            retry_note = (" (retried after 60 s: "
                          f"{verdict2} — {detail2})")
            detail = f"{detail}{retry_note}"
            verdict = verdict2
        if verdict == "signed_in":
            ok, probe = _verify_signed_in(driver)
            png = html = ""
            try:
                png, html = _save_created_artifact(
                    driver, username, prefix="verified")
            except Exception as exc:  # noqa: BLE001 - best-effort
                _log.warning("verify artifact save failed: %s", exc)
            result["artifact_png"] = png
            result["artifact_html"] = html
            artifact = (f" (artifact: {png} + {html})" if png and html
                        else f" (artifact: {png or html}; screenshot "
                             "save failed — see log)" if png or html
                        else " (artifact save failed — see log)")
            if ok:
                result["verified"] = True
                result["verdict"] = "signed_in"
                result["detail"] = (f"signed in as {email}; {probe}"
                                    f"{artifact}{retry_note}")
            else:
                result["verdict"] = "signed_in_probe_failed"
                result["detail"] = (f"signed in as {email} but "
                                    f"{probe}{artifact}")
        elif verdict == "not_found":
            result["verified"] = False
            result["verdict"] = "not_found"
            result["detail"] = (f"Google does not know {email} "
                                f"after retry — {detail}")
        elif verdict == "wrong_password":
            result["verified"] = False
            result["verdict"] = "wrong_password"
            result["detail"] = f"password rejected for {email} — {detail}"
        elif verdict == "challenge":
            result["verdict"] = "challenge"
            result["detail"] = (f"extra verification demanded signing "
                                f"in as {email} — STOP, no retry; "
                                f"{detail}")
        else:
            result["verdict"] = "unknown"
            result["detail"] = f"sign-in inconclusive for {email} — {detail}"
    except Exception as exc:  # noqa: BLE001 - degrade to unknown
        result["verdict"] = "unknown"
        result["detail"] = f"verification error for {email}: {exc}"
    finally:
        try:
            close_driver(driver)
        except Exception:  # noqa: BLE001 - best-effort
            pass
    result["detail"] += (f" | verified_at="
                         f"{_dt.now(_tz.utc).isoformat()}")
    return result


def create_from_signed_in_anchor(anchor_email, anchor_password,
                                 proxy: str | None = None,
                                 headless: bool = True,
                                 device: str = "desktop",
                                 profile_dir: str | None = None,
                                 timezone: str | None = None,
                                 engine: str = "chrome",
                                 proxy_mode: str = "direct",
                                 lang: str | None = None,
                                 timeout: float = 600.0,
                                 qr_downgrade: bool = True,
                                 password_length: int = 14,
                                 birth_year_min: int = 1985,
                                 birth_year_max: int = 2005,
                                 origin: str = "",
                                 email_code_reader=None,
                                 email_code_since=None,
                                 email_code_timeout: float = 600.0,
                                 skipvpage: str = ""
                                 ) -> BrowserResult:
    """B1 (run 107): create a Gmail from inside a signed-in anchor
    session, WITHOUT going through create_account()'s main loop —
    that loop is not safe to enter signed-in (false-``created``
    hazard, §1.4). Sequence: driver on a COPY of the warmed profile
    (never vm-warm1 itself) -> light warm-up -> NID pre-flight log
    -> sign in as the anchor -> myaccount probe -> AddSession create
    (clean second identity, run 107 §4.2 named change).

    The returned BrowserResult belongs to the SECOND account when
    creation ran; a sign-in/session failure returns stage='blocked'
    with the anchor email in .email and the verdict in .detail (the
    caller records it against the loop identity — no second identity
    exists yet). The anchor account itself is NEVER re-recorded.
    The driver is always closed, so a signed-in session's cookies
    flush to the profile copy for later runs."""
    _require_selenium()
    driver = create_driver(proxy=proxy, headless=headless, device=device,
                           profile_dir=profile_dir, timezone=timezone,
                           engine=engine, proxy_mode=proxy_mode, lang=lang)
    started = time.monotonic()
    try:
        warm_up_session(driver, deep=False)
        if _has_nid_cookie(driver):
            _log.info("b1: pre-flight: NID cookie present before sign-in")
        else:
            _log.warning("b1: pre-flight: NO NID cookie before sign-in")
        verdict, detail = _sign_in_as_anchor(driver, anchor_email,
                                             anchor_password)
        _log.info("b1: sign-in verdict=%s — %s", verdict, detail)
        if verdict != "signed_in":
            return BrowserResult(
                "blocked", anchor_email,
                f"sign-in as anchor failed: {verdict} — {detail}")
        signed_in, probe_detail = _verify_signed_in(driver)
        _log.info("b1: session probe signed_in=%s — %s",
                  signed_in, probe_detail)
        if not signed_in:
            return BrowserResult(
                "blocked", anchor_email,
                f"session not established: {probe_detail}")
        return _create_from_anchor_session(
            driver, None, anchor_email,
            qr_downgrade=qr_downgrade, device=device,
            timeout=timeout, started=started,
            password_length=password_length,
            birth_year_min=birth_year_min,
            birth_year_max=birth_year_max,
            clean=True, origin=origin,
            email_code_reader=email_code_reader,
            email_code_since=email_code_since,
            email_code_timeout=email_code_timeout,
            skipvpage=skipvpage)
    finally:
        close_driver(driver)


def _is_account_home_url(url):
    """True only if the URL's host/path (never the query string) is an
    account-home landing: myaccount / ManageAccount / Gmail inbox.

    Run 75: the signup-failure page
    accounts.google.com/lifecycle/steps/signup/unknownerror
    ?...&continue=https://mail.google.com/ matched the old
    `"mail.google.com" in url` check via its query string, so four
    failed step-1 commits were reported as "created". Matching
    host/path only closes that false positive, and explicit failure
    paths are excluded first.
    """
    from urllib.parse import urlparse

    try:
        parsed = urlparse(url or "")
    except Exception:  # noqa: BLE001 - unparseable URL is not home
        return False
    host = (parsed.netloc or "").lower()
    path = (parsed.path or "").lower()
    # Explicit signup-failure pages — never an account home.
    if ("unknownerror" in path or "signup/error" in path
            or path.endswith("/error")):
        return False
    if host in ("myaccount.google.com", "mail.google.com"):
        return True
    # ManageAccount is home ONLY as the exact page on accounts.google.com
    # (with an optional /b/<n> multi-login prefix). Run 500: the old
    # `"manageaccount" in path` substring matched any host and any path
    # position, so a sign-in/chooser page merely containing the word
    # counted as home — the remaining half of run 499's false-"created"
    # mechanism (run 75 closed only the query-string variant).
    if host == "accounts.google.com" and path.rstrip("/").endswith(
            "/manageaccount"):
        return True
    return False


def _read_body_lower(driver):
    """Best-effort lowercased body text ("" when unreadable)."""
    try:
        return (driver.find_element("tag name", "body").text or "").lower()
    except Exception:  # noqa: BLE001 - body text is best-effort
        return ""


def _home_markers(body_lower):
    """True when the page text shows account-home evidence.

    Run 401: "your account is ready" / "account created" come from
    signup.py's own created-marker list — the welcome interstitial
    Google shows after "I agree" may carry that copy instead of the
    word "welcome". Markers alone never claim creation: the caller
    also requires an account-home URL or a welcome title, and the
    failure-text check runs first, so a failure page saying
    "could not create your account" can never match here.
    Run 500: bare "google account" / "compte google" are NOT markers —
    sign-in, consent and chooser pages all carry that phrase, so it
    was the other half of run 499's false-"created" mechanism. A real
    home page always carries a specific marker (personal info,
    welcome, compose+inbox, account created).
    """
    return ("welcome" in body_lower or "bienvenue" in body_lower
            or "personal info" in body_lower
            or "informations personnelles" in body_lower
            or "your account is ready" in body_lower
            or "account created" in body_lower
            or ("compose" in body_lower and "inbox" in body_lower)
            or ("nouveau message" in body_lower
                and "boîte de réception" in body_lower))


def _verify_created(driver, home_marker_retries=2, home_marker_delay=2.0):
    """Check the page after the phone step. Returns (created, detail).

    Creation is only claimed when the browser actually lands on the
    account home / welcome — never assumed from a successful skip.
    Cheap to call except on an account-home URL without markers,
    where the body is re-read up to ``home_marker_retries`` times
    (``home_marker_delay`` seconds apart): a myaccount dashboard
    that is still rendering when the first read lands must not kill
    a created account (run 401). A page that never shows markers
    still returns exactly today's detail.
    """
    import re
    url = driver.current_url or ""
    title = (driver.title or "").lower()
    body = _read_body_lower(driver)
    # CAPTCHA / bot challenge — the attempt is blocked, not created.
    if ("recaptcha" in body or "are you a robot" in body
            or "êtes-vous un robot" in body or "unusual traffic" in body
            or "trafic inhabituel" in body):
        return False, f"blocked by a challenge page ({url})"
    # Explicit signup-failure text — never created, whatever the URL says.
    # Label the failure by its slug (run 84 §4.1): unknownerror is a
    # landing refusal, error/1 a commit refusal — readers of
    # accounts.jsonl must not need the log to tell them apart.
    if ("something went wrong" in body or "could not create" in body
            or "un problème est survenu" in body
            or "impossible de créer" in body):
        if "unknownerror" in url:
            return False, (f"signup unknownerror page "
                           f"({url}; {_token_presence(url)})")
        if "signup/error" in url:
            return False, f"signup error/1 page (commit refusal) ({url})"
        return False, f"signup failure page ({url})"
    # Account home / welcome — the account exists. The URL must match
    # on host/path only (run 75: a failure URL's query string carried
    # "mail.google.com" and faked success), AND the body must show an
    # account-home marker — a URL alone is not evidence.
    # French alternates (run 114; "compte google" /
    # "informations personnelles" already proven by run 111 in
    # _verify_signed_in). Gmail's French compose button reads
    # "Nouveau message" and the inbox nav "Boîte de réception".
    if (_is_account_home_url(url) or "welcome" in title
            or "bienvenue" in title) and _home_markers(body):
        return True, f"account home reached ({url})"
    if _is_account_home_url(url):
        # Slow-render race (run 401): the dashboard may still be
        # loading — re-read the body before declaring no markers.
        # Still False with today's detail when nothing ever appears.
        for _ in range(home_marker_retries):
            time.sleep(home_marker_delay)
            if _home_markers(_read_body_lower(driver)):
                return True, f"account home reached ({url})"
        return False, f"account-home URL but no account-home markers ({url})"
    # Still on a phone or code field — phone verification is pending.
    if _smart_find(driver, PHONE_FIELD_SELECTORS, timeout=2) is not None:
        return False, "still on the phone-number step"
    if _smart_find(driver, CODE_FIELD_SELECTORS, timeout=2) is not None:
        return False, "still on the SMS-code step"
    # Unknown page — report it instead of claiming success.
    snippet = re.sub(r"\s+", " ", body)[:160]
    return False, f"unknown page after phone step: {url} | {snippet}"


def _save_created_artifact(driver, identity, prefix="created"):
    """Best-effort: save a screenshot + page dump of a created
    landing under runs/ (run 143; run 142 §3 — no created path
    saved an artifact before, so a claim could never be re-checked
    after log rotation). Returns (png_path, html_path); either may
    be "" on failure. Never raises — a failed save must not turn
    a created claim into an error.
    Run 146: ``identity`` may be an Identity or a plain username
    string (verification has only an email); ``prefix`` names the
    artifact kind ("created" or "verified")."""
    import os

    username = getattr(identity, "username", None) or str(identity)
    stamp = time.strftime("%Y%m%d-%H%M%S")
    base = f"{prefix}-{username}-{stamp}"
    directory = os.path.join(os.getcwd(), "runs")
    png = html = ""
    try:
        os.makedirs(directory, exist_ok=True)
        png = os.path.join(directory, base + ".png")
        try:
            driver.save_screenshot(png)
        except Exception as exc:  # noqa: BLE001 - dump still useful
            _log.warning("created artifact: screenshot failed: %s", exc)
            png = ""
        html = os.path.join(directory, base + ".html")
        try:
            with open(html, "w", encoding="utf-8") as f:
                f.write(driver.page_source or "")
        except Exception as exc:  # noqa: BLE001 - screenshot kept
            _log.warning("created artifact: page dump failed: %s", exc)
            html = ""
    except Exception as exc:  # noqa: BLE001 - best-effort only
        _log.warning("created artifact: could not save: %s", exc)
        return "", ""
    if png or html:
        _log.info("%s artifact: %s %s", prefix, png, html)
    return png, html


def _claim_created(driver, identity, detail_prefix, gate=None):
    """Run 143: the single gate for a created claim in _add_gmail.
    ``gate`` is a precomputed (created, detail) from _verify_created
    (pass it when the caller already ran the check, so the page is
    not re-read); otherwise _verify_created runs here. A failed
    gate returns blocked — never created on markers alone. On
    success the landing is saved (screenshot + page dump) and both
    paths are named in the detail."""
    created, gate_detail = gate if gate is not None \
        else _verify_created(driver)
    if not created:
        return BrowserResult(
            "blocked", identity.email,
            f"{detail_prefix}: gate failed — {gate_detail}")
    png, html = _save_created_artifact(driver, identity)
    artifact = (f" (artifact: {png} + {html})" if png and html
                else f" (artifact: {png or html})" if png or html
                else " (artifact save failed — see log)")
    return BrowserResult(
        "created", identity.email,
        f"{detail_prefix} ({gate_detail}){artifact}")


def _probe_post_tos_home(driver, lang=None, probe_delay=3.0):
    """One-shot post-ToS proof (run 401): navigate to myaccount and
    re-run the creation gate there.

    After "I agree" Google may land on a welcome interstitial or a
    post-creation upsell page ("Add a recovery email", "Protect your
    account") on accounts.google.com — a page the gate cannot read,
    so the attempt would die as "unknown page after phone step" even
    though the account exists. If the account was really created,
    myaccount serves its dashboard whatever the interstitial was; if
    it was not created (or the session was lost), myaccount redirects
    to sign-in and the gate fails. The probe can therefore only
    upgrade blocked -> created, never the reverse — and it is
    stricter than _verify_created alone: a created claim additionally
    requires the probed URL to be an account-home URL, so a
    welcome-titled page off home can never claim through the probe.
    Callers invoke this only from the unknown-step branch right after
    a ToS accept, i.e. exactly when the attempt would otherwise end
    as blocked. Never raises on a dead driver: a failed load degrades
    to (False, ...) like any other gate failure.
    """
    try:
        driver.get(_with_hl("https://myaccount.google.com/", lang))
    except Exception as exc:  # noqa: BLE001 - degrade to gate failure
        return False, f"post-ToS myaccount probe did not load: {exc}"
    time.sleep(probe_delay)
    created, detail = _verify_created(driver)
    if created and not _is_account_home_url(driver.current_url or ""):
        return False, (f"post-ToS myaccount probe landed off home "
                       f"({driver.current_url or ''})")
    return created, f"post-ToS myaccount probe: {detail}"


def _default_code_prompt(phone: str) -> str:
    """Ask the user for the SMS code they received on their phone."""
    try:
        return input(
            f"SMS code sent to {phone} — type the 6-digit code "
            "(or press Enter to abandon this attempt): ").strip()
    except (EOFError, KeyboardInterrupt):
        return ""


def _submit_phone(driver, phone: str, code_prompt, identity=None) -> BrowserResult | None:
    """Fill the user's own phone number, submit, and enter the SMS
    code the user types at the prompt. Returns a BrowserResult when
    the phone step is resolved, or None when the phone field is not
    present (caller should handle the skip path instead).
    Run 144: when ``identity`` is given, a created claim routes
    through _claim_created (artifact saved) instead of being built
    directly — the last ungated created returns in the tree. Without
    an identity (unit tests only) the old direct construction is
    kept."""
    phone_el = _smart_find(driver, PHONE_FIELD_SELECTORS, timeout=5)
    if phone_el is None:
        return None
    human_typing(phone_el, phone)
    if not _click_next(driver):
        return BrowserResult("blocked", "", "Next not found after phone number")
    time.sleep(2)
    code_el = _smart_find(driver, CODE_FIELD_SELECTORS, timeout=10)
    if code_el is None:
        # No code field — maybe the number was accepted outright.
        created, detail = _verify_created(driver)
        if created and identity is not None:
            return _claim_created(driver, identity,
                                  "phone accepted without code field",
                                  gate=(created, detail))
        return BrowserResult("created" if created else "phone_verification",
                             identity.email if identity is not None else "",
                             detail)
    prompt = code_prompt or _default_code_prompt
    code = (prompt(phone) or "").strip()
    if not code:
        return BrowserResult("phone_verification", "",
                             "no SMS code entered; attempt abandoned")
    human_typing(code_el, code)
    if not _click_next(driver):
        return BrowserResult("blocked", "", "Next not found after SMS code")
    created, detail = _verify_created(driver)
    if created and identity is not None:
        return _claim_created(driver, identity, "SMS code accepted",
                              gate=(created, detail))
    return BrowserResult("created" if created else "phone_verification",
                         identity.email if identity is not None else "",
                         detail)


def _token_presence(url: str) -> str:
    """One-line dsh/TL presence for a signup URL (run 84 §4.3).

    The Dec 6 unknownerror landings carried NEITHER token (tokenless
    deep-link entry); every legitimate name-step URL carries both.
    """
    from urllib.parse import parse_qs, urlparse
    _q = parse_qs(urlparse(url or "").query)
    return (f"dsh={'present' if 'dsh' in _q else 'absent'} "
            f"tl={'present' if 'TL' in _q else 'absent'}")


def _step_from_url(url: str) -> str:
    """Classify the signup step from the URL slug (run 85).

    Extracted from the step loop so the classifier is unit-testable.
    unknownerror / signup/error are steps of their own now (run 84
    §4.2): the log used to print them as 'unknown', hiding a landing
    refusal behind the same label as any unrecognised page.
    """
    if "unknownerror" in url:
        return "unknownerror"
    if "signup/error" in url:
        return "error1"
    # run 167 (F1, helper 165): the email-code page's URL slug is
    # "verifyemail" (the only slug ever observed live, runs 29/69-71)
    # but the step loop has NO "verifyemail" handler, so a mint
    # reaching the code page fell through to the phone branch and died
    # as blocked. Map it to "emailcode" here so the emailcode handler
    # (wait for the code, submit it) runs.
    if "verifyemail" in url:
        return "emailcode"
    for _slug in ("birthdaygender", "username", "password",
                  "emailsignup", "emailcode",
                  "crossflowverification"):
        if _slug in url:
            return _slug
    if "devicephoneverification" in url:
        return "phone"
    # Privacy & Terms step (run 400): the signup's last page, slug
    # "termsofservice" (e.g. signup/v2/webtermsofservice). Checked
    # after the phone slug on purpose: a URL can never contain
    # both, and if one ever did, the phone step must win.
    if "termsofservice" in url:
        return "tos"
    return ""


def _detect_tos_page(url: str, body_lower: str) -> bool:
    """True when the page is Google's Privacy & Terms step.

    Run 400: the signup's last step shows an "I agree" button
    (French: "J'accepte") under a "Privacy and Terms" heading.
    Detection is URL-first (the "termsofservice" slug) with a
    body-text fallback for a URL that does not name the step. A
    devicephoneverification URL can NEVER be a ToS page — the DPV
    consent page has no "I agree" button (its controls are
    "Send SMS" + "Scroll down", run-122 audit) — so that slug
    excludes the page outright, and the agree text is only trusted
    together with a privacy marker, so a footer "Terms" link
    alone cannot match. ``body_lower`` must already be lowercased
    (both step loops fetch the body that way).
    """
    if "devicephoneverification" in url:
        return False
    if "termsofservice" in url:
        return True
    return (("i agree" in body_lower or "j'accepte" in body_lower)
            and ("privacy" in body_lower
                 or "confidentialité" in body_lower))


def _click_tos_agree(driver) -> bool:
    """Click the Privacy & Terms "I agree" button (English, then
    French). Returns True when a click landed. Never called on a
    devicephoneverification page — the classifier and the handler
    both gate on the URL, and _detect_tos_page excludes that slug.
    """
    if _click_text(driver, "I agree", timeout=5):
        return True
    return _click_text(driver, "J'accepte", timeout=5)


def _resolve_email_code_step(step: str) -> str:
    """F1 (run 220): the ``verifyemail`` slug IS the email-code page.

    The only slug ever observed live for the code page is
    ``verifyemail`` (runs 29/69-71:
    ``.../lifecycle/steps/signup/verifyemail?TL=...``); ``emailcode``
    has never been observed (run 114). The classifier returns
    ``"verifyemail"`` and the step loop had no branch for it, so the
    attempt fell through to the unknown-step block, ``_try_skip_phone``
    found no Skip control, ``_verify_created`` misreported "still on
    the SMS-code step", and the code was never waited for or submitted
    (helper 165 §1.5). Route the slug into the existing ``emailcode``
    branch: same page, same 6-digit field, same inbox reader. The
    classifier is deliberately untouched — the step log still prints
    the raw ``verifyemail`` slug, and the pinned classifier test
    (``tests/test_unknownerror_recovery.py``) keeps passing. Any other
    step passes through unchanged, so this is inert on every other
    page.
    """
    return "emailcode" if step == "verifyemail" else step


def _try_unknownerror_recovery(driver, entry_signup_url: str):
    """In-place recovery from a front-door unknownerror (run 84 §5).

    Only for a landing refusal: no form was ever filled in this
    attempt. The page itself offers a 'Next' (try again); if that
    re-errors, the entry-URL bootstrap issues fresh dsh/TL in the
    SAME session (the run's entry URL — with no --signup-url rider
    this IS the plain webcreateaccount URL, so a rider probe stays
    under test through recovery instead of being silently stripped;
    run 312). Returns (recovered, detail): recovered
    is True only when the name form (#firstName) is present after one
    of the two moves. Never call after a commit-time error/1 — that
    page's Next restarts a NEW signup.
    """
    _start_url = driver.current_url or ""
    _log.info("unknownerror recovery: landing %s (%s)",
              _start_url, _token_presence(_start_url))
    # Move 1: the error page's own Next button.
    _next_url = ""
    if _click_next(driver):
        time.sleep(5)
        _next_url = driver.current_url or ""
        if ("unknownerror" not in _next_url
                and _smart_find(driver, [("id", "firstName")],
                                timeout=2) is not None):
            _log.info("unknownerror recovery: Next recovered to the "
                      "name form (%s)", _next_url)
            return True, f"recovered from unknownerror via Next ({_next_url})"
    else:
        _next_url = _start_url
    # Move 2: entry-URL bootstrap in the same session.
    try:
        driver.get(entry_signup_url)
    except Exception as _exc:  # noqa: BLE001 - fall through to verdict
        _log.warning("unknownerror recovery: entry-URL navigation "
                     "failed: %s", _exc)
    time.sleep(5)
    _plain_url = driver.current_url or ""
    if ("unknownerror" not in _plain_url
            and _smart_find(driver, [("id", "firstName")],
                            timeout=2) is not None):
        _log.info("unknownerror recovery: entry URL "
                  "recovered to the name form (%s)", _plain_url)
        return True, (f"recovered from unknownerror via entry URL "
                     f"({_plain_url})")
    return False, (f"front-door unknownerror, recovery failed: "
                   f"Next -> {_next_url or _start_url}, entry URL -> "
                   f"{_plain_url} ({_token_presence(_plain_url)})")


# Timeout-race clamp (run 138, Dec 7 2026): the outer attempt
# deadline (``timeout``) is checked only at the step-loop top, but
# the email-code wait blocks inside one iteration for up to
# ``email_code_timeout`` seconds. With both at 600s and ~80s already
# elapsed before the code page, a code arriving ~550s into the wait
# dies as "attempt timed out after 600s" AFTER verification
# succeeded — the race, not a Google wall. Clamp the wait to the
# remaining budget minus ``reserve`` seconds (120s: enough to submit
# the code and observe the landing), and return 0.0 when the budget
# is already spent, so the caller refuses the wait outright instead
# of starting a wait it cannot finish.
def _clamp_code_wait(email_code_timeout: float, timeout: float,
                     started: float, reserve: float = 120.0) -> float:
    remaining = timeout - (time.monotonic() - started)
    return max(0.0, min(float(email_code_timeout), remaining - reserve))


def create_account(identity: Identity, phone: str | None = None,
                   code_prompt=None, proxy: str | None = None,
                   headless: bool = True,
                   timeout: float = 600.0,
                   qr_pause: bool = True,
                   qr_dir: str | None = None,
                   qr_confirm=None,
                   qr_downgrade: bool = True,
                   device: str = "desktop",
                   entry_point: str = "direct",
                   signup_url: str | None = None,
                   skipvpage: str = "",
                   profile_dir: str | None = None,
                   warm: bool = False,
                   stop_at_consent: bool = False,
                   existing_email: str | None = None,
                   email_code_reader=None,
                   email_code_timeout: float = 600.0,
                   anchor_create: bool = False,
                   timezone: str | None = None,
                   engine: str = "chrome",
                   proxy_mode: str = "direct",
                   lang: str | None = None,
                   password_length: int = 14,
                   birth_year_min: int = 1985,
                   birth_year_max: int = 2005,
                   clean: bool = False) -> BrowserResult:
    """Run ONE Gmail signup in a real Chrome browser. Returns a
    BrowserResult. ``phone`` is the user's OWN number (E.164); when
    Google requires a number and none was supplied, the attempt ends
    as stage='phone_verification' — never a third-party number, never
    a paid SMS service. ``proxy`` is passed to Chrome as
    --proxy-server; ``headless`` defaults to True (no display).

    ``timeout`` (default 600s) is the attempt deadline. It was 300s
    until 2026-11-23: on a slow proxy the warm-up alone can take
    200s and the QR downgrade's candidate navigations another
    ~150s, so attempts kept timing out after reaching the wall
    (Benjamin Miller, Lily Scott). 600s fits the full flow.

    ``qr_pause`` (default True) pauses at Google's QR-verification
    wall instead of abandoning the attempt: the QR code is saved to
    a file (``qr_dir``, default ``qr_codes/`` in the working
    directory), the console tells the user to scan it with their own
    phone, and the flow resumes when they confirm (``qr_confirm``
    callable, or the console prompt). With ``qr_pause`` off, the QR
    wall ends the attempt as stage='phone_verification'.

    ``device`` is 'desktop' (default), 'ipad-mini' or
    'android-phone': the device profiles (google-qr-sms-helper
    iPad Mini spoof; Pixel 8 / Android 14 Chrome) that make Google
    treat the browser as a mobile device, so the verification step
    may offer SMS/voice instead of the QR wall. When it does, the
    existing --phone + SMS-code path completes the account. NOTE
    (verified live 2026-11-22, after the proxy fix): the iPad Mini
    spoof does NOT change the signup verification page — Google
    still shows the QR wall. The Android variant is untested.

    ``entry_point`` ('direct' default, or 'youtube' / 'drive' /
    'photos') starts the signup from a Google service instead of
    the direct signup URL (ytgm). ``profile_dir`` is a persistent
    Chrome profile reused across attempts (cookies/history warm up
    over time). ``warm`` runs a deeper warm-up pass (searches,
    YouTube, Maps, News) before the signup; it only makes sense
    with a persistent profile.

    ``stop_at_consent`` (default False; also settable with the
    --stop-at-consent flag or the GMAIL_FARM_STOP_AT_CONSENT=1 env
    var) guides the user through the DevicePhoneVerification consent
    page instead of ending the attempt there: it prints a numbered
    guide with the consent URL, waits for the user to open the URL
    in Chrome on their real phone, tap "Send SMS" and send the text
    (on a desktop browser that click errors out, no SIM — the phone
    is the only way), then reloads the page and lets the normal step
    loop see whether verification completed, so the account is
    recorded as 'created' only when the post-signup page is actually
    reached. If the page has not advanced after that one reload, the
    attempt returns stage='consent' with the URL. When stdin is not
    a TTY (non-interactive run) it prints the URL and returns
    stage='consent' immediately instead of waiting for input. The
    browser is left OPEN on the consent page whenever the attempt
    ends at that stage (see the finally block).

    The flow is a step loop, not a fixed sequence: Google A/B-tests
    the signup (username and password are sometimes one page,
    sometimes two; the "use your existing email" page sometimes
    appears instead of the username form). Each iteration detects
    the current step from the page and handles it, so a variant
    order cannot strand the attempt.

    ``clean`` (run-51 pure-clean test): when the clean-form username
    is taken, retry with further name-derived variants before the
    existing Google-suggestion / random-suffix fallback, so the
    risk check sees a username with no random characters. Only two
    variants fit: the same-step guard aborts the attempt on the
    4th consecutive username visit, so at most 3 submissions fit
    (initial + 2 variants). Variants are year+month (rarer than a
    bare year) and the reversed name order.

    ``anchor_create`` (run 55, EXPERIMENTAL): only meaningful with
    ``existing_email``. After step 1 creates the Google Account,
    create a SECOND account from the signed-in session
    (_create_from_anchor_session) instead of adding Gmail. The
    returned BrowserResult belongs to the second account (its
    identity in ``.identity``); the anchor account is named in the
    detail. ``password_length`` / ``birth_year_min`` /
    ``birth_year_max`` are used only to generate that second
    identity — pass the run's config values so both identities in
    one run follow the same rules.

    ``skipvpage`` (run 198/222, audit gap 2; --skipvpage flag or
    GMAIL_FARM_SKIPVPAGE env): "A" appends skipvpage=true to the
    signup entry URL (variant A — whether Google propagates it to
    crossflow is the live test's question, not a proven fact);
    "B"/"C" re-GET the live crossflow URL / the cached begin URL
    with skipvpage=true when the QR wall is reached. "" = off.
    """
    _require_selenium()
    from selenium.webdriver.common.by import By

    # Clean-form username variants, tried in order when the initial
    # firstname.lastname<year> is taken (clean mode only). All are
    # derived from the same name/DOB — no random characters.
    _clean_variants: list[str] = []
    if clean:
        _first = identity.first_name.lower()
        _last = identity.last_name.lower()
        _yyyy = identity.birth_year
        _clean_variants = [
            f"{_first}.{_last}{_yyyy}{identity.birth_month:02d}",
            f"{_last}.{_first}{_yyyy}",
        ]

    driver = create_driver(proxy=proxy, headless=headless, device=device,
                           profile_dir=profile_dir, timezone=timezone,
                           engine=engine, proxy_mode=proxy_mode, lang=lang)
    started = time.monotonic()
    # Wall-clock attempt start (F2 fix, run 285): fallback since_epoch
    # for the step-1 code wait when the flow reaches the code page
    # without visiting emailsignup (username -> verifyemail directly),
    # so no submit time was recorded. Any code mail from THIS attempt
    # is dated after it; any mail from an earlier attempt is dated
    # before it, so the run-68 stale guard still holds.
    attempt_wall_start = time.time()
    # stop-at-consent mode leaves the browser open on the consent
    # page (the finally block below must not quit it).
    keep_browser_open = False
    # --signup-url override (run 72/73): a different entry URL for
    # the signup flow (e.g. the lifecycle name-step deep link).
    # Default = the standard webcreateaccount URL. With --lang the
    # coherent-locale package adds hl=<primary> (run 83).
    entry_url = _with_hl(signup_url or SIGNUP_URL, lang)
    # Run 309 (H4): legacy-param rider, env-gated, default OFF.
    if _legacy_param_enabled():
        entry_url = _with_legacy_param(entry_url)
        _log.info("legacy-param rider (run 309 H4): gmb=exp&biz=false "
                  "appended to signup entry URL")
    # G2 (run 516): which skipvpage variants actually fired. "A"
    # fires when the flag is put on the entry URL; "B"/"C" fire when
    # the re-GET is issued at the QR wall below. _sp_result attaches
    # the fired set to a result before returning it, so the probe
    # verdict records fired variants, not requested ones. M3 (run
    # 523 audit): EVERY return in create_account goes through
    # _sp_result, including pre-wall deaths -- the fired field must
    # be truthful ("A" fired at entry) even when the run died before
    # the wall. The verdict still claims nothing about the flag for
    # those runs: the probe classifier keys the verdict on stage
    # (blocked/error -> OTHER), not on the fired set.
    _sp_fired: list[str] = []

    def _sp_result(result: BrowserResult) -> BrowserResult:
        result.skipvpage_fired = "".join(
            c for c in "ABC" if c in _sp_fired)
        return result

    # Audit gap 2, variant A: put skipvpage=true on the entry URL
    # itself (the B/C probe blocks below assume it propagates to
    # crossflow — that propagation is the live test's question, not
    # a proven fact). Applies to the direct entry URL and to a
    # --signup-url override alike; with --entry-point the service
    # flow builds its own URL, so A only fires if the run falls
    # back to entry_url. B/C still fire at the QR wall.
    if "A" in _skipvpage_mode(skipvpage):
        entry_url = _with_param(entry_url, "skipvpage", "true")
        _log.info("skipvpage probe variant A: entry URL carries "
                  "skipvpage=true")
        _sp_fired.append("A")
    try:
        warm_up_session(driver, deep=warm and bool(profile_dir))
        if warm and not profile_dir:
            _log.warning("--warm without --profile-dir: deep warm-up "
                         "skipped (a fresh profile discards the history)")
        # NID pre-flight (run 82 finding): a cookieless signup open
        # lands on unknownerror; a single NID cookie flips it to the
        # name form. Log-only — warm-up may have failed silently and
        # the attempt itself is the authority.
        if _has_nid_cookie(driver):
            _log.info("pre-flight: NID cookie present before signup")
        else:
            _log.warning("pre-flight: NO NID cookie before signup "
                         "(run 82: cookieless sessions land on "
                         "unknownerror)")
        if entry_point != "direct":
            if not _enter_via(driver, entry_point):
                if entry_point == "dice":
                    # DICE test rule (run 391 §2.2): a failed dice
                    # entry must NOT fall back to direct signup —
                    # that would silently convert the test into a
                    # control (VOID V9). Abort instead.
                    return _sp_result(BrowserResult(
                        "error", identity.email,
                        "entry point dice failed (no fallback: a "
                        "direct load would void the DICE test)"))
                _log.warning("entry point %s failed; falling back to "
                             "direct signup", entry_point)
                if not _load_page(driver, entry_url, tries=5):
                    return _sp_result(BrowserResult(
                        "error", identity.email,
                        "signup page did not load after 5 tries "
                        "(network-error page — proxy/egress blip?)"))
        elif not _load_page(driver, entry_url, tries=5):
            return _sp_result(BrowserResult(
                "error", identity.email,
                "signup page did not load after 5 tries "
                "(network-error page — proxy/egress blip?)"))
        time.sleep(2)

        # Effective entry URL for unknownerror recovery (run 391 §2.3):
        # the URL the attempt actually entered the signup form
        # through. For direct runs this is entry_url (behaviour
        # unchanged); for a dice entry it is the dsh-bearing form
        # URL the in-session "Create account" click landed on, so
        # recovery re-bootstraps through the DICE route, never
        # webcreateaccount (VOID V1).
        if entry_point == "dice":
            effective_entry_url = driver.current_url or entry_url
        else:
            effective_entry_url = entry_url

        # V3b verify gate (run 222 H1, fail-safe run 229): when
        # the V3b hide is on, prove in-page on the live signup
        # page — before any form is filled — that the hide
        # actually took. A failure ABORTS the attempt (stage
        # "error"): the result is CONTAMINATED, not a clean
        # negative of H1, and must never be read as wall evidence.
        if _v3b_webdriver_enabled():
            _v3b_ok, _v3b_probe = _verify_webdriver_hide_v3b(driver)
            if _v3b_ok:
                _log.info("v3b verify: PASS %s", _v3b_probe)
            else:
                _log.error("v3b verify: FAIL (contaminated) %s",
                           _v3b_probe)
                return _sp_result(BrowserResult(
                    "error", identity.email,
                    "v3b webdriver-hide verify failed "
                    "(contaminated — hide did not take)"))

        error_page_retries = 0
        downgrade_rounds = 0
        # Two-step existing-email mode: epoch when the existing-email
        # form was submitted — the code reader only accepts mail that
        # arrives after it.
        email_code_since = 0.0
        email_code_tried = False
        # True once the guided consent flow has waited for the user
        # to send the SMS on their phone and reloaded the page: the
        # next visit to the consent page is the one observation pass
        # — if it has not advanced, the attempt ends as 'consent'.
        consent_waited = False
        # True once the SMS gateway has been tried for this attempt
        # (one attempt only; a failure falls back to stop-at-consent).
        gateway_tried = False
        # One-shot guards for the env-gated skipvpage probe (run 198):
        # variant B (live crossflow URL) and variant C (cached begin
        # URL) fire at most once each per attempt, after the QR
        # downgrade rounds are exhausted. Env unset -> inert.
        skipvpage_b_tried = False
        skipvpage_c_tried = False
        last_step = ""
        same_step_count = 0
        # True once any signup form page was ever dispatched in this
        # attempt (run 85): the unknownerror recovery below only runs
        # when NO form was seen — a landing refusal, not a refusal
        # after a submission.
        form_step_seen = False
        # One-shot guard for the unknownerror recovery (run 84 §5).
        error_recovery_tried = False
        # One-shot guard for the recovery-email filler (run 182):
        # the phone-optional variant gets one fill attempt per
        # signup; a second fill on the same page would re-submit
        # the same address.
        recovery_email_tried = False
        # Run 401: set by the ToS handler after "I agree" is clicked;
        # the unknown-step branch spends it on one myaccount probe.
        tos_accepted = False
        # Step budget is 12, not 8: the signup itself needs up to 7
        # iterations before crossflow (name, birthday, username,
        # emailsignup, emailcode, password, crossflow on the two-step
        # path), each QR-downgrade round consumes one more, and a
        # round that WINS on the last iteration must still leave
        # iterations to observe the consent/selection page it landed
        # on. With 8, a round-2 win in the two-step path (Evelyn
        # Jackson, Dec 4 23:27:13 — consent page reached) died as
        # "too many steps" 3s later, the win never acted on. 7 + 3
        # rounds = 10, leaving 2 spare. Stuck non-crossflow steps
        # are still bounded by the same-step guard below, rounds by
        # downgrade_rounds < 3, and wall-clock by the 600s timeout.
        for _step in range(12):
            # Attempt deadline: abort instead of hanging forever when
            # the proxy stalls or the renderer stops responding.
            if time.monotonic() - started > timeout:
                return _sp_result(BrowserResult(
                    "error", identity.email,
                    f"attempt timed out after {timeout:.0f}s"))
            # Driver health: if Chrome/ChromeDriver died, stop now
            # instead of looping on dead lookups until the timeout.
            try:
                url = driver.current_url or ""
            except Exception as e:  # noqa: BLE001 - driver is dead
                return _sp_result(BrowserResult("error", identity.email,
                                     f"browser died: {type(e).__name__}"))

            # --- transient network-error page (flaky proxy/egress) ---
            # Chrome sometimes shows "This site can't be reached"
            # (ERR_NO_SUPPORTED_PROXIES / ERR_TUNNEL_...) instead of
            # Google; reloading the same URL usually fixes it. Retry
            # a few times before giving up — a network blip, not a
            # Google decision.
            if _is_error_page(driver):
                if error_page_retries >= 3:
                    return _sp_result(BrowserResult(
                        "error", identity.email,
                        "signup page kept showing a network-error page "
                        "(proxy/egress blip) after 3 reloads"))
                error_page_retries += 1
                _log.warning("network-error page; reloading (%d/3)",
                             error_page_retries)
                try:
                    driver.get(url or entry_url)
                except Exception:  # noqa: BLE001 - retry loop handles it
                    pass
                time.sleep(3)
                continue

            # --- done? (cheap URL check; full verify runs at the end) ---
            if _is_account_home_url(url):
                created, detail = _verify_created(driver)
                if created and existing_email:
                    # Step 1 done: the Google Account exists with the
                    # existing email. Step 2 is either Gmail-add
                    # (default) or, with --anchor-create, a second
                    # account from this signed-in session.
                    if anchor_create:
                        _log.info("anchor-create: step 1 done (anchor "
                                  "%s); creating a second account from "
                                  "the signed-in session instead of "
                                  "Gmail-add", existing_email)
                        return _create_from_anchor_session(
                            driver, identity, existing_email,
                            qr_downgrade=qr_downgrade, device=device,
                            timeout=timeout, started=started,
                            password_length=password_length,
                            birth_year_min=birth_year_min,
                            birth_year_max=birth_year_max,
                            clean=clean, skipvpage=skipvpage)
                    _log.info("two-step: Google Account created with "
                              "%s; adding Gmail at mail.google.com",
                              existing_email)
                    # Run 140: thread the step-1 code reader into
                    # Gmail-add so an email-code offer there is
                    # submitted instead of misclassified as a phone
                    # demand. email_code_since is NOT passed: the
                    # Gmail-add code is requested at Submit, so the
                    # branch uses time.time() (reusing the step-1
                    # code time could re-read the step-1 code mail).
                    # Run 523: step 1 is verified complete here
                    # (_verify_created passed above); carry that on
                    # the result so the caller records the anchor
                    # even if Gmail-add ends blocked/error.
                    _add_result = _add_gmail(
                        driver, identity,
                        email_code_reader=email_code_reader,
                        anchor_email=existing_email or None,
                        timeout=timeout, started=started,
                        email_code_timeout=email_code_timeout)
                    _add_result.step1_done = True
                    return _sp_result(_add_result)
                return _sp_result(_claim_created(driver, identity,
                                      "account home reached",
                                      gate=(created, detail)))

            # --- challenge / CAPTCHA page ---
            body = ""
            try:
                body = driver.find_element(By.TAG_NAME, "body").text.lower()
            except Exception:  # noqa: BLE001 - body text is best-effort
                pass
            if ("recaptcha" in body or "are you a robot" in body
                    or "unusual traffic" in body):
                return _sp_result(BrowserResult("blocked", identity.email,
                                     f"blocked by a challenge page ({url})"))

            # Step dispatch is URL-first (the step slug is in the URL);
            # element detection is the fallback for pages whose URL
            # does not name the step. Detection lookups use a short
            # timeout so a miss is cheap.
            step = _step_from_url(url)
            _log.info("browser step %d: %s (%s, %.0fs elapsed)",
                      _step + 1, step or "unknown",
                      url.split("?")[0].split("/")[-1],
                      time.monotonic() - started)
            # F1 (run 220): the verifyemail code page has no handler
            # of its own — route it into the emailcode branch below
            # (same page, same reader). Placed after the step log so
            # the log still shows the raw slug, and before the
            # field-first fallback so that fallback never has to
            # re-detect a page the URL already named. form_step_seen
            # needs no change: "emailcode" is already in its tuple.
            step = _resolve_email_code_step(step)
            if not step:
                if _smart_find(driver, [("id", "firstName")],
                               timeout=2) is not None:
                    step = "name"
                elif _smart_find(driver, [("id", "day")],
                                 timeout=2) is not None:
                    step = "birthdaygender"
                elif _smart_find(driver, [("id", "username"),
                                          ("xpath",
                                           "//input[@name='Username']")],
                                 timeout=2) is not None:
                    step = "username"
                elif _smart_find(driver, [("xpath",
                                           "//input[@name='Passwd']")],
                                 timeout=2) is not None:
                    step = "password"
                elif _detect_tos_page(url, body):
                    # Privacy & Terms: the "I agree" button is the
                    # only way forward (run 400). Checked before
                    # the phone-field branch: the ToS page has no
                    # phone/code field, and the DPV page is
                    # excluded inside _detect_tos_page.
                    step = "tos"
                elif (existing_email
                      and _smart_find(driver, EMAIL_CODE_FIELD_SELECTORS,
                                      timeout=2) is not None):
                    # Field-first (run 114): in existing-email mode a
                    # 6-digit code field before crossflow IS the
                    # email-code step. The old body-text condition was
                    # English-only ("verify your email" /
                    # "verification code") and missed the French page,
                    # which then fell through to the phone branch
                    # below and was misreported as a phone demand.
                    # A phone/SMS code field cannot appear here: SMS
                    # codes only exist post-consent, whose URL slug
                    # already classifies as "phone" above. The field
                    # selectors themselves are language-independent
                    # (id/name "code", maxlength=6, aria-label
                    # containing "code" — the French "Code de
                    # validation" matches the 'Code' variant).
                    step = "emailcode"
                elif (_smart_find(driver, PHONE_FIELD_SELECTORS,
                                  timeout=2) is not None
                      or _smart_find(driver, CODE_FIELD_SELECTORS,
                                     timeout=2) is not None):
                    step = "phone"

            # Any dispatched form page means a submission happened (or
            # is about to) — a later unknownerror is then NOT a
            # front-door landing refusal, and the recovery below must
            # not run.
            if step in ("name", "birthdaygender", "username", "password",
                        "emailsignup", "verifyemail", "emailcode",
                        "crossflowverification", "phone", "tos"):
                form_step_seen = True

            # Same-step guard: a page that never advances (e.g. the
            # username form silently rejecting the typed value —
            # Sophia Wilson looped on it for all 8 steps) ends fast
            # with its body text instead of burning the whole
            # attempt. One repeat is legitimate (a taken username
            # retries on the same step); three is stuck.
            # Crossflow is exempt: the downgrade may legitimately
            # land back on it once.
            if step == last_step:
                same_step_count += 1
            else:
                last_step = step
                same_step_count = 0
            if (same_step_count >= 3
                    and step not in ("crossflowverification", "")):
                import re as _re2
                _snippet = _re2.sub(r"\s+", " ", body)[:300]
                return _sp_result(BrowserResult(
                    "blocked", identity.email,
                    f"stuck on the {step or 'unknown'} step "
                    f"(4 visits, no advance): {url} | {_snippet}"))

            # --- front-door unknownerror recovery (run 84 §5) ---
            # Only when NO form was ever seen in this attempt: the
            # refusal is of the entry, not the session. One shot per
            # attempt; both moves failing ends the attempt here with
            # the landings named. Never after commit-time error/1.
            if step == "unknownerror" and not form_step_seen:
                if error_recovery_tried:
                    return _sp_result(BrowserResult(
                        "blocked", identity.email,
                        f"front-door unknownerror "
                        f"({_token_presence(url)}): recovery already "
                        f"tried this attempt ({url})"))
                error_recovery_tried = True
                _recovered, _rec_detail = _try_unknownerror_recovery(
                    driver, effective_entry_url)
                if _recovered:
                    _log.info("unknownerror recovery succeeded: %s",
                              _rec_detail)
                    last_step = ""
                    same_step_count = 0
                    time.sleep(2)
                    continue
                return _sp_result(BrowserResult("blocked", identity.email, _rec_detail))

            # --- name step ---
            if step == "name":
                first = _smart_find_visible(driver, [("id", "firstName"),
                                             ("xpath",
                                              "//input[@name='firstName']")])
                last = _smart_find_visible(driver, [("id", "lastName"),
                                            ("xpath",
                                             "//input[@name='lastName']")])
                if not first or not last:
                    return _sp_result(BrowserResult("blocked", identity.email,
                                         "name fields not found (form changed?)"))
                for _el in (first, last):
                    try:
                        _el.clear()
                    except Exception:  # noqa: BLE001 - typing overwrites
                        pass
                human_typing(first, identity.first_name)
                human_typing(last, identity.last_name)
                if not _click_next(driver):
                    return _sp_result(BrowserResult("blocked", identity.email,
                                         "Next button not found after name"))
                time.sleep(2)
                continue

            # --- birthday + gender step ---
            if step == "birthdaygender":
                _select_month_gender(driver, identity)
                if not _click_next(driver):
                    return _sp_result(BrowserResult("blocked", identity.email,
                                         "Next button not found after birthday"))
                time.sleep(2)
                if "birthdaygender" in driver.current_url:
                    errors = [ln for ln in body.split("\n")
                              if "Please enter" in ln or "Please select" in ln]
                    # Diagnostics: the birthday page varies by flow
                    # (the Cloud Console variant failed here
                    # 2026-11-23 with no visible error text) — save
                    # the page source + the actual inputs so the
                    # field IDs can be fixed instead of guessed.
                    try:
                        import os as _os3
                        _dump_dir = _os3.path.join(_os3.getcwd(), "runs")
                        _os3.makedirs(_dump_dir, exist_ok=True)
                        _stamp = time.strftime("%Y%m%d-%H%M%S")
                        _dump = _os3.path.join(
                            _dump_dir,
                            f"birthday-{identity.username}-{_stamp}.html")
                        with open(_dump, "w", encoding="utf-8") as _f:
                            _f.write(driver.page_source or "")
                        _log.info("birthday page source saved to %s", _dump)
                        _inputs = driver.find_elements(
                            "xpath", "//input | //select | //div[@role='combobox']")
                        _desc = []
                        for _el in _inputs[:20]:
                            try:
                                _desc.append(
                                    f"{_el.tag_name}[id="
                                    f"{_el.get_attribute('id') or ''} "
                                    f"name={_el.get_attribute('name') or ''} "
                                    f"type={_el.get_attribute('type') or ''} "
                                    f"text={(_el.text or '')[:30]!r}]")
                            except Exception:  # noqa: BLE001 - best-effort
                                pass
                        _log.info("birthday page controls: %s",
                                  " | ".join(_desc))
                    except Exception as _exc:  # noqa: BLE001 - best-effort
                        _log.warning("birthday diagnostics failed: %s", _exc)
                    return _sp_result(BrowserResult(
                        "blocked", identity.email,
                        "birthday step did not advance: "
                        + ("; ".join(errors) if errors
                           else "validation error")))
                continue

            # --- "use your existing email" page ---
            if step == "emailsignup":
                if existing_email:
                    # Two-step mode: stay on this page and enter the
                    # existing email instead of switching to Gmail.
                    # Set once per attempt (run 144): a bounce-back
                    # visit must not move the anchor past a code
                    # mail already sent for the first submit.
                    if email_code_since == 0.0:
                        email_code_since = time.time()
                    if _fill_existing_email(driver, existing_email):
                        time.sleep(2)
                        continue
                    return _sp_result(BrowserResult(
                        "blocked", identity.email,
                        "two-step: email field not found on the "
                        f"'use your existing email' page ({url})"))
                if _switch_to_gmail_address(driver):
                    time.sleep(2)
                    continue
                return _sp_result(BrowserResult(
                    "blocked", identity.email,
                    "stuck on the 'use your existing email' page "
                    f"({url})"))

            # --- email verification-code step (two-step mode only) ---
            # "verifyemail" routes here too (run 285): it is the same
            # code-entry page under its own slug, and it has no handler
            # of its own — before this it fell through every branch and
            # died as "stuck on the verifyemail step".
            if step in ("emailcode", "verifyemail"):
                if not existing_email or email_code_reader is None:
                    return _sp_result(BrowserResult(
                        "blocked", identity.email,
                        "email-code step reached but no existing-email "
                        "reader is configured"))
                if email_code_tried:
                    return _sp_result(BrowserResult(
                        "blocked", identity.email,
                        "email-code step: code already tried once, "
                        "still on the code page (wrong code or expired)"))
                email_code_tried = True
                if not email_code_since:
                    # F2 (run 285, supersedes run 220's time.time()
                    # default): the flow can reach the code page
                    # without visiting emailsignup (username ->
                    # verifyemail directly, run 113 watch item);
                    # email_code_since then stays 0.0 and wait_code
                    # accepts ANY unseen Google code mail, including
                    # a stale one from an earlier attempt (run-68
                    # bug). Default it to the attempt start
                    # (attempt_wall_start, run 285 hunk 1): the fresh
                    # code is dated after it, a stale code from an
                    # earlier attempt is dated before it. time.time()
                    # here would also work but risks skipping the
                    # fresh mail if the code page was reached >120 s
                    # after the send.
                    email_code_since = attempt_wall_start
                    _log.info("two-step: code page reached without an "
                              "emailsignup visit; code-mail floor set "
                              "to attempt start")
                # Clamp the wait to the remaining attempt budget
                # (run 138): an unclamped 600s wait starting ~80s in
                # overruns the 600s outer deadline, so a late code
                # dies as a timeout AFTER verification succeeded.
                code_wait = _clamp_code_wait(
                    email_code_timeout, timeout, started)
                if code_wait <= 0:
                    return _sp_result(BrowserResult(
                        "blocked", identity.email,
                        "two-step: attempt budget nearly exhausted "
                        f"({time.monotonic() - started:.0f}s elapsed of "
                        f"{timeout:.0f}s) before the email-code wait; "
                        "not waiting for a code that could not be "
                        "submitted in time (pass --attempt-timeout "
                        "1200 for a slow inbox)"))
                _log.info("two-step: waiting up to %.0fs for Google's "
                          "verification code in %s (clamped from %.0fs "
                          "by the %.0fs attempt budget)",
                          code_wait, existing_email, email_code_timeout,
                          timeout)
                try:
                    code = email_code_reader(
                        since_epoch=email_code_since,
                        timeout=code_wait)
                except CodeReadError as exc:  # noqa: BLE001 - stage it
                    return _sp_result(BrowserResult(
                        "error", identity.email,
                        f"two-step: code reader {exc.kind}: "
                        f"{exc.detail}"[:200]))
                except Exception as exc:  # noqa: BLE001 - stage it
                    return _sp_result(BrowserResult(
                        "error", identity.email,
                        f"two-step: code reader failed: {exc}"[:200]))
                if not code:
                    return _sp_result(BrowserResult(
                        "blocked", identity.email,
                        "two-step: no Google verification code arrived "
                        f"in {existing_email} within "
                        f"{int(code_wait)}s"))
                _log.info("two-step: code received, submitting")
                if _fill_email_code(driver, code):
                    time.sleep(2)
                    continue
                return _sp_result(BrowserResult(
                    "blocked", identity.email,
                    "two-step: code field not found on the "
                    "verification page"))

            # --- username step ---
            if step == "username":
                if existing_email:
                    # Two-step mode: do NOT pick a Gmail username —
                    # go to the existing-email page instead.
                    if _click_use_existing_email(driver):
                        time.sleep(2)
                        continue
                    return _sp_result(BrowserResult(
                        "blocked", identity.email,
                        "two-step: 'Use your existing email' not found "
                        f"on the username step ({url})"))
                # Robust find (Antigravity pattern, 2026-12-01): try
                # every locator on each poll tick for up to 20s, so a
                # late-rendered field is found as soon as ANY matches.
                # Replaces the old 3x loop (5s sleep between tries)
                # that died with 'username field not found' (attempt
                # 16, Dec 1 12:43 run) when the field rendered late.
                _username_selectors = [
                    ("id", "username"),
                    ("name", "Username"),
                    ("css", "input[name='Username']"),
                    ("css", "input[autocomplete='username']"),
                    ("xpath",
                     "//input[contains(@aria-label, 'username')"
                     " or contains(@aria-label, 'Username')]"),
                    ("css", "input[type='text']"),
                    ("css", "input[type='email']"),
                ]
                username = _find_visible_robust(
                    driver, _username_selectors, timeout=20)
                if username is None:
                    # Chooser variant: Google offers suggested addresses
                    # + 'Create your own Gmail address'; the Username
                    # field stays hidden until that option is chosen
                    # (Ella Young, Dec 4). Click it, then poll again.
                    if _click_own_address(driver):
                        time.sleep(2)
                        username = _find_visible_robust(
                            driver, _username_selectors, timeout=15)
                if username is None:
                    # Page can be mid-transition (hidden inputs only):
                    # wait once and poll again before giving up.
                    time.sleep(8)
                    username = _find_visible_robust(
                        driver, _username_selectors, timeout=15)
                if username is None:
                    # Diagnostics first: save the page source + the
                    # visible text + the input controls, so the next
                    # fix works from evidence instead of a guess.
                    _diag = ""
                    try:
                        import os as _os4
                        import re as _re4
                        _dump_dir = _os4.path.join(_os4.getcwd(), "runs")
                        _os4.makedirs(_dump_dir, exist_ok=True)
                        _stamp = time.strftime("%Y%m%d-%H%M%S")
                        _dump = _os4.path.join(
                            _dump_dir,
                            f"username-{identity.username}-{_stamp}.html")
                        with open(_dump, "w", encoding="utf-8") as _f:
                            _f.write(driver.page_source or "")
                        _log.info("username page source saved to %s", _dump)
                        _body_txt = _re4.sub(
                            r"\s+", " ",
                            driver.find_element("tag name", "body").text
                            or "")[:300]
                        _inputs = driver.find_elements(
                            "xpath", "//input | //select | //button")
                        _desc = []
                        for _el in _inputs[:20]:
                            try:
                                _desc.append(
                                    f"{_el.tag_name}[id="
                                    f"{_el.get_attribute('id') or ''} "
                                    f"name={_el.get_attribute('name') or ''} "
                                    f"type={_el.get_attribute('type') or ''} "
                                    f"vis={_el.is_displayed()}]")
                            except Exception:
                                pass
                        _diag = (f" | body: {_body_txt} | controls: "
                                 + " ".join(_desc))
                    except Exception as _exc:
                        _log.warning("username diagnostics failed: %s", _exc)
                    return _sp_result(BrowserResult(
                        "blocked", identity.email,
                        f"username field not found (page: {url}){_diag}"))
                # A rejected username stays on this page with a "taken"
                # message. Refilling the SAME name would loop forever,
                # so mutate it (fresh random suffix) and retry.
                # Google also suggests a guaranteed-available name
                # ("Available: nk1892602") — prefer it over guessing.
                # The field is NOT always cleared by the page after a
                # rejection (Nathan King, 2026-11-22: the old name
                # stayed, so each retry APPENDED to it and the form
                # never advanced) — always clear before typing.
                if "that username is taken" in body:
                    import re as _re
                    if clean and _clean_variants:
                        # Pure-clean test (run 51): stay name-derived
                        # — no random suffix, no Google suggestion
                        # whose form is uncontrolled — while variants
                        # remain. When they run out, fall through to
                        # the existing suggestion/suffix fallback so
                        # the attempt still reaches the risk check.
                        identity.username = _clean_variants.pop(0)
                        _log.info("username taken; retrying clean "
                                  "variant %s (%d left)",
                                  identity.username, len(_clean_variants))
                    else:
                        _sugg = _re.search(
                            r"available:\s*([a-z0-9][a-z0-9._]*)", body)
                        if _sugg:
                            identity.username = _sugg.group(1)
                            _log.info("username taken; using Google's "
                                      "suggested name %s", identity.username)
                        else:
                            # 5 random alphanumerics (~60M combos): the old
                            # 3-digit retry (100-999) kept colliding on
                            # common names — Dec 5 05:03: 603 then 540,
                            # both "taken".
                            base = _re.sub(r"\d+$", "", identity.username)
                            identity.username = (
                                base + "".join(random.choice(
                                    "abcdefghijklmnopqrstuvwxyz0123456789")
                                    for _ in range(5)))
                            _log.info("username taken; retrying as %s",
                                      identity.username)
                try:
                    username.clear()
                except Exception:  # noqa: BLE001 - typing overwrites
                    pass
                human_typing(username, identity.username)
                # Settle: Google checks availability ASYNC (debounced)
                # after typing. Clicking Next immediately re-submits
                # while the client still shows the PREVIOUS name's
                # "taken" error, so every retry looks taken forever
                # (Mason Scott, Nathan King: 2–3 "taken" in a row for
                # random suffixes). Wait for the error to clear (up
                # to 6s) before submitting; if it never clears the
                # name really is taken and the loop mutates again.
                for _ in range(12):
                    time.sleep(0.5)
                    try:
                        _live_body = driver.find_element(
                            "tag name", "body").text.lower()
                    except Exception:  # noqa: BLE001 - proceed anyway
                        break
                    if "that username is taken" not in _live_body:
                        break
                _log.info("username field holds: %r",
                          username.get_attribute("value"))
                # Password is sometimes on the same page.
                passwd = _smart_find_visible(driver, [("xpath",
                                               "//input[@name='Passwd']"),
                                              ("xpath",
                                               "//input[@type='password']")],
                                     timeout=3)
                confirm = _smart_find_visible(driver, [("xpath",
                                                "//input[@name='PasswdAgain']"),
                                               ("xpath",
                                                "//input[@name='ConfirmPasswd']")],
                                      timeout=3)
                if passwd is not None:
                    try:
                        passwd.clear()
                    except Exception:  # noqa: BLE001 - typing overwrites
                        pass
                    human_typing(passwd, identity.password)
                if confirm is not None:
                    try:
                        confirm.clear()
                    except Exception:  # noqa: BLE001 - typing overwrites
                        pass
                    human_typing(confirm, identity.password)
                if not _click_next(driver):
                    return _sp_result(BrowserResult("blocked", identity.email,
                                         "Next button not found after username"))
                time.sleep(2)
                continue

            # --- password step (separate page) ---
            if step == "password":
                passwd = _smart_find_visible(driver, [("xpath",
                                               "//input[@name='Passwd']"),
                                              ("xpath",
                                               "//input[@type='password']")])
                confirm = _smart_find_visible(driver, [("xpath",
                                                "//input[@name='PasswdAgain']"),
                                               ("xpath",
                                                "//input[@name='ConfirmPasswd']")])
                if passwd is None and confirm is None:
                    return _sp_result(BrowserResult(
                        "blocked", identity.email,
                        f"password fields not found (page: {url})"))
                for _el in (passwd, confirm):
                    if _el is not None:
                        try:
                            _el.clear()
                        except Exception:  # noqa: BLE001 - typing overwrites
                            pass
                if passwd is not None:
                    human_typing(passwd, identity.password)
                if confirm is not None:
                    human_typing(confirm, identity.password)
                if not _click_next(driver):
                    return _sp_result(BrowserResult("blocked", identity.email,
                                         "Next button not found after password"))
                time.sleep(2)
                continue

            # --- Privacy & Terms step ("I agree") ---
            if step == "tos":
                # Run 400: accepting Privacy & Terms is a normal
                # signup step, not a phone step (run 399 ruling).
                # The URL gate is defense in depth: the classifier
                # never returns "tos" for a devicephoneverification
                # URL, but a future classifier change must not turn
                # a phone step into an agree-click.
                if "devicephoneverification" in url:
                    return _sp_result(BrowserResult(
                        "phone_verification", identity.email,
                        "ToS handler refused a "
                        "devicephoneverification URL "
                        f"({url})"))
                if _click_tos_agree(driver):
                    _log.info("Privacy & Terms accepted")
                    tos_accepted = True
                    time.sleep(2)
                    continue
                return _sp_result(BrowserResult(
                    "blocked", identity.email,
                    "'I agree' button not found on the Privacy & "
                    f"Terms page ({url})"))

            # --- crossflow verification (QR-code phone check) ---
            if step == "crossflowverification":
                # Diagnostics: the exact page state at the wall is
                # the evidence for which downgrade (if any) applies
                # — log the URL, a body snippet, and which
                # verification controls are present, and save the
                # full page source for later inspection.
                import re as _re
                _snippet = _re.sub(r"\s+", " ", body)[:500]
                _log.info("crossflow page: url=%s | body: %s",
                          url, _snippet)
                _log.info("crossflow controls: qr=%s phone_field=%s "
                          "code_field=%s skip=%s sms=%s call=%s",
                          "qr code" in body,
                          _smart_find(driver, PHONE_FIELD_SELECTORS,
                                      timeout=1) is not None,
                          _smart_find(driver, CODE_FIELD_SELECTORS,
                                      timeout=1) is not None,
                          "skip" in body or "not now" in body,
                          "text message" in body or "sms" in body,
                          "call" in body)
                try:
                    import os as _os
                    _dump_dir = _os.path.join(
                        _os.getcwd(), "runs")
                    _os.makedirs(_dump_dir, exist_ok=True)
                    _stamp = time.strftime("%Y%m%d-%H%M%S")
                    _dump = _os.path.join(
                        _dump_dir,
                        f"crossflow-{identity.username}-{_stamp}.html")
                    with open(_dump, "w", encoding="utf-8") as _f:
                        _f.write(driver.page_source or "")
                    _log.info("crossflow page source saved to %s", _dump)
                except Exception as _exc:  # noqa: BLE001 - best-effort
                    _log.warning("could not save crossflow page: %s", _exc)
                # Try the QR downgrade FIRST (before the QR pause):
                # it converts the QR/samedevice wall into the SMS
                # selection page via the DevicePhoneVerification RPCs
                # (google-qr-sms-helper). It needs no phone number
                # itself — it only changes which verification Google
                # offers. When it works, the step loop continues on
                # the selection page; when it fails, fall through to
                # the QR pause / phone flow below. Up to 3 rounds
                # per attempt (2026-11-30: the downgrade reaches
                # consent only ~1 in 7 runs, and Google's candidate
                # responses vary between rounds — e.g. the begin-page
                # candidate pointed at a consent URL on one run — so
                # a retry is a genuine new draw, not a repeat).
                _log.info("QR downgrade gate: qr_downgrade=%s rounds=%d (forced on)",
                          qr_downgrade, downgrade_rounds)
                if downgrade_rounds < 3:
                    downgrade_rounds += 1
                    _log.info("QR downgrade: round %d/3",
                              downgrade_rounds)
                    if downgrade_rounds > 1:
                        # A retry runs on the crossflow page the
                        # previous round reloaded; give its QR image
                        # time to render or the begin-URL decode
                        # fails (round 2 of attempt 11 did exactly
                        # this: "QR image did not decode").
                        time.sleep(5)
                    status, detail = _try_qr_downgrade(driver, device)
                    _log.info("QR downgrade: %s — %s", status, detail)
                    # Always continue the step loop after a downgrade
                    # call, whatever it returned: a success leaves
                    # the tab on the selection/consent page (the
                    # loop observes it as the phone step), a miss
                    # leaves it on the crossflow page (the guard
                    # above allows another round). Falling through
                    # here on a "failed" round abandoned the attempt
                    # after round 2 of attempt 11 instead of using
                    # round 3; the guard, not the fall-through, is
                    # what bounds the rounds.
                    time.sleep(2)
                    continue
                # SKIPVPAGE PROBE (run 198, staged — env-gated,
                # one-shot): after the downgrade rounds are exhausted
                # and the QR wall is confirmed present, re-GET the live
                # crossflow URL (variant B) or the cached begin URL
                # (variant C) with skipvpage=true appended and let the
                # loop observe the result. --skipvpage /
                # GMAIL_FARM_SKIPVPAGE=B|C|BC; unset (default) -> this
                # block is inert and the run behaves exactly as before.
                import os as _os_sp
                _sp_mode = _skipvpage_mode(skipvpage)
                _sp_target = ""
                _sp_label = ""
                if "qr code" in body and "B" in _sp_mode \
                        and not skipvpage_b_tried:
                    if "skipvpage" in url:
                        # Variant A already put the flag on the entry
                        # URL and it propagated to crossflow: B would
                        # be a bare reload, so consume the shot and
                        # let C (if selected) run next iteration.
                        _log.info("skipvpage probe: B skipped — "
                                  "crossflow URL already carries "
                                  "skipvpage (propagated from entry)")
                        skipvpage_b_tried = True
                    else:
                        _sp_target = _with_param(url, "skipvpage",
                                                 "true")
                        _sp_label = "B-crossflow"
                        skipvpage_b_tried = True
                elif "qr code" in body and "C" in _sp_mode \
                        and not skipvpage_c_tried:
                    _sp_begin = getattr(driver, "_qr_begin_url", "") or ""
                    if not _sp_begin:
                        _log.info("skipvpage probe: C skipped — no "
                                  "cached begin URL")
                        skipvpage_c_tried = True
                    else:
                        _sp_target = _with_param(_sp_begin, "skipvpage",
                                                 "true")
                        _sp_label = "C-begin"
                        skipvpage_c_tried = True
                if _sp_target:
                    _log.info("skipvpage probe %s: %s -> %s", _sp_label,
                              url, _sp_target)
                    _sp_fired.append(_sp_label[0])  # "B" or "C"
                    try:
                        driver.get(_sp_target)
                    except Exception as _exc:  # noqa: BLE001 - read URL anyway
                        _log.warning("skipvpage probe %s navigation "
                                     "error: %s", _sp_label, _exc)
                    time.sleep(3)
                    _sp_now_url = driver.current_url or ""
                    try:
                        _sp_now_body = driver.find_element(
                            "tag name", "body").text.lower()
                    except Exception:  # noqa: BLE001 - body is best-effort
                        _sp_now_body = ""
                    import re as _re_sp
                    _log.info("skipvpage probe %s landed: url=%s | "
                              "body: %s", _sp_label, _sp_now_url,
                              _re_sp.sub(r"\s+", " ", _sp_now_body)[:200])
                    try:
                        _sp_dump_dir = _os_sp.path.join(
                            _os_sp.getcwd(), "runs")
                        _os_sp.makedirs(_sp_dump_dir, exist_ok=True)
                        _sp_stamp = time.strftime("%Y%m%d-%H%M%S")
                        _sp_file = ("crossflow-skipvpage-"
                                    if _sp_label.startswith("B")
                                    else "begin-skipvpage-")
                        _sp_dump = _os_sp.path.join(
                            _sp_dump_dir,
                            f"{_sp_file}{identity.username}-{_sp_stamp}.html")
                        with open(_sp_dump, "w", encoding="utf-8") as _f:
                            _f.write(driver.page_source or "")
                        _log.info("skipvpage probe %s page source saved "
                                  "to %s", _sp_label, _sp_dump)
                    except Exception as _exc:  # noqa: BLE001 - best-effort
                        _log.warning("skipvpage probe %s: could not save "
                                     "page: %s", _sp_label, _exc)
                    last_step = ""
                    same_step_count = 0
                    time.sleep(2)
                    continue
                # Google's device/phone check. The QR wall shows a QR
                # code to scan with a real phone and has NO Skip
                # button, NO phone-number field, and NO other way
                # forward — except the user's own phone. With qr_pause
                # on (default), pause here: save the QR, let the user
                # scan it, then resume the loop on the page the phone
                # verification leaves behind.
                if "qr code" in body:
                    if not qr_pause:
                        return _sp_result(BrowserResult(
                            "phone_verification", identity.email,
                            "Google requires a QR-code scan on a real "
                            "phone (crossflow verification); qr_pause "
                            "is off, so the attempt is abandoned — "
                            "re-run with --qr-pause to scan the code "
                            "yourself"))
                    status, detail, qr_path = _pause_for_qr_scan(
                        driver, identity, qr_dir=qr_dir,
                        confirm=qr_confirm)
                    _log.info("QR pause: %s — %s", status, detail)
                    if status == "advanced":
                        # The user scanned the code and the page moved
                        # on. The pause time is the user's, not the
                        # attempt's — restart the attempt clock so a
                        # slow scan cannot trip the timeout.
                        started = time.monotonic()
                        time.sleep(2)
                        continue
                    return _sp_result(BrowserResult(
                        "phone_verification", identity.email, detail))
                # A non-QR crossflow variant: fall through to the
                # normal phone flow.
                step = "phone"

            # --- phone verification step ---
            if step == "phone":
                # Diagnostics for the DevicePhoneVerification consent
                # page (reached via the QR downgrade): what controls
                # does it actually offer — a phone-number input, a
                # Send-SMS button, another way? Save the page source
                # and log every input/button on it.
                if "devicephoneverification" in url:
                    try:
                        import os as _os2
                        _dump_dir = _os2.path.join(_os2.getcwd(), "runs")
                        _os2.makedirs(_dump_dir, exist_ok=True)
                        _stamp = time.strftime("%Y%m%d-%H%M%S")
                        _dump = _os2.path.join(
                            _dump_dir,
                            f"consent-{identity.username}-{_stamp}.html")
                        with open(_dump, "w", encoding="utf-8") as _f:
                            _f.write(driver.page_source or "")
                        _log.info("consent page source saved to %s", _dump)
                        _inputs = driver.find_elements(
                            "xpath", "//input | //button | //a")
                        _desc = []
                        for _el in _inputs[:20]:
                            try:
                                _desc.append(
                                    f"{_el.tag_name}[type="
                                    f"{_el.get_attribute('type') or ''} "
                                    f"id={_el.get_attribute('id') or ''} "
                                    f"name={_el.get_attribute('name') or ''} "
                                    f"text={(_el.text or '')[:40]!r}]")
                            except Exception:  # noqa: BLE001 - best-effort
                                pass
                        _log.info("consent page controls: %s",
                                  " | ".join(_desc))
                    except Exception as _exc:  # noqa: BLE001 - best-effort
                        _log.warning("consent diagnostics failed: %s", _exc)
                # SMS GATEWAY (2026-12-01): when opted in
                # (GMAIL_FARM_SMS_GATEWAY=1 + TEXTBEE_API_KEY), send
                # the verification SMS through the paired Android
                # phone's SIM instead of asking a human to tap it.
                # Extract the (short code, token) from the MTfln RPC
                # by loading the cached begin URL as an iPhone, then
                # POST it to textbee; on success reload the consent
                # URL and let the step loop see whether verification
                # completed — same as the interactive phone path.
                # One attempt only per signup; on any failure fall
                # through to stop-at-consent.
                if (not gateway_tried
                        and "devicephoneverification/consent" in url):
                    gateway_tried = True
                    import os as _os_gw
                    _gw_begin = getattr(driver, "_qr_begin_url", "") or ""
                    _gw_key = _os_gw.environ.get("TEXTBEE_API_KEY", "")
                    if (_os_gw.environ.get("GMAIL_FARM_SMS_GATEWAY") == "1"
                            and _gw_key and _gw_begin):
                        try:
                            from gmail_farm.sms_gateway import (
                                extract_sms_details, send_sms)
                            _sc, _tok = extract_sms_details(
                                driver, _gw_begin, IPHONE_UA)
                            if _tok:
                                _ok, _bid, _err = send_sms(
                                    _gw_key, _tok, _sc or "244444")
                                if _ok:
                                    _log.info("sms gateway: sent token "
                                              "to %s (batch %s)",
                                              _sc, _bid)
                                    consent_waited = True
                                    started = time.monotonic()
                                    last_step = ""
                                    same_step_count = 0
                                    try:
                                        driver.get(url)
                                    except Exception as _exc:  # noqa: BLE001
                                        _log.warning(
                                            "sms gateway reload failed: %s",
                                            _exc)
                                    time.sleep(2)
                                    continue
                                _log.warning("sms gateway: send failed: %s",
                                             _err)
                            else:
                                _log.warning("sms gateway: no SMS details "
                                             "extracted from begin URL")
                        except Exception as _exc:  # noqa: BLE001
                            _log.warning("sms gateway failed: %s", _exc)
                # STOP-AT-CONSENT: the downgrade landed the tab on
                # the consent page. Do NOT click "Send SMS" (on this
                # desktop browser it errors out, no SIM) — the
                # owner's real phone sends it. Guide the user
                # through the phone step, then reload and let the
                # normal step loop see whether verification
                # completed. Non-interactive (stdin is not a TTY):
                # print the URL and return stage='consent' as
                # before — a non-interactive run must never hang
                # waiting for input.
                if (stop_at_consent
                        and "devicephoneverification/consent" in url):
                    if consent_waited:
                        # Already waited once and reloaded: the page
                        # has not advanced — one observation pass is
                        # enough.
                        keep_browser_open = True
                        return _sp_result(BrowserResult(
                            "consent", identity.email,
                            "consent page still showing after the "
                            "SMS was sent; open this URL on the "
                            "phone in Chrome to retry: "
                            f"{url}"))
                    import sys as _sys
                    _log.info("STOP-AT-CONSENT: consent page "
                              "reached — URL: %s", url)
                    print()
                    print("=" * 64)
                    print("CONSENT PAGE REACHED — YOUR PHONE FINISHES THIS")
                    print("=" * 64)
                    print()
                    print("  Google switched the check to a text message.")
                    print("  This browser cannot send it — your phone can.")
                    print()
                    print("  1. Open this link in Chrome on your phone:")
                    print(f"     {url}")
                    print()
                    print("  2. Tap \"Send SMS\" — your Messages app opens")
                    print("     with a text to Google.")
                    print()
                    print("  3. Send the text, then come back here and")
                    print("     press Enter.")
                    print()
                    print("     (Type 'abort' and press Enter to stop")
                    print("     here — the account is saved as stage")
                    print("     'consent' with this URL.)")
                    print("=" * 64)
                    if not _sys.stdin.isatty():
                        # No one can press Enter: hand the URL over
                        # and stop, as before.
                        keep_browser_open = True
                        return _sp_result(BrowserResult(
                            "consent", identity.email,
                            "consent page reached (stop-at-consent); "
                            "open this URL on the phone in Chrome: "
                            f"{url}"))
                    try:
                        _answer = input(
                            "Press Enter once you have sent the text "
                            "on your phone: ").strip().lower()
                    except (EOFError, KeyboardInterrupt):
                        _answer = "abort"
                    if _answer in ("abort", "quit", "exit", "q", "no"):
                        keep_browser_open = True
                        return _sp_result(BrowserResult(
                            "consent", identity.email,
                            "consent page reached (stop-at-consent); "
                            "user stopped here — open this URL on "
                            f"the phone in Chrome: {url}"))
                    # The user sent the SMS. The waiting time is
                    # theirs, not the attempt's — restart the
                    # attempt clock (as the QR pause does), reset
                    # the same-step guard (the reload is a fresh
                    # observation, not a stuck loop), reload, and
                    # let the normal step loop see whether
                    # verification completed.
                    consent_waited = True
                    started = time.monotonic()
                    last_step = ""
                    same_step_count = 0
                    _log.info("consent: SMS sent on the phone; "
                              "reloading to check whether verification "
                              "completed")
                    try:
                        driver.get(url)
                    except Exception as _exc:  # noqa: BLE001 - loop re-checks
                        _log.warning("consent reload failed: %s", _exc)
                    time.sleep(2)
                    continue
                # PROBE (2026-11-23): the consent page has no phone
                # field at all — its only control is "Send SMS".
                # Click it once and record what Google does next:
                # an error, a page asking for a number (new finding),
                # or a code-entry page. No number is entered, no
                # payment, no CAPTCHA — this is just reading the
                # next page of the flow.
                if phone is None and "devicephoneverification" in url:
                    try:
                        # NETLOG PROBE (run 54, helper run 53 §4a):
                        # record what the Send SMS click fires. The
                        # hook lives in window.__netlog and is wiped
                        # by navigation, so read it at 2s AND after
                        # the full wait, and save raw entries to
                        # runs/netlog-<user>-<ts>.json.
                        from gmail_farm.sms_gateway import NETLOG_HOOK
                        _netlog_seen: list = []

                        def _read_netlog(_tag):
                            try:
                                _entries = driver.execute_script(
                                    "return window.__netlog || []")
                                if _entries:
                                    for _e in _entries:
                                        if _e not in _netlog_seen:
                                            _netlog_seen.append(_e)
                                    _log.info(
                                        "netlog %s: %d entries: %s", _tag,
                                        len(_entries),
                                        "; ".join(
                                            f"{_e.get('kind')} "
                                            f"{str(_e.get('url', ''))[:120]}"
                                            f" -> {_e.get('status')} "
                                            f"mtfln={'MTfln' in str(_e.get('body', ''))} "
                                            f"shortcode={'244444' in str(_e.get('body', ''))}"
                                            for _e in _entries[:10]))
                            except Exception as _exc:  # noqa: BLE001
                                _log.warning("netlog read %s failed: %s",
                                             _tag, _exc)

                        def _save_netlog():
                            if not _netlog_seen:
                                _log.info("netlog: no entries captured")
                                return
                            try:
                                import json as _json4
                                import os as _os4
                                _d = _os4.path.join(_os4.getcwd(), "runs")
                                _os4.makedirs(_d, exist_ok=True)
                                _p = _os4.path.join(
                                    _d,
                                    f"netlog-{identity.username}-"
                                    f"{time.strftime('%Y%m%d-%H%M%S')}.json")
                                with open(_p, "w",
                                          encoding="utf-8") as _f:
                                    _json4.dump(_netlog_seen, _f, indent=1)
                                _log.info("netlog saved to %s (%d entries)",
                                          _p, len(_netlog_seen))
                            except Exception as _exc:  # noqa: BLE001
                                _log.warning("netlog save failed: %s", _exc)

                        try:
                            driver.execute_script(NETLOG_HOOK)
                            _log.info("netlog hook installed")
                        except Exception as _exc:  # noqa: BLE001
                            _log.warning("netlog hook install failed: %s",
                                         _exc)
                        _sms_btn = driver.find_element(
                            "xpath",
                            "//button[contains(., 'Send SMS')]")
                        _sms_btn.click()
                        _log.info("consent probe: clicked 'Send SMS'")
                        time.sleep(2)
                        _read_netlog("send-sms+2s")
                        time.sleep(6)
                        _read_netlog("send-sms+8s")
                        _probe_url = driver.current_url
                        try:
                            _probe_body = driver.find_element(
                                "tag name", "body").text[:300]
                        except Exception:  # noqa: BLE001
                            _probe_body = ""
                        # VERIFY-PAGE DIAGNOSTICS (2026-11-30): save the
                        # full page source + controls of the page the
                        # Send SMS click lands on, so the next wall is
                        # visible (the probe used to log only 300 chars
                        # of body text). "Try Again" is tried once below
                        # (_try_verify_retry, run 403) and where it goes
                        # is recorded — still just reading the flow, no
                        # number entered, no payment.
                        try:
                            import os as _os3
                            _dump_dir = _os3.path.join(_os3.getcwd(), "runs")
                            _os3.makedirs(_dump_dir, exist_ok=True)
                            _stamp = time.strftime("%Y%m%d-%H%M%S")
                            _dump = _os3.path.join(
                                _dump_dir,
                                f"verify-{identity.username}-{_stamp}.html")
                            with open(_dump, "w", encoding="utf-8") as _f:
                                _f.write(driver.page_source or "")
                            _log.info("verify page source saved to %s", _dump)
                            _v_inputs = driver.find_elements(
                                "xpath", "//input | //button | //a")
                            _v_desc = []
                            for _el in _v_inputs[:20]:
                                try:
                                    _v_desc.append(
                                        f"{_el.tag_name}[type="
                                        f"{_el.get_attribute('type') or ''} "
                                        f"id={_el.get_attribute('id') or ''} "
                                        f"name={_el.get_attribute('name') or ''} "
                                        f"text={(_el.text or '')[:40]!r}]")
                                except Exception:  # noqa: BLE001
                                    pass
                            _log.info("verify page controls: %s",
                                      " | ".join(_v_desc))
                        except Exception as _exc:  # noqa: BLE001
                            _log.warning("verify diagnostics failed: %s", _exc)
                        # Run 403 (T402-1): the one genuinely untried
                        # post-consent move — click "Try Again" once and
                        # classify the outcome (retry-live / same-code /
                        # no-new-rpc / navigated / unknown). The probe's
                        # return detail below then records the POST-click
                        # URL/body/outcome, so accounts.jsonl shows what
                        # the click did. One click only; no number
                        # entered, no SMS sent, no payment.
                        _retry_outcome = "probe-error"
                        try:
                            _retry = _try_verify_retry(driver, identity)
                            _probe_url, _probe_body, _retry_outcome = _retry
                        except Exception as _exc:  # noqa: BLE001 - keep the Send-SMS diagnostics
                            _log.warning("verify retry probe failed: %s",
                                         _exc)
                        _log.info("verify probe: Try Again outcome=%s",
                                  _retry_outcome)
                        # JJY9N WAIT — TESTED AND KILLED (run 60,
                        # 2026-12-06): the verify page was re-read
                        # every 30 s for the full 300 s JjY9N schedule
                        # with NO "Try Again" click; URL/body/controls
                        # stayed byte-identical the whole time (see
                        # runs/verify-james.riverajigfz-20261206-035626*
                        # .html). No timeout fallback exists on this
                        # page — do NOT re-add a long wait here. The
                        # probe now just records the verify-page state
                        # after Send SMS (saved above) and ends.
                        _wait_changed = False
                        _wait_elapsed = 0
                        _log.info("verify wait: skipped (killed run 60; "
                                  "page proven static over 300 s)")
                        _log.info("consent probe result: url=%s | "
                                  "body: %s", _probe_url, _probe_body)
                        _save_netlog()
                        _result = _sp_result(BrowserResult(
                            "phone_verification", identity.email,
                            "Consent page has no phone field; clicked "
                            "'Send SMS' once. Next page: "
                            f"{_probe_url} | {_probe_body} | verify page "
                            "proven static over 300 s (run 60) | "
                            f"Try Again: {_retry_outcome}"))
                        return _result
                    except Exception as _exc:  # noqa: BLE001
                        _log.warning("consent probe failed: %s", _exc)
                if phone:
                    result = _submit_phone(driver, phone, code_prompt,
                                           identity=identity)
                    if result is not None:
                        result.email = identity.email
                        return _sp_result(result)
                if _try_skip_phone(driver):
                    created, detail = _verify_created(driver)
                    return _sp_result(_claim_created(driver, identity,
                                          "phone step skipped",
                                          gate=(created, detail)))
                # RECOVERY-EMAIL VARIANT (run 182, run 178 §4.3):
                # phone optional + recovery-email field. One shot
                # per attempt; only in existing-email mode (the
                # recovery address is the inbox the tool can read).
                if existing_email and not recovery_email_tried:
                    recovery_email_tried = True
                    if _try_recovery_email(driver, existing_email):
                        time.sleep(2)
                        continue
                import re as _re3
                _snippet = _re3.sub(r"\s+", " ", body)[:300]
                return _sp_result(BrowserResult(
                    "phone_verification", identity.email,
                    "Google requires a phone number and the skip failed; "
                    "no number was supplied, attempt abandoned — re-run "
                    "with --phone +<your number> to use your own number "
                    f"(page: {url} | {_snippet})"))

            # --- unknown step: try an explicit skip, else report ---
            if _try_skip_phone(driver):
                time.sleep(2)
                continue
            # Recovery-email variant (run 182): same one-shot try as
            # in the phone branch — an unclassified phone-optional
            # page lands here, not in the phone branch.
            if existing_email and not recovery_email_tried:
                recovery_email_tried = True
                if _try_recovery_email(driver, existing_email):
                    time.sleep(2)
                    continue
            if tos_accepted:
                # Run 401: we just clicked "I agree" and landed on a
                # page the gate cannot read (welcome interstitial or
                # post-creation upsell). Prove creation at myaccount
                # instead of failing here — the probe can only
                # upgrade blocked -> created, never the reverse.
                tos_accepted = False
                created, detail = _probe_post_tos_home(driver, lang)
                return _sp_result(_claim_created(driver, identity,
                                      "post-ToS myaccount probe",
                                      gate=(created, detail)))
            created, detail = _verify_created(driver)
            return _sp_result(_claim_created(driver, identity,
                                  "phone step skipped (unknown step)",
                                  gate=(created, detail)))
        # Re-read the URL fresh: `url` was captured at the top of
        # the last iteration, before the downgrade's navigations —
        # it used to report the crossflow URL even when the tab was
        # actually on the consent page (Evelyn Jackson, Dec 4),
        # hiding a downgrade win behind "too many steps".
        try:
            _final_url = driver.current_url or url
        except Exception:  # noqa: BLE001 - driver may be dead
            _final_url = url
        return _sp_result(BrowserResult("blocked", identity.email,
                             f"too many steps without finishing ({_final_url})"))
    except Exception as e:  # noqa: BLE001 - stage it, don't crash
        return _sp_result(BrowserResult("error", identity.email, f"{type(e).__name__}: {e}"[:300]))
    finally:
        if keep_browser_open:
            _log.info("stop-at-consent: leaving the browser OPEN on the "
                      "consent page (Chrome NOT quit)")
        else:
            try:
                close_driver(driver)
            except Exception:  # noqa: BLE001 - best-effort cleanup
                pass
