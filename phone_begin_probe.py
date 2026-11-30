#!/usr/bin/env python3
"""Load a devicephoneverification begin URL as the phone that scanned
the QR (iPhone UA) and dump what the phone's page actually offers.
Uses gmail_farm.browser.create_driver so the VM's egress proxy is
handled the same way the signup attempts do it, then overrides the
UA to iPhone via CDP before navigating.
Usage: phone_begin_probe.py <begin-url>"""
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from gmail_farm.browser import create_driver, close_driver, IPHONE_UA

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
    except Exception as exc:  # noqa: BLE001
        print("Send SMS click failed:", exc)
finally:
    close_driver(driver)
