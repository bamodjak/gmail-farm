"""Send the Google verification SMS through an Android SMS-gateway API.

The Gmail signup flow ends at a consent page whose only action is
"Send SMS": the phone must text a per-session token to Google's short
code (244444). No hosted SMS API can send to a short code — short
codes only receive from standard mobile subscriber devices. An
Android phone running a gateway app (textbee) IS such a device: the
app sends through the phone's own SIM, and its API accepts short
codes as recipients. After a one-time "Premium SMS: Always allow"
on the phone, it sends with no tap per message.

Flow:
  1. extract_sms_details(driver, begin_url): load the
     devicephoneverification begin URL as an iPhone (the phone that
     scanned the QR), install a fetch/XHR hook, click "Send SMS",
     and read the MTfln batchexecute RPC response, which carries
     ["<short_code>", "Send this message without editing. (<token>)"].
  2. send_sms(api_key, token, short_code): POST the token to the
     textbee gateway; the paired phone sends it to the short code.

The API key comes from the TEXTBEE_API_KEY environment variable and
is never logged. The gateway is only used when the caller opts in
(GMAIL_FARM_SMS_GATEWAY=1); without it the engine keeps the
stop-at-consent behaviour.
"""
import json
import logging
import os
import re
import time
import urllib.error
import urllib.request

_log = logging.getLogger("gmail_farm.sms_gateway")

TEXTBEE_API_URL = "https://api.textbee.dev/api/v1/gateway/send-sms"
# Google's verification short code (seen in the MTfln RPC, 2026-11-30).
GOOGLE_SHORT_CODE = "244444"

# Same fetch/XHR hook as phone_begin_probe.py: every request/response
# the page makes is recorded in window.__netlog, so the RPC fired by
# "Send SMS" can be read back.
NETLOG_HOOK = """
window.__netlog = [];
(function () {
  var push = function (e) { try { window.__netlog.push(e); } catch (_) {} };
  var of = window.fetch;
  window.fetch = function () {
    var args = arguments;
    var url = (args[0] && args[0].url) ? args[0].url : String(args[0]);
    return of.apply(this, args).then(function (res) {
      try {
        res.clone().text().then(function (t) {
          push({kind: 'fetch', url: url, status: res.status,
                body: (t || '').slice(0, 8000)});
        }).catch(function () {});
      } catch (_) {}
      return res;
    });
  };
  var oo = XMLHttpRequest.prototype.open;
  var os = XMLHttpRequest.prototype.send;
  XMLHttpRequest.prototype.open = function (m, u) {
    this._m = m; this._u = u; return oo.apply(this, arguments);
  };
  XMLHttpRequest.prototype.send = function (b) {
    var x = this;
    x.addEventListener('load', function () {
      push({kind: 'xhr', method: x._m, url: x._u, status: x.status,
            body: (x.responseText || '').slice(0, 8000)});
    });
    return os.apply(this, arguments);
  };
})();
"""

# The MTfln RPC returns the SMS as ["244444","Send this message
# without editing. (<token>)"]. Match that exact form first; fall
# back to just the token if the short code is not adjacent.
_SMS_PAIR_RE = re.compile(
    r'\[\s*"(\d{4,6})"\s*,\s*"Send this message without editing\.?\s*\(([^)]+)\)"\s*\]')
_TOKEN_ONLY_RE = re.compile(
    r'Send this message without editing\.?\s*\(([^)]+)\)')


def send_sms(api_key, message, recipient=GOOGLE_SHORT_CODE,
             device_id=None, timeout=30):
    """Send one SMS via textbee. Returns (ok, batch_id, error).

    ``message`` is the text to send (the session token). ``recipient``
    is a phone number or short code (e.g. "244444"). The API key is
    sent in the x-api-key header and is never logged. A 200 means
    textbee accepted the batch (not that the carrier delivered it).
    """
    if not api_key:
        return False, None, "no API key (set TEXTBEE_API_KEY)"
    if not message:
        return False, None, "empty message"
    payload = {"message": message, "recipients": [recipient]}
    if device_id:
        payload["deviceId"] = device_id
    req = urllib.request.Request(
        TEXTBEE_API_URL,
        data=json.dumps(payload).encode("utf-8"),
        headers={"x-api-key": api_key,
                 "Content-Type": "application/json"},
        method="POST")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            body = json.loads(resp.read().decode("utf-8") or "{}")
    except urllib.error.HTTPError as exc:
        try:
            detail = exc.read().decode("utf-8")[:300]
        except Exception:  # noqa: BLE001 - best-effort
            detail = ""
        return False, None, f"HTTP {exc.code}: {detail}"
    except Exception as exc:  # noqa: BLE001 - network failure
        return False, None, f"request failed: {exc}"
    if body.get("success") is True:
        return True, body.get("smsBatchId"), None
    return False, None, body.get("message") or body.get("error") or str(body)[:200]


def _parse_sms_details(netlog):
    """Find (short_code, token) in captured fetch/XHR bodies."""
    for entry in netlog or []:
        body = entry.get("body") or ""
        if "Send this message without editing" not in body:
            continue
        m = _SMS_PAIR_RE.search(body)
        if m:
            return m.group(1), m.group(2)
        m = _TOKEN_ONLY_RE.search(body)
        if m:
            return GOOGLE_SHORT_CODE, m.group(1)
    return None, None


def extract_sms_details(driver, begin_url, iphone_ua, timeout=30):
    """Load the begin URL as an iPhone, click "Send SMS", return the
    (short_code, token) Google wants texted. Returns (None, None)
    when the RPC does not carry them. The driver is left on the
    verify/waiting page the click lands on; the caller reloads the
    consent URL afterwards. The UA override is restored to desktop
    before returning.
    """
    # Run 98 P4: the iPhone identity comes from the shared profile
    # helper (header + hints + navigator + metrics, one identity),
    # not a bare header override; the caller's profile is restored
    # in `finally` instead of a hardcoded desktop UA. The iphone_ua
    # argument is kept for the caller's signature; the profile's
    # IPHONE_UA is authoritative. (Lazy import: browser.py imports
    # this module lazily, so a top-level import would cycle.)
    from gmail_farm.browser import (
        _apply_ua_profile, _probe_ua_identity, _ua_profile)
    _prev_profile = getattr(driver, "_ua_profile", "iphone") or "iphone"
    try:
        _apply_ua_profile(driver, _ua_profile("iphone"))
        _log.info("sms extract: UA identity probe: %s",
                  _probe_ua_identity(driver))
        driver.set_page_load_timeout(60)
        driver.get(begin_url)
        time.sleep(12)
        try:
            driver.execute_script(NETLOG_HOOK)
        except Exception as exc:  # noqa: BLE001 - hook is best-effort
            _log.warning("sms extract: netlog hook failed: %s", exc)
            return None, None
        clicked = False
        try:
            for btn in driver.find_elements("tag name", "button"):
                if (btn.text or "").strip() == "Send SMS":
                    btn.click()
                    clicked = True
                    break
        except Exception as exc:  # noqa: BLE001 - click failure
            _log.warning("sms extract: Send SMS click failed: %s", exc)
        if not clicked:
            _log.warning("sms extract: no Send SMS button on begin page")
            return None, None
        time.sleep(8)
        try:
            netlog = driver.execute_script(
                "return window.__netlog || []") or []
        except Exception as exc:  # noqa: BLE001 - read failure
            _log.warning("sms extract: netlog read failed: %s", exc)
            return None, None
        short_code, token = _parse_sms_details(netlog)
        if token:
            _log.info("sms extract: got token for short code %s "
                      "(%d netlog entries)", short_code, len(netlog))
        else:
            _log.warning("sms extract: no SMS details in %d netlog "
                         "entries", len(netlog))
        return short_code, token
    except Exception as exc:  # noqa: BLE001 - extraction failure
        _log.warning("sms extract failed: %s", exc)
        return None, None
    finally:
        try:
            _apply_ua_profile(driver, _ua_profile(_prev_profile))
        except Exception:  # noqa: BLE001 - restore is best-effort
            pass


def gateway_configured():
    """True when the SMS gateway is opted in and has an API key."""
    return (os.environ.get("GMAIL_FARM_SMS_GATEWAY") == "1"
            and bool(os.environ.get("TEXTBEE_API_KEY")))
