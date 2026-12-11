"""Unit tests for probe_dice_branded.classify_dice_branded_probe (pure, no browser)."""

import os
import stat
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from probe_dice_branded import (  # noqa: E402
    classify_dice_branded_probe,
    is_branded_chrome,
)


def _obs(**overrides):
    base = {"branded": True, "loaded": True, "header_seen": True,
            "entered": True, "form_reached": True,
            "form_url": ("https://accounts.google.com/signup/v2/"
                         "webcreateaccount?flowName=GlifWebSignIn"
                         "&flowEntry=SignUp&ssp=1&dsh=S-123"),
            "redirect_target": ""}
    base.update(overrides)
    return base


def test_no_branded_chrome_is_brand_missing():
    v = classify_dice_branded_probe(_obs(branded=False))
    assert v["verdict"] == "BRAND-MISSING"
    assert "no branded" in v["reason"]


def test_webui_not_loaded_is_route_broken():
    v = classify_dice_branded_probe(_obs(loaded=False))
    assert v["verdict"] == "ROUTE-BROKEN"
    assert "did not load" in v["reason"]


def test_loaded_but_no_create_account_is_route_broken():
    v = classify_dice_branded_probe(_obs(entered=False, form_reached=False))
    assert v["verdict"] == "ROUTE-BROKEN"
    assert "Create account" in v["reason"]


def test_form_reached_without_header_is_header_absent():
    v = classify_dice_branded_probe(_obs(header_seen=False))
    assert v["verdict"] == "HEADER-ABSENT"
    assert "NO DICE request header" in v["reason"]
    assert v["dice_header_seen"] is False


def test_header_seen_and_form_reached_is_dice_brand_ok():
    v = classify_dice_branded_probe(_obs())
    assert v["verdict"] == "DICE-BRAND-OK"
    assert v["form_params"]["flowName"] == "GlifWebSignIn"
    assert v["form_params"]["dsh"] == "S-123"
    assert v["ssp_propagated"] is True
    assert v["route"] == "webcreateaccount"
    assert v["dice_header_seen"] is True


def test_lifecycle_route_detected():
    v = classify_dice_branded_probe(_obs(
        form_url="https://accounts.google.com/lifecycle/flows/signup"
                 "?flowName=GlifWebSignIn&ssp=1"))
    assert v["verdict"] == "DICE-BRAND-OK"
    assert v["route"] == "lifecycle"
    assert v["ssp_propagated"] is True


def test_redirect_target_recorded_not_verdict():
    v = classify_dice_branded_probe(_obs(
        redirect_target="https://accounts.google.com/signin/chrome/sync?ssp=1"))
    assert v["verdict"] == "DICE-BRAND-OK"
    assert v["redirect_target"].endswith("signin/chrome/sync?ssp=1")


def _write_fake_chrome(tmp_path, body):
    path = tmp_path / "chrome"
    path.write_text("#!/bin/sh\n" + body + "\n")
    path.chmod(path.stat().st_mode | stat.S_IXUSR)
    return str(path)


def test_is_branded_chrome_accepts_branded(tmp_path):
    fake = _write_fake_chrome(
        tmp_path, 'echo "Google Chrome 139.0.7258.66"')
    assert is_branded_chrome(fake) is True


def test_is_branded_chrome_rejects_chrome_for_testing(tmp_path):
    # Run 518: "Google Chrome for Testing ..." false-positived on
    # the old startswith check, so the probe would stage variant B
    # on the wrong binary.
    fake = _write_fake_chrome(
        tmp_path, 'echo "Google Chrome for Testing 158.0.8127.36"')
    assert is_branded_chrome(fake) is False


def test_is_branded_chrome_rejects_chromium_and_failures(tmp_path):
    fake = _write_fake_chrome(
        tmp_path, 'echo "Chromium 139.0.7258.66"')
    assert is_branded_chrome(fake) is False
    assert is_branded_chrome("/nonexistent/chrome") is False


def test_run_probe_driver_failure_is_route_broken(monkeypatch, tmp_path):
    """M4: a driver-build failure still emits a ROUTE-BROKEN verdict
    JSON (with driver_error) instead of a bare traceback."""
    import guard_gates
    import gmail_farm.browser as browser_mod
    import probe_dice_branded

    monkeypatch.setattr(guard_gates, "enforce_gates", lambda: None)
    monkeypatch.setattr(probe_dice_branded, "is_branded_chrome",
                        lambda path: True)

    def _boom(*args, **kwargs):
        raise RuntimeError("chromedriver mismatch")

    monkeypatch.setattr(browser_mod, "create_driver", _boom)
    verdict = probe_dice_branded.run_probe(
        headless=True, binary_path="/usr/bin/google-chrome",
        dump_dir=str(tmp_path))
    assert verdict["verdict"] == "ROUTE-BROKEN"
    assert verdict["driver_error"] == "chromedriver mismatch"
