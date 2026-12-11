"""Unit tests for probe_dice_link.classify_dice_probe (pure, no browser)."""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from probe_dice_link import _form_reached, classify_dice_probe  # noqa: E402


def test_not_loaded_is_broken():
    v = classify_dice_probe({"loaded": False, "entered": False,
                             "form_reached": False, "affordances": [],
                             "form_url": ""})
    assert v["verdict"] == "ROUTE_BROKEN"
    assert "did not load" in v["reason"]


def test_loaded_but_no_create_account_is_broken():
    v = classify_dice_probe({"loaded": True, "entered": False,
                             "form_reached": False, "affordances": [],
                             "form_url": "https://accounts.google.com/signin/chrome/sync?ssp=1"})
    assert v["verdict"] == "ROUTE_BROKEN"
    assert "Create account" in v["reason"]


def test_entered_but_no_form_is_broken():
    v = classify_dice_probe({"loaded": True, "entered": True,
                             "form_reached": False, "affordances": [],
                             "form_url": "https://accounts.google.com/"})
    assert v["verdict"] == "ROUTE_BROKEN"


def test_form_reached_is_ok_and_params_parsed():
    url = ("https://accounts.google.com/signup/v2/webcreateaccount"
           "?flowName=GlifWebSignIn&flowEntry=SignUp&dsh=S-123")
    v = classify_dice_probe({"loaded": True, "entered": True,
                             "form_reached": True, "affordances": [],
                             "form_url": url})
    assert v["verdict"] == "ROUTE_OK"
    assert v["form_params"]["flowName"] == "GlifWebSignIn"
    assert v["form_params"]["dsh"] == "S-123"
    assert "no skip" in v["reason"]


def test_affordance_recorded_not_verdict():
    url = "https://accounts.google.com/signup/v2/webcreateaccount?flowName=x"
    v = classify_dice_probe({"loaded": True, "entered": True,
                             "form_reached": True,
                             "affordances": ["dont_have_email_link"],
                             "form_url": url})
    assert v["verdict"] == "ROUTE_OK"
    assert "dont_have_email_link" in v["reason"]
    assert v["affordances"] == ["dont_have_email_link"]


def test_lifecycle_route_counts_as_form_reached():
    # §4 staleness fix (Dec 11): a DICE landing on
    # /lifecycle/flows/signup is the signup form even with no
    # webcreateaccount marker and no firstName field yet.
    assert _form_reached(
        {"webcreateaccount": False, "first_name_field": False},
        "https://accounts.google.com/lifecycle/flows/signup"
        "?flowName=GlifWebSignIn&flowEntry=SignUp") is True


def test_unrelated_url_without_markers_is_not_form_reached():
    assert _form_reached(
        {"webcreateaccount": False, "first_name_field": False},
        "https://accounts.google.com/") is False
    assert _form_reached(
        {"webcreateaccount": False, "first_name_field": False},
        "") is False


def test_run_probe_driver_failure_is_route_broken(monkeypatch, tmp_path):
    """M4: a driver-build failure still emits a ROUTE-BROKEN verdict
    JSON (with driver_error) instead of a bare traceback."""
    import guard_gates
    import gmail_farm.browser as browser_mod
    import probe_dice_link

    monkeypatch.setattr(guard_gates, "enforce_gates", lambda: None)

    def _boom(*args, **kwargs):
        raise RuntimeError("chromedriver mismatch")

    monkeypatch.setattr(browser_mod, "create_driver", _boom)
    verdict = probe_dice_link.run_probe(
        headless=True, timeout=60, profile_dir=None,
        dump_dir=str(tmp_path))
    assert verdict["verdict"] == "ROUTE_BROKEN"
    assert verdict["driver_error"] == "chromedriver mismatch"
