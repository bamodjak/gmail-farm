"""Unit tests for the --skipvpage CLI flag (audit gap 2).

Wires the run-198/222 skipvpage probe (variants A/B/C) to a CLI
flag so a future live run can select it without an env var:
--skipvpage A puts skipvpage=true on the signup entry URL,
B re-GETs the live crossflow URL with it, C re-GETs the cached
begin URL with it. GMAIL_FARM_SKIPVPAGE keeps working as before
(env fallback, lenient); the flag wins when both are set.

Pure / config tests only — no browser, no network.
"""
import sys
from pathlib import Path
from urllib.parse import parse_qs, urlparse

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from gmail_farm.browser import SIGNUP_URL, _skipvpage_mode, _with_param  # noqa: E402
from gmail_farm.config import build_config  # noqa: E402


@pytest.fixture(autouse=True)
def _no_skipvpage_env(monkeypatch):
    monkeypatch.delenv("GMAIL_FARM_SKIPVPAGE", raising=False)


def _params(url):
    return {k: v[0] for k, v in parse_qs(urlparse(url).query).items()}


# --- CLI flag parsing -------------------------------------------------

def test_flag_default_off():
    cfg = build_config(["--browser", "--count", "1"])
    assert cfg.skipvpage == ""


def test_flag_single_variant():
    cfg = build_config(["--browser", "--count", "1", "--skipvpage", "A"])
    assert cfg.skipvpage == "A"


def test_flag_combination():
    cfg = build_config(["--browser", "--count", "1", "--skipvpage", "BC"])
    assert cfg.skipvpage == "BC"


def test_flag_all_variants():
    cfg = build_config(["--browser", "--count", "1", "--skipvpage", "ABC"])
    assert cfg.skipvpage == "ABC"


def test_flag_lowercase_normalised():
    cfg = build_config(["--browser", "--count", "1", "--skipvpage", "bc"])
    assert cfg.skipvpage == "BC"


def test_flag_order_canonicalised():
    cfg = build_config(["--browser", "--count", "1", "--skipvpage", "CB"])
    assert cfg.skipvpage == "BC"


def test_flag_invalid_value_rejected():
    with pytest.raises(ValueError):
        build_config(["--browser", "--count", "1", "--skipvpage", "X"])
    with pytest.raises(ValueError):
        build_config(["--browser", "--count", "1", "--skipvpage", "ABX"])


def test_flag_needs_browser():
    with pytest.raises(ValueError):
        build_config(["--count", "1", "--skipvpage", "B"])


def test_flag_composes_with_signup_url():
    url = ("https://accounts.google.com/signup/v2/webcreateaccount"
           "?flowName=GlifWebSignIn&flowEntry=SignUp")
    cfg = build_config(["--browser", "--count", "1",
                        "--signup-url", url, "--skipvpage", "A"])
    assert cfg.signup_url == url
    assert cfg.skipvpage == "A"


# --- env var fallback (legacy behaviour preserved) --------------------

def test_env_fallback(monkeypatch):
    monkeypatch.setenv("GMAIL_FARM_SKIPVPAGE", "BC")
    cfg = build_config(["--browser", "--count", "1"])
    assert cfg.skipvpage == "BC"


def test_env_lowercase_normalised(monkeypatch):
    monkeypatch.setenv("GMAIL_FARM_SKIPVPAGE", "c")
    cfg = build_config(["--browser", "--count", "1"])
    assert cfg.skipvpage == "C"


def test_env_garbage_stays_inert(monkeypatch):
    # Pre-flag behaviour: a garbage env value did nothing (no B/C
    # letters -> probe off), it did not error.
    monkeypatch.setenv("GMAIL_FARM_SKIPVPAGE", "xyz")
    cfg = build_config(["--browser", "--count", "1"])
    assert cfg.skipvpage == ""


def test_flag_wins_over_env(monkeypatch):
    monkeypatch.setenv("GMAIL_FARM_SKIPVPAGE", "BC")
    cfg = build_config(["--browser", "--count", "1", "--skipvpage", "A"])
    assert cfg.skipvpage == "A"


# --- _skipvpage_mode helper (browser.py) ------------------------------

def test_mode_flag_wins_over_env(monkeypatch):
    monkeypatch.setenv("GMAIL_FARM_SKIPVPAGE", "BC")
    assert _skipvpage_mode("A") == "A"


def test_mode_env_used_when_flag_empty(monkeypatch):
    monkeypatch.setenv("GMAIL_FARM_SKIPVPAGE", "bc")
    assert _skipvpage_mode("") == "BC"


def test_mode_off_when_both_empty():
    assert _skipvpage_mode("") == ""


def test_mode_env_garbage_inert(monkeypatch):
    monkeypatch.setenv("GMAIL_FARM_SKIPVPAGE", "xyz")
    assert _skipvpage_mode("") == ""


def test_mode_canonical_order():
    assert _skipvpage_mode("CBA") == "ABC"


# --- variant A: entry URL composition (pure _with_param chain) --------

def test_variant_a_entry_url_carries_flag_and_tokens():
    # The exact transform create_account applies to the entry URL
    # when "A" is in the mode: SIGNUP_URL + skipvpage=true, with
    # flowName/flowEntry intact.
    out = _with_param(SIGNUP_URL, "skipvpage", "true")
    params = _params(out)
    assert params["skipvpage"] == "true"
    assert params["flowName"] == "GlifWebSignIn"
    assert params["flowEntry"] == "SignUp"


def test_variant_a_composes_with_signup_url_override():
    # --signup-url form: the flag is applied after the override is
    # selected, so an override URL gets the parameter too.
    override = ("https://accounts.google.com/signup/v2/webcreateaccount"
                "?flowName=GlifWebSignIn&flowEntry=SignUp&dsh=S-1")
    out = _with_param(override, "skipvpage", "true")
    params = _params(out)
    assert params["skipvpage"] == "true"
    assert params["dsh"] == "S-1"


def _returns_in_create_account():
    """All `return` statements directly in create_account (not inside
    nested defs/lambdas), via AST."""
    import ast

    root = Path(__file__).resolve().parents[1] / "gmail_farm" / "browser.py"
    tree = ast.parse(root.read_text(), filename=str(root))
    func = next(n for n in tree.body
                if isinstance(n, ast.FunctionDef)
                and n.name == "create_account")
    returns = []

    def visit(node):
        for child in ast.iter_child_nodes(node):
            if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef,
                                  ast.ClassDef, ast.Lambda)):
                continue
            if isinstance(child, ast.Return):
                returns.append(child)
            visit(child)

    visit(func)
    return returns


def test_create_account_returns_go_through_sp_result():
    """M3: every BrowserResult-valued return in create_account is
    wrapped in _sp_result, so skipvpage_fired is truthful even on
    pre-wall deaths. Allowed unwrapped forms: the delegated
    _create_from_anchor_session call (owns its own result), the
    already-wrapped _result local, and bare returns."""
    import ast

    for ret in _returns_in_create_account():
        value = ret.value
        if value is None:
            continue
        if isinstance(value, ast.Call) and isinstance(value.func, ast.Name):
            assert value.func.id in (
                "_sp_result", "_create_from_anchor_session"), (
                "unwrapped call return at line %s: %s"
                % (ret.lineno, value.func.id))
        elif isinstance(value, ast.Name):
            assert value.id == "_result", (
                "unwrapped name return at line %s: %s"
                % (ret.lineno, value.id))
        else:
            raise AssertionError(
                "unwrapped return at line %s: %s"
                % (ret.lineno, ast.dump(value)[:120]))
