#!/usr/bin/env python3
"""Quick Yandex signup probe (run 35): does the registration form load from
the VM datacenter IP, and is there a 'no phone number' path?
Read-only probe: loads the form, dumps text, quits. No account created."""
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from gmail_farm.browser import create_driver, close_driver  # noqa: E402
from selenium.webdriver.common.by import By  # noqa: E402

# Yandex only, vm-warm1 profile: never touches a Google host and
# never opens longwarm, so the K42 floor guard is opted out (run 264).
driver = create_driver(headless=True, profile_dir="profiles/vm-warm1",
                       google_contact=False)
try:
    driver.get("https://passport.yandex.com/registration?mode=register")
    time.sleep(8)
    print("URL:", driver.current_url, flush=True)
    txt = driver.find_element(By.TAG_NAME, "body").text
    print("TEXT:", txt[:1500], flush=True)
    print("HAS_NO_PHONE_LINK:", ("don't have a phone" in txt.lower()
                                 or "no phone" in txt.lower()
                                 or "without a phone" in txt.lower()), flush=True)
    print("HAS_PHONE_FIELD:", ("phone" in txt.lower()), flush=True)
finally:
    close_driver(driver)
print("PROBE_DONE", flush=True)
