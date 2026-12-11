#!/usr/bin/env python3
"""Extended fingerprint probe (run 25, stealth-driver angle).

Measures the automation signals the CURRENT create_driver() leaves
visible to page JavaScript, on a local HTTP page only — no Google
navigation, no signup attempt. Run ONLY when no gmail_farm.py
browser run is alive (one Chrome at a time).

Usage:
    GMAIL_FARM_CHROME_BIN=... .venv/bin/python probe_fingerprint.py [desktop|android-phone|ipad-mini]
"""
import json
import os
import sys
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from gmail_farm.browser import close_driver, create_driver

DEVICE = sys.argv[1] if len(sys.argv) > 1 else "desktop"

PROBE_JS = r"""
const done = arguments[arguments.length - 1];
(async () => {
  const out = {};
  out.webdriver = navigator.webdriver;
  out.webdriver_own_prop = Object.prototype.hasOwnProperty.call(navigator, 'webdriver');
  out.webdriver_descriptor = (() => { try {
    const d = Object.getOwnPropertyDescriptor(navigator, 'webdriver');
    return d ? ('get' in d ? 'own-getter' : 'own-value') : 'inherited-only';
  } catch (e) { return 'error:' + e; } })();
  out.ua = navigator.userAgent;
  out.platform = navigator.platform;
  out.vendor = navigator.vendor;
  out.languages = navigator.languages;
  out.plugins_len = navigator.plugins.length;
  out.plugins = Array.from(navigator.plugins).map(p => p.name);
  out.mimeTypes_len = navigator.mimeTypes.length;
  out.hardwareConcurrency = navigator.hardwareConcurrency;
  out.deviceMemory = navigator.deviceMemory;
  out.maxTouchPoints = navigator.maxTouchPoints;
  out.connection = navigator.connection ? {rtt: navigator.connection.rtt, effectiveType: navigator.connection.effectiveType} : null;
  out.userAgentData_brands = (navigator.userAgentData && navigator.userAgentData.brands || []).map(b => b.brand + ' ' + b.version);
  out.userAgentData_mobile = navigator.userAgentData ? navigator.userAgentData.mobile : null;
  try {
    const he = await navigator.userAgentData.getHighEntropyValues(['platformVersion','architecture','model','bitness']);
    out.uaData_highEntropy = he;
  } catch (e) { out.uaData_highEntropy = 'error:' + e; }
  out.window_chrome = typeof window.chrome;
  out.window_chrome_keys = window.chrome ? Object.keys(window.chrome) : null;
  out.chrome_runtime = window.chrome && typeof window.chrome.runtime;
  out.chrome_app = window.chrome && typeof window.chrome.app;
  out.notification_permission = (typeof Notification !== 'undefined') ? Notification.permission : 'no-Notification';
  try {
    const p = await navigator.permissions.query({name: 'notifications'});
    out.permissions_notifications = p.state;
  } catch (e) { out.permissions_notifications = 'error:' + e; }
  out.outer = [window.outerWidth, window.outerHeight];
  out.inner = [window.innerWidth, window.innerHeight];
  out.screen = [screen.width, screen.height, screen.availWidth, screen.availHeight, screen.colorDepth, screen.pixelDepth];
  out.devicePixelRatio = window.devicePixelRatio;
  out.timezone = Intl.DateTimeFormat().resolvedOptions().timeZone;
  out.tz_offset_min = new Date().getTimezoneOffset();
  out.cdc_props = Object.getOwnPropertyNames(window).filter(k => k.indexOf('cdc_') === 0);
  out.cdc_in_window = Object.keys(window).filter(k => k.indexOf('cdc_') === 0);
  // WebGL renderer (SwiftShader = software rasteriser, a headless tell)
  try {
    const c = document.createElement('canvas');
    const gl = c.getContext('webgl') || c.getContext('experimental-webgl');
    if (gl) {
      const ext = gl.getExtension('WEBGL_debug_renderer_info');
      out.webgl_vendor = ext ? gl.getParameter(ext.UNMASKED_VENDOR_WEBGL) : null;
      out.webgl_renderer = ext ? gl.getParameter(ext.UNMASKED_RENDERER_WEBGL) : null;
    } else { out.webgl_vendor = 'no-context'; out.webgl_renderer = 'no-context'; }
  } catch (e) { out.webgl_vendor = 'error:' + e; out.webgl_renderer = 'error:' + e; }
  out.function_toString_permissions = Function.prototype.toString.call(navigator.permissions.query);
  done(out);
})()
"""


class _Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        body = b"<html><body>probe</body></html>"
        self.send_response(200)
        self.send_header("Content-Type", "text/html")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass


def main():
    server = HTTPServer(("127.0.0.1", 0), _Handler)
    port = server.server_address[1]
    threading.Thread(target=server.serve_forever, daemon=True).start()
    # Local-only check (127.0.0.1 server): never touches a Google
    # host, so the K42 floor guard is opted out (run 264).
    driver = create_driver(device=DEVICE, google_contact=False)
    try:
        driver.get(f"http://127.0.0.1:{port}/")
        result = driver.execute_async_script(PROBE_JS)
        print(json.dumps(result, indent=2, default=str))
    finally:
        close_driver(driver)


if __name__ == "__main__":
    main()
