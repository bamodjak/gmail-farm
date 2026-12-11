#!/usr/bin/env python3
"""Load a devicephoneverification begin URL as the phone that scanned
the QR (iPhone UA) and dump what the phone's page actually offers.
Uses gmail_farm.browser.create_driver so the VM's egress proxy is
handled the same way the signup attempts do it, then overrides the
UA to iPhone via CDP before navigating.
Usage: phone_begin_probe.py <begin-url>"""
import json
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from gmail_farm.browser import create_driver, close_driver, IPHONE_UA

# Three-gate guard, direct (helper 481, O1 hardening): this script
# executes at import time with no main(), so enforce here, before
# the driver build below, instead of relying only on
# create_driver's default google_contact=True. Exits 2 when any
# gate blocks.
from guard_gates import enforce_gates
enforce_gates()

# JS hook: wrap fetch + XHR so every request/response the page makes
# (including the RPC fired by "Send SMS") is recorded in
# window.__netlog with its URL and response body. Installed after the
# page loads, before the click, so the click's RPC is captured.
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
  // Also catch any sms: / intent URL the page tries to open.
  var ow = window.open;
  window.open = function (u) {
    push({kind: 'window.open', url: String(u)});
    return ow.apply(this, arguments);
  };
})();
"""

BEGIN_URL = sys.argv[1]

driver = create_driver(headless=True, device="desktop")
try:
    # iPhone UA + metadata, same as the downgrade's override.
    driver.execute_cdp_cmd("Network.enable", {})
    driver.execute_cdp_cmd("Network.setUserAgentOverride", {
        "userAgent": IPHONE_UA,
        "acceptLanguage": "en-US,en;q=0.9",
        "platform": "iPhone",
        "userAgentMetadata": {
            "brands": [
                {"brand": "Safari", "version": "17"},
                {"brand": "Not/A)Brand", "version": "99"},
            ],
            "fullVersionList": [
                {"brand": "Safari", "version": "17.5"},
                {"brand": "Not/A)Brand", "version": "99.0.0.0"},
            ],
            "platform": "iPhone",
            "platformVersion": "17.5",
            "architecture": "",
            "model": "iPhone",
            "mobile": True,
        },
    })
    driver.set_window_size(390, 844)  # iPhone-ish viewport
    driver.set_page_load_timeout(60)
    driver.get(BEGIN_URL)
    time.sleep(15)  # let the JS render ("Verify your phone Loading")
    print("URL:", driver.current_url)
    body = ""
    try:
        body = driver.find_element("tag name", "body").text or ""
    except Exception as exc:  # noqa: BLE001
        print("body read failed:", exc)
    print("BODY TEXT:")
    print(body[:2000])
    print("--- controls ---")
    for tag in ("button", "input", "a"):
        try:
            for el in driver.find_elements("tag name", tag):
                txt = (el.text or "").strip()
                typ = el.get_attribute("type") or ""
                aria = el.get_attribute("aria-label") or ""
                href = el.get_attribute("href") or ""
                print(f"{tag} type={typ!r} text={txt[:60]!r} "
                      f"aria={aria[:40]!r} href={href[:80]!r}")
        except Exception as exc:  # noqa: BLE001
            print(tag, "read failed:", exc)
    out = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                       "runs", "begin-phone-probe.html")
    os.makedirs(os.path.dirname(out), exist_ok=True)
    with open(out, "w", encoding="utf-8") as fh:
        fh.write(driver.page_source or "")
    print("saved:", out)
    # Install the network hook now (page loaded, click not yet made).
    try:
        driver.execute_script(NETLOG_HOOK)
        print("netlog hook installed")
    except Exception as exc:  # noqa: BLE001
        print("netlog hook failed:", exc)
    # Click "Send SMS" on the phone's page and see what it does: the
    # real flow opens the SMS app with a pre-filled code to send to
    # Google. In this browser there is no SMS app, so observe the URL
    # change / page change / any sms: navigation instead.
    try:
        for btn in driver.find_elements("tag name", "button"):
            if (btn.text or "").strip() == "Send SMS":
                print("clicking Send SMS ...")
                btn.click()
                break
        time.sleep(8)
        print("URL AFTER CLICK:", driver.current_url)
        try:
            print("BODY AFTER CLICK:")
            print((driver.find_element("tag name", "body").text or "")[:1500])
        except Exception as exc:  # noqa: BLE001
            print("body read failed:", exc)
        out2 = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                            "runs", "begin-phone-probe-after-click.html")
        with open(out2, "w", encoding="utf-8") as fh:
            fh.write(driver.page_source or "")
        print("saved:", out2)
        # Dump the captured network traffic (the click's RPC, if any).
        try:
            netlog = driver.execute_script(
                "return window.__netlog || []") or []
            out3 = os.path.join(
                os.path.dirname(os.path.abspath(__file__)),
                "runs", "begin-phone-netlog.json")
            with open(out3, "w", encoding="utf-8") as fh:
                json.dump(netlog, fh, indent=2)
            print("netlog entries:", len(netlog), "saved:", out3)
            for entry in netlog:
                print("NET:", entry.get("kind"),
                      (entry.get("url") or "")[:110],
                      "status", entry.get("status"))
        except Exception as exc:  # noqa: BLE001
            print("netlog dump failed:", exc)
    except Exception as exc:  # noqa: BLE001
        print("Send SMS click failed:", exc)
finally:
    close_driver(driver)
