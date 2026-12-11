#!/usr/bin/env python3
"""Sign-in existence probe for error/1 "failed" accounts (run 32/33).

Usage: probe_signin.py <email> <password> [workdir-tag]
- Opens Google sign-in on the warmed profile (profiles/vm-warm1).
- Enters the email; if Google shows a password field the account EXISTS.
- If it exists, enters the password and records the outcome
  (signed in / wrong password / challenge page).
- If Google says "Couldn't find your Google Account", error/1 is
  confirmed as a commit-time refusal.
- Dumps the final page to runs/signin-<tag>.html and prints a verdict.

No account is created; no pool inbox is burned.
"""
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from gmail_farm.browser import create_driver, close_driver  # noqa: E402

EMAIL = sys.argv[1]
PASSWORD = sys.argv[2]
TAG = sys.argv[3] if len(sys.argv) > 3 else EMAIL.split("@")[0]

RUNS = os.path.join(os.path.dirname(os.path.abspath(__file__)), "runs")
os.makedirs(RUNS, exist_ok=True)

from selenium.webdriver.common.by import By  # noqa: E402
from selenium.webdriver.support.ui import WebDriverWait  # noqa: E402
from selenium.webdriver.support import expected_conditions as EC  # noqa: E402


def snap(driver, label):
    txt = ""
    try:
        txt = driver.find_element(By.TAG_NAME, "body").text
    except Exception:
        pass
    print(f"[{label}] url={driver.current_url}", flush=True)
    print(f"[{label}] text={txt[:600]!r}", flush=True)
    return txt


def main():
    # Three-gate guard, direct (helper 481, O1 hardening): enforce
    # here instead of relying only on create_driver's default
    # google_contact=True, so a future edit adding
    # google_contact=False cannot silently unguard this probe.
    # Exits 2 when any gate blocks.
    from guard_gates import enforce_gates
    enforce_gates()
    driver = create_driver(headless=True,
                           profile_dir="profiles/vm-warm1")
    try:
        driver.get("https://accounts.google.com/signin/v2/identifier"
                   "?flowName=GlifWebSignIn&flowEntry=ServiceLogin")
        wait = WebDriverWait(driver, 30)
        ident = wait.until(EC.presence_of_element_located(
            (By.ID, "identifierId")))
        ident.clear()
        ident.send_keys(EMAIL)
        driver.find_element(By.ID, "identifierNext").click()
        time.sleep(4)
        txt = snap(driver, "after-email")
        low = txt.lower()
        if "couldn't find your google account" in low or \
                "couldn’t find your google account" in low or \
                "couldn't find this account" in low or \
                "couldn’t find this account" in low:
            print("VERDICT: NOT_FOUND — error/1 was a commit-time refusal",
                  flush=True)
            return 2
        pw_present = False
        try:
            driver.find_element(By.NAME, "Passwd")
            pw_present = True
        except Exception:
            pass
        if not pw_present:
            # Maybe a challenge or CAPTCHA instead of the password field.
            with open(os.path.join(RUNS, f"signin-{TAG}.html"), "w") as fh:
                fh.write(driver.page_source)
            print("VERDICT: UNKNOWN — no password field and no not-found "
                  "message; dump saved", flush=True)
            return 3
        print("ACCOUNT EXISTS — password page shown, submitting password",
              flush=True)
        pw = driver.find_element(By.NAME, "Passwd")
        pw.clear()
        pw.send_keys(PASSWORD)
        driver.find_element(By.ID, "passwordNext").click()
        time.sleep(5)
        txt = snap(driver, "after-password")
        low = txt.lower()
        with open(os.path.join(RUNS, f"signin-{TAG}.html"), "w") as fh:
            fh.write(driver.page_source)
        if "wrong password" in low:
            print("VERDICT: EXISTS_WRONG_PASSWORD — account exists, "
                  "password mismatch", flush=True)
            return 0
        if "verify it’s you" in low or "verify it's you" in low or \
                "2-step verification" in low:
            print("VERDICT: EXISTS_CHALLENGE — account exists, Google "
                  "wants extra verification", flush=True)
            return 0
        if "myaccount.google.com" in driver.current_url or \
                "welcome" in low or "my account" in low:
            print("VERDICT: SIGNED_IN — account exists and signed in",
                  flush=True)
            return 0
        print("VERDICT: EXISTS_OTHER — password accepted path unclear; "
              "dump saved", flush=True)
        return 0
    finally:
        close_driver(driver)


if __name__ == "__main__":
    sys.exit(main())
