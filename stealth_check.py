#!/usr/bin/env python3
"""Mechanical stealth check (run 18 fix): prove the automation tells
are gone on a REAL navigated document, before burning a signup attempt.

Asserts on a data: URL page AND after a second navigation:
  - navigator.webdriver === undefined
  - navigator.userAgent contains the real Chrome version (158)
  - navigator.userAgentData.brands includes 158
  - a WebGL context can be created
Usage:
    GMAIL_FARM_CHROME_BIN=... .venv/bin/python stealth_check.py [desktop|ipad-mini|android-phone]
"""
import os
import sys
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from gmail_farm.browser import close_driver, create_driver

DEVICE = sys.argv[1] if len(sys.argv) > 1 else "desktop"
CHECKS_JS = """
(() => ({
  webdriver: navigator.webdriver,
  ua: navigator.userAgent,
  brands: (navigator.userAgentData && navigator.userAgentData.brands || [])
            .map(b => b.brand + ' ' + b.version),
  webgl: !!document.createElement('canvas').getContext('webgl'),
}))()
"""


class _Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        body = b"<html><body>stealth</body></html>"
        self.send_response(200)
        self.send_header("Content-Type", "text/html")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass


def main():
    # Real http page as well as data: URLs (run 19): userAgentData
    # brands can be restricted/empty on data: URLs, so a data:-only
    # check can pass or fail for the wrong reason.
    server = HTTPServer(("127.0.0.1", 0), _Handler)
    port = server.server_address[1]
    threading.Thread(target=server.serve_forever, daemon=True).start()
    # Local-only check (data: URLs + 127.0.0.1 server): never touches
    # a Google host, so the K42 floor guard is opted out (run 264).
    driver = create_driver(device=DEVICE, google_contact=False)
    try:
        results = []
        for url in ("data:text/html,<html><body>one</body></html>",
                    "data:text/html,<html><body>two</body></html>",
                    f"http://127.0.0.1:{port}/"):
            driver.get(url)
            # .strip(): CHECKS_JS starts with a newline, and `return`
            # + newline triggers ASI (return undefined) — run 19.
            results.append(driver.execute_script(
                "return " + CHECKS_JS.strip()))
        ok = True
        urls = ("data:text/html,<html><body>one</body></html>",
                "data:text/html,<html><body>two</body></html>",
                f"http://127.0.0.1:{port}/")
        for i, (r, url) in enumerate(zip(results, urls), 1):
            print(f"page {i}: webdriver={r['webdriver']} webgl={r['webgl']}")
            print(f"  ua={r['ua']}")
            print(f"  brands={r['brands']}")
            if r["webdriver"] is not None:
                print("  FAIL: navigator.webdriver is not undefined")
                ok = False
            if "158" not in r["ua"]:
                print("  FAIL: UA does not contain 158")
                ok = False
            if "HeadlessChrome" in r["ua"]:
                print("  FAIL: UA still says HeadlessChrome")
                ok = False
            if url.startswith("http"):
                # data: URLs restrict userAgentData (brands == []),
                # so only the real http page proves the brands.
                if not any("158" in b for b in r["brands"]):
                    print("  FAIL: no brand reports 158")
                    ok = False
            if not r["webgl"]:
                print("  FAIL: no WebGL context")
                ok = False
        print("STEALTH CHECK:", "PASS" if ok else "FAIL")
        sys.exit(0 if ok else 1)
    finally:
        close_driver(driver)


if __name__ == "__main__":
    main()
