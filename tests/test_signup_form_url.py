"""Unit tests for gmail_farm.browser._is_signup_form_url (pure, no browser).

§4 staleness fix (Dec 11 2026): the signup form is recognised by URL
for both the classic webcreateaccount page and the lifecycle signup
route (/lifecycle/flows/signup, run 386 §1a), so a DICE entry landing
on the lifecycle route is not misread as a failed entry.
"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from gmail_farm.browser import _is_signup_form_url  # noqa: E402


def test_webcreateaccount_url_is_signup_form():
    assert _is_signup_form_url(
        "https://accounts.google.com/signup/v2/webcreateaccount"
        "?flowName=GlifWebSignIn&flowEntry=SignUp") is True


def test_lifecycle_route_is_signup_form():
    assert _is_signup_form_url(
        "https://accounts.google.com/lifecycle/flows/signup"
        "?flowName=GlifWebSignIn&flowEntry=SignUp") is True


def test_other_accounts_url_is_not_signup_form():
    assert _is_signup_form_url("https://accounts.google.com/") is False
    assert _is_signup_form_url(
        "https://accounts.google.com/signin/chrome/sync?ssp=1") is False


def test_empty_or_none_url_is_not_signup_form():
    assert _is_signup_form_url("") is False
    assert _is_signup_form_url(None) is False
