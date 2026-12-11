"""Unit tests for gmail_farm.browser._with_param (pure, no browser).

_with_param is the URL surgery the skipvpage probe (audit gaps 2,
run 198 main loop / run 222 anchor loop) depends on: it appends
``skipvpage=true`` to the live crossflow URL (variant B) or the cached
begin URL (variant C). Its docstring promises TL/dsh/continue tokens
pass through unchanged — these tests pin that promise, because a
probe that silently mangles the session tokens would test nothing
and burn a live attempt on a corrupted URL.

No direct tests existed before this file (the anchor-loop fake-driver
tests only assert "skipvpage=true" appears in the GET call).
"""
import sys
from pathlib import Path
from urllib.parse import parse_qs, parse_qsl, urlparse

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from gmail_farm.browser import _with_param  # noqa: E402


def _params(url):
    return {k: v[0] for k, v in parse_qs(urlparse(url).query).items()}


CROSSFLOW_URL = (
    "https://accounts.google.com/lifecycle/steps/signup/"
    "crossflowverification?TL=AA-test&continue="
    "https://myaccount.google.com/&flowEntry=SignUp"
)


def test_appends_skipvpage_and_preserves_tokens():
    out = _with_param(CROSSFLOW_URL, "skipvpage", "true")
    params = _params(out)
    assert params["skipvpage"] == "true"
    assert params["TL"] == "AA-test"
    assert params["continue"] == "https://myaccount.google.com/"
    assert params["flowEntry"] == "SignUp"
    assert out.startswith(
        "https://accounts.google.com/lifecycle/steps/signup/"
        "crossflowverification?")


def test_replaces_existing_skipvpage_value():
    url = CROSSFLOW_URL + "&skipvpage=false"
    out = _with_param(url, "skipvpage", "true")
    assert _params(out)["skipvpage"] == "true"
    # No duplicate key survives the replacement.
    assert out.count("skipvpage") == 1


def test_url_without_query_gets_param():
    out = _with_param("https://accounts.google.com/signup", "skipvpage",
                      "true")
    assert _params(out)["skipvpage"] == "true"


def test_other_params_untouched():
    out = _with_param(CROSSFLOW_URL, "foo", "bar")
    params = _params(out)
    assert params["foo"] == "bar"
    assert params["TL"] == "AA-test"
    assert "skipvpage" not in params


def test_dsh_token_survives():
    url = ("https://accounts.google.com/signup/v2/webcreateaccount"
           "?flowName=GlifWebSignIn&flowEntry=SignUp&dsh=S-123abc")
    out = _with_param(url, "skipvpage", "true")
    assert _params(out)["dsh"] == "S-123abc"
    assert _params(out)["flowName"] == "GlifWebSignIn"


def test_blank_param_value_survives():
    # G1 (run 516): the old dict(parse_qsl(...)) dropped blank values.
    url = ("https://accounts.google.com/signup/v2/webcreateaccount"
           "?flowName=GlifWebSignIn&empty=&dsh=S-123abc")
    out = _with_param(url, "skipvpage", "true")
    pairs = parse_qsl(urlparse(out).query, keep_blank_values=True)
    assert ("empty", "") in pairs
    assert ("dsh", "S-123abc") in pairs
    assert ("skipvpage", "true") in pairs


def test_duplicate_keys_survive():
    # G1 (run 516): the old dict() collapsed duplicate keys.
    url = "https://accounts.google.com/signup?x=1&x=2&y=3"
    out = _with_param(url, "skipvpage", "true")
    pairs = parse_qsl(urlparse(out).query, keep_blank_values=True)
    assert pairs.count(("x", "1")) == 1
    assert pairs.count(("x", "2")) == 1
    assert ("y", "3") in pairs
    assert ("skipvpage", "true") in pairs


def test_replace_removes_all_occurrences_of_target_key():
    url = CROSSFLOW_URL + "&skipvpage=false&skipvpage=false"
    out = _with_param(url, "skipvpage", "true")
    pairs = parse_qsl(urlparse(out).query, keep_blank_values=True)
    assert [v for k, v in pairs if k == "skipvpage"] == ["true"]
