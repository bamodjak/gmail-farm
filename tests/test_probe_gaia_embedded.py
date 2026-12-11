"""Unit tests for probe_gaia_embedded.classify_gaia_embedded_probe
(pure, no browser). Mirrors tests/test_probe_dice.py."""

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from probe_gaia_embedded import (  # noqa: E402
    GAIA_EMBEDDED_BASE,
    _form_reached,
    classify_gaia_embedded_probe,
    embedded_url,
)


def _obs(**kw):
    base = {"loaded": False, "landed_url": "",
            "embedded_context": False, "embedded_only": False,
            "entered": False, "form_reached": False,
            "affordances": [], "form_url": "", "new_window": False}
    base.update(kw)
    return base


def test_not_loaded_is_broken():
    v = classify_gaia_embedded_probe(_obs())
    assert v["verdict"] == "ROUTE_BROKEN"
    assert "did not load" in v["reason"]


def test_embedded_only_surface():
    v = classify_gaia_embedded_probe(_obs(
        loaded=True, embedded_context=True, embedded_only=True,
        landed_url=GAIA_EMBEDDED_BASE))
    assert v["verdict"] == "EMBEDDED_ONLY"
    assert "chrome://chrome-signin" in v["reason"]


def test_redirected_plain():
    v = classify_gaia_embedded_probe(_obs(
        loaded=True, embedded_context=False,
        landed_url="https://accounts.google.com/signin/v2/identifier"))
    assert v["verdict"] == "REDIRECTED_PLAIN"
    assert "standard web flow" in v["reason"]


def test_loaded_but_no_create_account_is_broken():
    v = classify_gaia_embedded_probe(_obs(
        loaded=True, embedded_context=True,
        landed_url=GAIA_EMBEDDED_BASE))
    assert v["verdict"] == "ROUTE_BROKEN"
    assert "Create account" in v["reason"]


def test_entered_but_no_form_is_broken():
    v = classify_gaia_embedded_probe(_obs(
        loaded=True, embedded_context=True, entered=True,
        landed_url=GAIA_EMBEDDED_BASE))
    assert v["verdict"] == "ROUTE_BROKEN"
    assert "never reached" in v["reason"]


def test_form_reached_is_ok_and_params_parsed():
    url = ("https://accounts.google.com/signup/v2/webcreateaccount"
           "?flowName=GlifWebSignIn&flowEntry=SignUp&dsh=S-123")
    v = classify_gaia_embedded_probe(_obs(
        loaded=True, embedded_context=True, entered=True,
        form_reached=True, form_url=url,
        landed_url=GAIA_EMBEDDED_BASE))
    assert v["verdict"] == "ROUTE_OK"
    assert v["form_params"]["flowName"] == "GlifWebSignIn"
    assert v["form_params"]["dsh"] == "S-123"
    assert "no skip" in v["reason"]


def test_affordance_recorded_not_verdict():
    url = "https://accounts.google.com/signup/v2/webcreateaccount?flowName=x"
    v = classify_gaia_embedded_probe(_obs(
        loaded=True, embedded_context=True, entered=True,
        form_reached=True, affordances=["dont_have_email_link"],
        form_url=url, landed_url=GAIA_EMBEDDED_BASE))
    assert v["verdict"] == "ROUTE_OK"
    assert "dont_have_email_link" in v["reason"]
    assert v["affordances"] == ["dont_have_email_link"]


def test_embedded_only_beats_redirect():
    # Classifier checks embedded_only before embedded_context.
    v = classify_gaia_embedded_probe(_obs(
        loaded=True, embedded_context=False, embedded_only=True,
        landed_url="https://accounts.google.com/"))
    assert v["verdict"] == "EMBEDDED_ONLY"


def test_embedded_url_variants():
    assert embedded_url("A") == GAIA_EMBEDDED_BASE
    assert embedded_url("B") == GAIA_EMBEDDED_BASE + "?flow=embedded_promo"
    assert embedded_url("C") == GAIA_EMBEDDED_BASE + "?ssp=1"
    with pytest.raises(KeyError):
        embedded_url("Z")


def test_form_reached_webcreateaccount():
    assert _form_reached({"webcreateaccount": True}, "https://x/") is True


def test_form_reached_first_name_field():
    assert _form_reached({"first_name_field": True}, "https://x/") is True


def test_form_reached_lifecycle_route():
    assert _form_reached({}, "https://accounts.google.com/lifecycle/flows/signup") is True


def test_form_reached_false():
    assert _form_reached({}, "https://accounts.google.com/signin") is False
