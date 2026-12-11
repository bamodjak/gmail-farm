"""Configuration: CLI arguments + environment variables + validation.

No personal details are hardcoded anywhere. Every setting has a sane
default and can be overridden with a flag or an env var.
"""

from __future__ import annotations

import argparse
import os
import re
from dataclasses import dataclass, field


def _env_int(name: str, default: int) -> int:
    try:
        return int(os.environ.get(name, default))
    except ValueError:
        return default


def _env_float(name: str, default: float) -> float:
    try:
        return float(os.environ.get(name, default))
    except ValueError:
        return default


@dataclass
class Config:
    """All runtime settings for a gmail-farm run."""

    # How many accounts to attempt in this run (0 = unlimited loop).
    count: int = 5
    # Seconds to wait between attempts (pacing; Google rate-limits signups).
    delay_seconds: float = 60.0
    # Max retries per HTTP request (with exponential backoff).
    max_retries: int = 3
    # Base backoff in seconds (doubled on each retry).
    backoff_base: float = 2.0
    # Where created/attempted accounts are recorded (JSONL, append-only).
    out_file: str = "accounts.jsonl"
    # Where logs go (in addition to the console).
    log_file: str = "gmail-farm.log"
    # Optional HTTP(S) proxy URL, e.g. http://127.0.0.1:8080 (empty = direct).
    proxy: str = ""
    # Browser TLS fingerprint to impersonate (curl_cffi impersonation name).
    impersonate: str = "chrome131_android"
    # Password length for generated accounts (Google requires >= 8).
    password_length: int = 14
    # Earliest / latest birth year for generated adult identities.
    birth_year_min: int = 1985
    birth_year_max: int = 2005
    # Request timeout in seconds.
    timeout: float = 30.0
    # Stop the whole run after this many consecutive failures (0 = never).
    max_consecutive_failures: int = 5
    # Dry run: generate identities and do the session bootstrap only,
    # never submit a signup step.
    dry_run: bool = False
    # Verbose logging.
    verbose: bool = False
    # Browser route: use a real Chrome browser (Selenium) instead of
    # plain HTTP. Needed because Google's signup now requires a
    # BotGuard attestation that only a real browser can produce.
    browser: bool = False
    # Browser engine for --browser (run 79, EXPERIMENTAL Dec 6 2026):
    # 'chrome' (default) or 'firefox'. Firefox is the only engine
    # that survives the Cameroon mobile proxy (Chrome gets
    # ERR_CONNECTION_RESET through it — runs 42/72/77; Firefox
    # loads accounts.google.com fine — run 78 transport probe).
    # Firefox has no CDP, so device spoofs / timezone override do
    # not apply to it; a Firefox profile must be warmed separately
    # (Chrome's profiles/vm-warm1 is unusable by Firefox).
    browser_engine: str = "chrome"
    # Proxy mode for --browser (run 80, EXPERIMENTAL Dec 6 2026):
    # 'direct' (default) or 'mitm'. 'mitm' routes Chrome through a
    # local MITM forwarder (gmail_farm.mitm_proxy) that re-originates
    # the upstream TLS with a small classical ClientHello — the only
    # way Chrome survives the Cameroon mobile proxy (run 79 probe).
    # Chrome-only; Firefox reaches the proxy directly.
    proxy_mode: str = "direct"
    # The user's OWN phone number (E.164, e.g. +15551234567), used
    # only with --browser when Google asks for phone verification.
    # The tool never pays for a number: the SMS goes to the user's
    # own phone and the user types the code at the console prompt.
    # Empty = try to skip the phone step; if the skip fails the
    # attempt is abandoned as stage=phone_verification.
    phone: str = ""
    # Headed browser (show the Chrome window). Default is headless:
    # a farm runs on servers with no display. Needs a display.
    headed: bool = False
    # QR pause (browser route only): when Google shows the QR-code
    # verification wall, pause the attempt, save the QR code to a
    # file, and wait for the user to scan it with their own phone
    # and press Enter. Default on: without it the QR wall abandons
    # the attempt. Off = abandon immediately as stage
    # phone_verification (for non-interactive runs).
    qr_pause: bool = True
    # True when the user set --qr-pause / --no-qr-pause explicitly
    # (used only for validation; the value itself lives in qr_pause).
    _qr_pause_set: bool = False
    # QR downgrade (browser route only): at Google's QR / samedevice
    # verification wall, first try the google-qr-sms-helper downgrade
    # (DevicePhoneVerification MypxBd/YDtwf RPCs -> [3,null,4]
    # fallback -> SMS/voice selection page) before pausing for a QR
    # scan. It enters no phone number and pays nothing — it only
    # changes which verification Google offers. Default on.
    qr_downgrade: bool = True
    # True when the user set --qr-downgrade / --no-qr-downgrade
    # explicitly (used only for validation).
    _qr_downgrade_set: bool = False
    # Stop at the DevicePhoneVerification consent page (browser
    # route only): when the QR fallback trick reaches the consent
    # page, stop there and guide the user to open its URL on their
    # real phone and tap "Send SMS" there, instead of tapping
    # "Send SMS" on this desktop browser (where it errors out, no
    # SIM). Same as the GMAIL_FARM_STOP_AT_CONSENT env var.
    # Default off.
    stop_at_consent: bool = False
    # True when the user set --stop-at-consent / --no-stop-at-consent
    # explicitly (used only for validation).
    _stop_at_consent_set: bool = False
    # Run 146: after a created=true result, re-sign in as the new
    # Gmail from a fresh driver and require the myaccount probe to
    # pass before trusting the claim (run-135 §8). Default on —
    # the cost lands only on created rows. --no-verify-created is
    # the escape hatch; the row then carries verified=null,
    # verify_verdict="skipped".
    verify_created: bool = True
    # Setup check: --check verifies the setup (Python version,
    # required packages, Google Chrome, ChromeDriver) and exits
    # without attempting any signup.
    check: bool = False
    # List accounts: --list prints every account in accounts.jsonl
    # (email, password, stage, date, consent link) and exits
    # without attempting any signup. Read-only.
    list_accounts: bool = False
    # Stage filter for --list: only show accounts at this stage
    # (e.g. created, consent, phone_verification). Empty = all.
    stage_filter: str = ""
    # Export accounts: --export [FILE] writes accounts.jsonl to a
    # CSV (email, password, stage, created_at, consent_url, notes)
    # and exits without attempting any signup. Read-only. Empty =
    # no export; the flag's const (accounts.csv) applies when the
    # flag is given without a file.
    export_file: str = ""
    # Device profile for the browser route: 'desktop' (default, a
    # random desktop Chrome UA) or 'ipad-mini' (the iPad Mini spoof
    # from google-qr-sms-helper: iPad UA, no Sec-CH-UA headers,
    # navigator aligned to iPad, touch viewport) or 'android-phone'
    # (Pixel 8 / Android 14 Chrome UA, Android-consistent Sec-CH-UA
    # metadata, touch viewport). Google may offer SMS/voice
    # verification to a mobile device instead of the QR wall.
    # NOTE (verified live 2026-11-22, after the proxy fix): the
    # iPad Mini spoof does NOT change the signup verification page
    # — Google still shows the QR wall. Android variant untested.
    device: str = "desktop"
    # Bulk path (browser route only): alternative signup entry point
    # ('direct' default, or 'youtube' / 'drive' / 'photos' /
    # 'cloud-console' / 'play' / 'aistudio' / 'chromesync') — start
    # the signup from a Google service instead of the direct URL
    # (ytgm). 'direct' is the plain signup URL. 'chromesync' is
    # chrome://settings/syncSetup -> "Turn on sync" (run 23,
    # drfone single-source claim it omits the phone prompt).
    entry_point: str = "direct"
    # Persistent Chrome profile directory (browser route only):
    # when set, cookies/history survive across attempts so the
    # profile warms up over time (ytgm aging) instead of starting
    # fresh every time. Unset = a fresh temporary profile.
    profile_dir: str = ""
    # Deep warm-up (browser route only): before the signup, run a
    # ytgm-style warm-up pass (Google searches, YouTube, Maps, News)
    # in the persistent profile. Only meaningful with --profile-dir.
    warm: bool = False
    # Two-step existing-email mode (browser route only, EXPERIMENTAL
    # Dec 4 2026): create the Google Account with an existing email
    # address instead of a Gmail address, verify it by the code
    # Google sends to that inbox, then add Gmail at mail.google.com.
    # Value is an address, or "pool" to pop the next unused inbox
    # from ~/workspace/cockli-test/pool.json. Empty = off (normal
    # Gmail signup). See gmail_farm/existing_email.py.
    existing_email: str = ""
    # Seconds to wait for Google's email verification code in the
    # two-step mode. Was 180 until Dec 5 2026: run 29's code mail took
    # ~10 min to become IMAP-visible in cock.li (SMTP-accepted 02:10,
    # IMAP-visible 02:20), so 180s timed out on a mail that HAD been
    # sent. Default 600.
    email_code_timeout: float = 600.0
    # Wall-clock budget for ONE browser attempt in seconds
    # (run 138, Dec 7 2026). The outer deadline in create_account
    # defaults to 600s and is checked only at the step-loop top, so
    # a 600s email-code wait that starts ~80s in can still be
    # running at 680s elapsed — a code arriving late then dies as
    # "attempt timed out after 600s" AFTER verification succeeded.
    # This is a DIFFERENT timeout from --timeout (the 30s HTTP
    # timeout, the naming trap in run 138). The mint passes 1200
    # here so a slow code (~600s, run 29) still leaves room to
    # submit it; the code wait is clamped to the remaining budget
    # minus a 120s reserve (see _clamp_code_wait in browser.py).
    attempt_timeout: float = 600.0
    # Anchor-create mode (browser route only, EXPERIMENTAL Dec 6
    # 2026, run 55): in two-step mode, after step 1 creates the
    # Google Account with the existing email, create a SECOND
    # account from the signed-in session (account switcher ->
    # "Create account") instead of adding Gmail at mail.google.com.
    # The anchor must be a farm-created account (never Bachir's).
    # Requires --existing-email. Empty = off (Gmail-add step).
    anchor_create: bool = False
    # B1 signed-in-session creation (browser route only, run 107):
    # sign in as an EXISTING farm-created Google Account (the
    # anchor), then create a second account from the signed-in
    # session (account switcher -> "Create account") instead of the
    # signed-out signup. Value is the anchor's login email. Implies
    # anchor_create + existing_email. Requires --profile-dir: sign
    # in on a COPY of the warmed profile, never vm-warm1 itself.
    # The anchor password comes from GMAIL_FARM_ANCHOR_PASSWORD
    # (env only, never argv) — the pool file holds IMAP passwords,
    # which are the wrong credential for a Google sign-in.
    sign_in_as: str = ""
    # Signup entry URL override (browser route only, EXPERIMENTAL
    # Dec 6 2026, run 73 / helper run 72): replaces the default
    # webcreateaccount URL as the flow's entry point, e.g. the
    # lifecycle name-step deep link. Must be an
    # accounts.google.com URL. Empty = default.
    signup_url: str = ""
    # skipvpage probe (browser route only, run 198/222, audit gap 2):
    # append skipvpage=true to the signup entry URL (variant A),
    # re-GET the live crossflow URL with it (variant B), and/or
    # re-GET the cached devicephoneverification begin URL with it
    # (variant C) when the QR wall is reached. Value is a
    # combination of A, B, C (e.g. "BC"); empty = probe off. Also
    # settable with GMAIL_FARM_SKIPVPAGE (env only, same letters).
    skipvpage: str = ""
    # True when the user set --skipvpage explicitly (used only for
    # validation; the value itself lives in skipvpage).
    _skipvpage_set: bool = False
    # JS timezone override (browser route only, EXPERIMENTAL Dec 6
    # 2026, run 76, locale/geo alignment): an IANA timezone id that
    # must match the egress IP's country, e.g. "America/New_York"
    # when the exit IP geolocates to the US. Empty = no override.
    timezone: str = ""
    # Browser language (browser route only, EXPERIMENTAL Dec 6
    # 2026, run 83, coherent-locale package): a BCP-47 tag such as
    # "fr-FR". Overrides the --lang=en-US default tied to
    # --timezone and adds hl=<primary> to the signup entry URL.
    # Empty = no override.
    lang: str = ""
    # Identity origin (browser route only, EXPERIMENTAL Dec 6 2026,
    # run 83, coherent-locale package): "fr" draws the identity
    # from the French name pools so the name agrees with a fr-FR
    # browser language and a francophone exit IP. Empty = default
    # mixed pools.
    identity_origin: str = ""

    # Identity replay (H15, run 345): pin one ledger identity by
    # username (--identity-username) instead of drawing a fresh one.
    # Empty = the normal draw path. The loader in gmail_farm.py
    # validates (exactly one matching row, not created, >= 24h
    # cooldown); config does no validation beyond non-empty.
    identity_username: str = ""

    def validate(self) -> None:
        """Raise ValueError on any invalid setting."""
        if self.count < 0:
            raise ValueError("--count must be >= 0")
        if self.delay_seconds < 0:
            raise ValueError("--delay must be >= 0")
        if self.max_retries < 0:
            raise ValueError("--max-retries must be >= 0")
        if self.password_length < 8 or self.password_length > 100:
            raise ValueError("--password-length must be between 8 and 100")
        if not (1900 <= self.birth_year_min <= self.birth_year_max <= 2013):
            raise ValueError("birth years must satisfy 1900 <= min <= max <= 2013")
        if self.timeout <= 0:
            raise ValueError("--timeout must be > 0")
        if self.attempt_timeout <= 0:
            raise ValueError("--attempt-timeout must be > 0")
        if self.email_code_timeout <= 0:
            raise ValueError("--email-code-timeout must be > 0")
        if self.max_consecutive_failures < 0:
            raise ValueError("--max-consecutive-failures must be >= 0")
        if self.proxy and not re.match(r"^https?://", self.proxy):
            raise ValueError("--proxy must be an http(s) URL, e.g. http://127.0.0.1:8080")
        if self.proxy_mode not in ("direct", "mitm"):
            raise ValueError("--proxy-mode must be 'direct' or 'mitm'")
        if self.proxy_mode == "mitm" and self.browser_engine != "chrome":
            raise ValueError("--proxy-mode mitm is Chrome-only; "
                             "Firefox reaches the proxy directly")
        if self.dry_run and self.browser:
            raise ValueError("--dry-run is a no-op with --browser: the "
                             "browser route always performs a real signup "
                             "attempt (create_account has no dry-run path); "
                             "remove --dry-run, or drop --browser to use "
                             "the HTTP dry run")
        if not self.out_file:
            raise ValueError("--out must not be empty")
        if not self.log_file:
            raise ValueError("--log-file must not be empty")
        if self.phone and not re.match(r"^\+\d{7,15}$", self.phone):
            raise ValueError("--phone must be in E.164 format, e.g. +15551234567")
        if self.phone and not self.browser:
            raise ValueError("--phone only applies with --browser")
        if self._qr_pause_set and not self.browser:
            raise ValueError("--qr-pause / --no-qr-pause only applies with --browser")
        if self._qr_downgrade_set and not self.browser:
            raise ValueError("--qr-downgrade / --no-qr-downgrade only applies with --browser")
        if self._stop_at_consent_set and not self.browser:
            raise ValueError("--stop-at-consent / --no-stop-at-consent only applies with --browser")
        if self.device not in ("desktop", "ipad-mini", "android-phone"):
            raise ValueError("--device must be 'desktop', 'ipad-mini' "
                             "or 'android-phone'")
        if self.browser_engine not in ("chrome", "firefox"):
            raise ValueError("--browser-engine must be 'chrome' or "
                             "'firefox'")
        if self.browser_engine != "chrome" and not self.browser:
            raise ValueError("--browser-engine only applies with "
                             "--browser")
        if self.device != "desktop" and not self.browser:
            raise ValueError("--device only applies with --browser")
        if self.entry_point not in ("direct", "youtube", "drive", "photos",
                                   "cloud-console", "play", "aistudio",
                                   "chromesync", "dice"):
            raise ValueError("--entry-point must be direct, youtube, drive, "
                             "photos, cloud-console, play, aistudio, "
                             "chromesync or dice")
        if self.entry_point != "direct" and not self.browser:
            raise ValueError("--entry-point only applies with --browser")
        if self.profile_dir and not self.browser:
            raise ValueError("--profile-dir only applies with --browser")
        if self.warm and not self.browser:
            raise ValueError("--warm only applies with --browser")
        if self.existing_email and not self.browser:
            raise ValueError("--existing-email only applies with --browser")
        if self.anchor_create and not self.browser:
            raise ValueError("--anchor-create only applies with --browser")
        if self.anchor_create and not self.existing_email:
            raise ValueError("--anchor-create only applies with "
                             "--existing-email")
        if self.sign_in_as and not self.browser:
            raise ValueError("--sign-in-as only applies with --browser")
        if self.sign_in_as and not self.profile_dir:
            raise ValueError("--sign-in-as requires --profile-dir "
                             "(sign in on a COPY of the warmed profile, "
                             "never vm-warm1 itself)")
        if self.sign_in_as and "@" not in self.sign_in_as:
            raise ValueError("--sign-in-as must be an email address")
        if self.signup_url and not self.browser:
            raise ValueError("--signup-url only applies with --browser")
        if self.signup_url and not self.signup_url.startswith(
                "https://accounts.google.com/"):
            raise ValueError("--signup-url must be an "
                             "https://accounts.google.com/ URL")
        if self.skipvpage and set(self.skipvpage) - set("ABC"):
            raise ValueError("--skipvpage must be a combination of "
                             "A, B and C, e.g. BC")
        if self._skipvpage_set and not self.browser:
            raise ValueError("--skipvpage only applies with --browser")
        if self.timezone and not self.browser:
            raise ValueError("--timezone only applies with --browser")
        if self.timezone and "/" not in self.timezone \
                and self.timezone != "UTC":
            raise ValueError("--timezone must be an IANA id, e.g. "
                             "America/New_York")
        if self.lang and not self.browser:
            raise ValueError("--lang only applies with --browser")
        if self.lang and not re.match(
                r"^[A-Za-z]{2,3}(-[A-Za-z]{2})?$", self.lang):
            raise ValueError("--lang must be a BCP-47 tag, e.g. fr-FR")
        if self.identity_origin and not self.browser:
            raise ValueError("--identity-origin only applies with --browser")
        if self.identity_origin not in ("", "fr"):
            raise ValueError("--identity-origin must be 'fr' (or empty)")
        if self.existing_email and self.existing_email != "pool" \
                and "@" not in self.existing_email:
            raise ValueError(
                "--existing-email must be an email address or 'pool'")
        if self.stage_filter and not self.list_accounts:
            raise ValueError("--stage only applies with --list")


def build_config(argv: list[str] | None = None) -> Config:
    """Parse CLI args (env vars fill in defaults) and validate."""
    p = argparse.ArgumentParser(
        prog="gmail-farm",
        description=(
            "Create Google (Gmail) accounts in a loop. Plain HTTP is "
            "blocked by Google's BotGuard attestation, so use --browser "
            "for a real Chrome session. Stops cleanly at phone "
            "verification / CAPTCHA / blocks — with --phone it uses YOUR "
            "own number and you type the SMS code at the prompt; it "
            "never pays for a number and never solves a CAPTCHA."
        ),
    )
    p.add_argument("--count", type=int, default=_env_int("GMAIL_FARM_COUNT", 5),
                   help="accounts to attempt (0 = loop forever) [default: 5]")
    p.add_argument("--delay", type=float, default=_env_float("GMAIL_FARM_DELAY", 60.0),
                   help="seconds between attempts [default: 60]")
    p.add_argument("--max-retries", type=int, default=_env_int("GMAIL_FARM_MAX_RETRIES", 3),
                   help="retries per HTTP request [default: 3]")
    p.add_argument("--backoff-base", type=float, default=_env_float("GMAIL_FARM_BACKOFF", 2.0),
                   help="base backoff seconds [default: 2]")
    p.add_argument("--out", default=os.environ.get("GMAIL_FARM_OUT", "accounts.jsonl"),
                   help="JSONL accounts file [default: accounts.jsonl]")
    p.add_argument("--log-file", default=os.environ.get("GMAIL_FARM_LOG", "gmail-farm.log"),
                   help="log file [default: gmail-farm.log]")
    p.add_argument("--proxy", default=os.environ.get("GMAIL_FARM_PROXY", ""),
                   help="optional http(s) proxy URL")
    p.add_argument("--impersonate", default=os.environ.get("GMAIL_FARM_IMPERSONATE", "chrome131_android"),
                   help="curl_cffi browser impersonation [default: chrome131_android]")
    p.add_argument("--password-length", type=int, default=_env_int("GMAIL_FARM_PASSWORD_LENGTH", 14),
                   help="generated password length [default: 14]")
    p.add_argument("--birth-year-min", type=int, default=_env_int("GMAIL_FARM_BIRTH_MIN", 1985),
                   help="earliest birth year [default: 1985]")
    p.add_argument("--birth-year-max", type=int, default=_env_int("GMAIL_FARM_BIRTH_MAX", 2005),
                   help="latest birth year [default: 2005]")
    p.add_argument("--timeout", type=float, default=_env_float("GMAIL_FARM_TIMEOUT", 30.0),
                   help="HTTP timeout seconds [default: 30]")
    p.add_argument("--max-consecutive-failures", type=int,
                   default=_env_int("GMAIL_FARM_MAX_CONSEC_FAILURES", 5),
                   help="stop after N consecutive failures, 0 = never [default: 5]")
    p.add_argument("--dry-run", action="store_true",
                   help="bootstrap only; never submit a signup step")
    p.add_argument("--verbose", action="store_true", help="verbose logging")
    p.add_argument("--browser", action="store_true",
                   help="use a real Chrome browser (Selenium) instead of "
                   "plain HTTP; needed because Google's signup requires a "
                   "BotGuard attestation only a real browser can produce")
    p.add_argument("--browser-engine", choices=["chrome", "firefox"],
                   default=os.environ.get("GMAIL_FARM_BROWSER_ENGINE", "chrome"),
                   help="browser engine for --browser (default chrome): "
                   "firefox routes through the Cameroon mobile proxy, "
                   "which Chrome cannot use (ERR_CONNECTION_RESET); "
                   "transport-proven run 78 (browser route only)")
    p.add_argument("--proxy-mode", choices=["direct", "mitm"],
                   default=os.environ.get("GMAIL_FARM_PROXY_MODE", "direct"),
                   help="how --browser reaches --proxy (default direct): "
                   "mitm routes Chrome through a local MITM forwarder "
                   "that re-originates TLS with a small ClientHello — "
                   "the only way Chrome survives the Cameroon mobile "
                   "proxy (run 79 transport probe); Chrome-only")
    p.add_argument("--phone", default=os.environ.get("GMAIL_FARM_PHONE", ""),
                   help="your OWN phone number in E.164 format "
                   "(e.g. +15551234567), used only with --browser when "
                   "Google asks for phone verification; the SMS goes to "
                   "your phone and you type the code at the prompt")
    p.add_argument("--headed", action="store_true",
                   help="show the Chrome window (needs a display); "
                   "default is headless")
    p.add_argument("--qr-pause", action=argparse.BooleanOptionalAction,
                   default=None,
                   help="pause at Google's QR-verification wall: save "
                   "the QR code to a file and wait for you to scan it "
                   "with your phone and press Enter (browser route "
                   "only) [default: on]")
    p.add_argument("--qr-downgrade", action=argparse.BooleanOptionalAction,
                   default=None,
                   help="at Google's QR-verification wall, first try "
                   "the google-qr-sms-helper downgrade (DevicePhone- "
                   "Verification RPCs -> SMS/voice selection page) "
                   "before pausing for a QR scan (browser route "
                   "only) [default: on]")
    p.add_argument("--stop-at-consent", action=argparse.BooleanOptionalAction,
                   default=None,
                   help="stop at Google's DevicePhoneVerification "
                   "consent page instead of tapping 'Send SMS' on "
                   "this desktop browser: print the consent URL and "
                   "guide you to open it in Chrome on your phone "
                   "and tap 'Send SMS' there (browser route only) "
                   "[default: off; also settable with "
                   "GMAIL_FARM_STOP_AT_CONSENT=1]")
    p.add_argument("--verify-created", action=argparse.BooleanOptionalAction,
                   default=None,
                   help="after a created account, re-sign in as it "
                   "from a fresh browser and require the myaccount "
                   "probe to pass before trusting the claim "
                   "(browser route only) [default: on; also settable "
                   "with GMAIL_FARM_VERIFY_CREATED=0]")
    p.add_argument("--check", action="store_true",
                   help="check the setup (Python version, required "
                   "packages, Google Chrome, ChromeDriver) and exit "
                   "without attempting any signup")
    p.add_argument("--list", dest="list_accounts", action="store_true",
                   help="list the accounts in accounts.jsonl (one "
                   "block per account: email, password, stage, date, "
                   "consent link) and exit without attempting any "
                   "signup; read-only, no Chrome, no network")
    p.add_argument("--stage", default="",
                   help="with --list, show only accounts at this "
                   "stage (e.g. created, consent, "
                   "phone_verification)")
    p.add_argument("--export", nargs="?", const="accounts.csv", default="",
                   metavar="FILE",
                   help="export the accounts in accounts.jsonl to a "
                   "CSV file (columns: email, password, stage, "
                   "created_at, consent_url, notes) and exit without "
                   "attempting any signup; read-only [default file "
                   "when no FILE is given: accounts.csv]")
    p.add_argument("--device", choices=["desktop", "ipad-mini", "android-phone"],
                   default=os.environ.get("GMAIL_FARM_DEVICE", "desktop"),
                   help="browser device profile (browser route only): "
                   "desktop (default), ipad-mini — the iPad Mini "
                   "spoof from google-qr-sms-helper (NOTE: verified "
                   "live 2026-11-22, after the proxy fix, it does "
                   "NOT change the signup verification page — "
                   "Google still shows the QR wall), or "
                   "android-phone — Pixel 8 / Android 14 Chrome "
                   "[default: desktop]")
    p.add_argument("--entry-point",
                   choices=["direct", "youtube", "drive", "photos",
                            "cloud-console", "play", "aistudio",
                            "chromesync", "dice"],
                   default=os.environ.get("GMAIL_FARM_ENTRY_POINT", "direct"),
                   help="browser signup entry point (browser route "
                   "only): start from a Google service instead of the "
                   "direct signup URL — youtube, drive or photos "
                   "(ytgm), cloud-console (the google-qr-sms-helper "
                   "entry point, untested for signup), play (Play "
                   "Store web), aistudio (AI Studio), chromesync "
                   "(chrome://settings/syncSetup -> Turn on sync), "
                   "dice (signin/chrome/sync?ssp=1 -> Create account; "
                   "DICE test only, run 391) [default: direct]")
    p.add_argument("--profile-dir", default=os.environ.get("GMAIL_FARM_PROFILE_DIR", ""),
                   help="persistent Chrome profile directory (browser "
                   "route only): cookies/history survive across "
                   "attempts so the profile warms up over time "
                   "(ytgm aging); unset = a fresh profile per attempt")
    p.add_argument("--warm", action="store_true",
                   help="deep warm-up pass before the signup (browser "
                   "route only): Google searches, YouTube, Maps, News "
                   "in the persistent profile (ytgm); only meaningful "
                   "with --profile-dir")
    p.add_argument("--existing-email",
                   default=os.environ.get("GMAIL_FARM_EXISTING_EMAIL", ""),
                   help="two-step mode: existing email address to create "
                   "the Google Account with, verified by email code, "
                   "then add Gmail at mail.google.com; 'pool' pops the "
                   "next unused cock.li inbox (browser route only)")
    p.add_argument("--email-code-timeout", type=float,
                   default=float(os.environ.get(
                       "GMAIL_FARM_EMAIL_CODE_TIMEOUT", "600")),
                   help="two-step mode: seconds to wait for Google's "
                   "email verification code in the existing inbox "
                   "[default: 600] (180 was too short: cock.li took "
                   "~10 min to surface the mail in run 29)")
    p.add_argument("--attempt-timeout", type=float,
                   default=_env_float("GMAIL_FARM_ATTEMPT_TIMEOUT", 600.0),
                   help="browser route: wall-clock budget in seconds "
                   "for one attempt [default: 600]. NOT the HTTP "
                   "timeout (--timeout, 30s). The email-code wait is "
                   "clamped to the remaining budget minus a 120s "
                   "reserve, so pass 1800 for the two-step attempt: "
                   "two code waits (step-1 email code + Gmail-add "
                   "code) share this one budget, and a slow ~600s "
                   "step-1 code (run 29) would otherwise starve the "
                   "second wait to 0s (two-step audit, Dec 11)")
    p.add_argument("--anchor-create", action="store_true",
                   help="anchor-create mode: in two-step mode, after "
                   "step 1 creates the Google Account, create a "
                   "second account from the signed-in session "
                   "(account switcher -> Create account) instead of "
                   "adding Gmail at mail.google.com (browser route "
                   "only; requires --existing-email)")
    p.add_argument("--sign-in-as",
                   default=os.environ.get("GMAIL_FARM_SIGN_IN_AS", ""),
                   help="B1 mode: sign in as an existing farm-created "
                   "Google Account (the anchor email) and create a "
                   "second account from the signed-in session "
                   "(browser route only; implies --anchor-create; "
                   "requires --profile-dir; the anchor password comes "
                   "from GMAIL_FARM_ANCHOR_PASSWORD, env only)")
    p.add_argument("--signup-url",
                   default=os.environ.get("GMAIL_FARM_SIGNUP_URL", ""),
                   help="signup entry URL override (browser route "
                   "only): replaces the default webcreateaccount URL. "
                   "WARNING: a tokenless lifecycle deep link is refused "
                   "at the front door (signup/unknownerror, run 84) — "
                   "use only a URL that issues dsh/TL")
    p.add_argument("--skipvpage", default=None,
                   help="skipvpage probe (browser route only): append "
                   "skipvpage=true to the signup entry URL (A), re-GET "
                   "the live crossflow URL with it (B), and/or re-GET "
                   "the cached begin URL with it (C) at the QR wall; "
                   "a combination such as BC [default: off; also "
                   "settable with GMAIL_FARM_SKIPVPAGE=B|C|BC]")
    p.add_argument("--timezone",
                   default=os.environ.get("GMAIL_FARM_TIMEZONE", ""),
                   help="JS timezone override, IANA id matching the "
                   "egress IP's country, e.g. America/New_York "
                   "(browser route only)")
    p.add_argument("--lang",
                   default=os.environ.get("GMAIL_FARM_LANG", ""),
                   help="browser language, BCP-47 tag e.g. fr-FR: sets "
                   "Chrome --lang and adds hl=<primary> to the signup "
                   "URL (browser route only)")
    p.add_argument("--identity-origin",
                   default=os.environ.get("GMAIL_FARM_IDENTITY_ORIGIN", ""),
                   help="identity name pool: 'fr' draws French names so "
                   "the identity agrees with a fr-FR browser and a "
                   "francophone exit IP (browser route only)")
    p.add_argument("--identity-username",
                   default="",
                   help="replay one ledger identity by username (H15, "
                   "run 345): load the matching accounts.jsonl row "
                   "(same name, DOB, password) instead of drawing a "
                   "fresh identity; refuses when the row is missing, "
                   "duplicated, already created, or under 24h old")
    p.add_argument("--version", action="version", version="gmail-farm 1.0.0")

    args = p.parse_args(argv)
    # --qr-pause / --no-qr-pause: None when not given (env or default
    # applies); True/False when given explicitly.
    qr_pause_env = os.environ.get("GMAIL_FARM_QR_PAUSE", "")
    if args.qr_pause is not None:
        qr_pause = args.qr_pause
        qr_pause_set = True
    elif qr_pause_env.lower() in ("0", "false", "no", "off"):
        qr_pause = False
        qr_pause_set = True
    elif qr_pause_env.lower() in ("1", "true", "yes", "on"):
        qr_pause = True
        qr_pause_set = True
    else:
        qr_pause = True
        qr_pause_set = False
    # --qr-downgrade / --no-qr-downgrade: same pattern (default on).
    qr_downgrade_env = os.environ.get("GMAIL_FARM_QR_DOWNGRADE", "")
    if args.qr_downgrade is not None:
        qr_downgrade = args.qr_downgrade
        qr_downgrade_set = True
    elif qr_downgrade_env.lower() in ("0", "false", "no", "off"):
        qr_downgrade = False
        qr_downgrade_set = True
    elif qr_downgrade_env.lower() in ("1", "true", "yes", "on"):
        qr_downgrade = True
        qr_downgrade_set = True
    else:
        qr_downgrade = True
        qr_downgrade_set = False
    # --stop-at-consent / --no-stop-at-consent: same pattern,
    # default off. The env var enables it too, but only an explicit
    # flag counts as "set" for validation — the env var predates
    # the flag and was silently ignored on non-browser runs, and
    # that behaviour is kept.
    stop_at_consent_env = os.environ.get("GMAIL_FARM_STOP_AT_CONSENT", "")
    if args.stop_at_consent is not None:
        stop_at_consent = args.stop_at_consent
        stop_at_consent_set = True
    elif stop_at_consent_env.lower() in ("1", "true", "yes", "on"):
        stop_at_consent = True
        stop_at_consent_set = False
    else:
        stop_at_consent = False
        stop_at_consent_set = False
    # --verify-created / --no-verify-created: same pattern,
    # default on.
    verify_created_env = os.environ.get("GMAIL_FARM_VERIFY_CREATED", "")
    if args.verify_created is not None:
        verify_created = args.verify_created
    elif verify_created_env.lower() in ("0", "false", "no", "off"):
        verify_created = False
    elif verify_created_env.lower() in ("1", "true", "yes", "on"):
        verify_created = True
    else:
        verify_created = True
    # --skipvpage: the flag (strict) wins over GMAIL_FARM_SKIPVPAGE
    # (lenient, legacy: only A/B/C letters survive, so a garbage
    # env value stays inert exactly as before). Canonical order ABC.
    if args.skipvpage:
        _sp_raw = args.skipvpage.upper()
        if set(_sp_raw) - set("ABC"):
            raise ValueError("--skipvpage must be a combination of "
                             "A, B and C, e.g. BC")
        skipvpage = "".join(c for c in "ABC" if c in _sp_raw)
        skipvpage_set = True
    else:
        _sp_env = os.environ.get("GMAIL_FARM_SKIPVPAGE", "")
        skipvpage = "".join(c for c in "ABC" if c in _sp_env.upper())
        skipvpage_set = False
    # --sign-in-as (B1) implies --anchor-create + --existing-email
    # (the anchor's login), so the existing validation stays
    # satisfied. The anchor password is NOT resolved here — it comes
    # from GMAIL_FARM_ANCHOR_PASSWORD in gmail_farm.py (env only).
    if args.sign_in_as:
        args.existing_email = args.sign_in_as
        args.anchor_create = True
    cfg = Config(
        count=args.count,
        delay_seconds=args.delay,
        max_retries=args.max_retries,
        backoff_base=args.backoff_base,
        out_file=args.out,
        log_file=args.log_file,
        proxy=args.proxy,
        impersonate=args.impersonate,
        password_length=args.password_length,
        birth_year_min=args.birth_year_min,
        birth_year_max=args.birth_year_max,
        timeout=args.timeout,
        max_consecutive_failures=args.max_consecutive_failures,
        dry_run=args.dry_run,
        verbose=args.verbose,
        browser=args.browser or os.environ.get("GMAIL_FARM_BROWSER", "") in ("1", "true", "yes"),
        browser_engine=args.browser_engine,
        proxy_mode=args.proxy_mode,
        phone=args.phone,
        headed=args.headed,
        qr_pause=qr_pause,
        _qr_pause_set=qr_pause_set,
        qr_downgrade=qr_downgrade,
        _qr_downgrade_set=qr_downgrade_set,
        stop_at_consent=stop_at_consent,
        _stop_at_consent_set=stop_at_consent_set,
        verify_created=verify_created,
        check=args.check,
        list_accounts=args.list_accounts,
        stage_filter=args.stage,
        export_file=args.export,
        device=args.device,
        entry_point=args.entry_point,
        profile_dir=args.profile_dir,
        warm=args.warm,
        existing_email=args.existing_email,
        email_code_timeout=args.email_code_timeout,
        attempt_timeout=args.attempt_timeout,
        anchor_create=args.anchor_create,
        sign_in_as=args.sign_in_as,
        signup_url=args.signup_url,
        skipvpage=skipvpage,
        _skipvpage_set=skipvpage_set,
        timezone=args.timezone,
        lang=args.lang,
        identity_origin=args.identity_origin,
        identity_username=args.identity_username,
    )
    cfg.validate()
    return cfg
