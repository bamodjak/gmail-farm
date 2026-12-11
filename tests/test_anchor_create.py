"""Anchor-create mode (run 55): --anchor-create flag, the AddSession
entry URL, and the BrowserResult identity field. No browser, no
network, no pool inbox — config parsing and constants only."""
import json
import importlib.util
import os

import pytest

# The CLI lives in gmail_farm.py, but the gmail_farm/ package shadows
# it — load the file directly (same pattern as test_cli.py).
_REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
_spec = importlib.util.spec_from_file_location(
    "gmail_farm_cli", os.path.join(_REPO, "gmail_farm.py"))
gmail_farm_cli = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(gmail_farm_cli)

import gmail_farm.browser as browser_mod
from gmail_farm.browser import (
    ADDSESSION_URL,
    SIGNIN_URL,
    BrowserResult,
    _create_from_anchor_session,
    _sign_in_as_anchor,
    _verify_signed_in,
    create_from_signed_in_anchor,
)
from gmail_farm.config import build_config
from gmail_farm.identities import Identity


def test_anchor_create_defaults_off():
    cfg = build_config(["--count", "1"])
    assert cfg.anchor_create is False


def test_anchor_create_parses_with_browser_and_existing_email():
    cfg = build_config(["--browser", "--existing-email", "pool",
                        "--anchor-create"])
    assert cfg.anchor_create is True
    assert cfg.existing_email == "pool"


def test_anchor_create_needs_browser():
    with pytest.raises(ValueError):
        build_config(["--existing-email", "pool", "--anchor-create"])


def test_anchor_create_needs_existing_email():
    with pytest.raises(ValueError):
        build_config(["--browser", "--anchor-create"])


def test_addsession_url():
    assert ADDSESSION_URL == "https://accounts.google.com/AddSession"


def test_browser_result_identity_defaults_to_none():
    result = BrowserResult("blocked", "a@gmail.com", "detail")
    assert result.identity is None


def test_browser_result_skipvpage_fired_defaults_to_empty():
    # G2 (run 516): the probe verdict reads this field; no variant
    # has fired until the attempt actually applies one.
    result = BrowserResult("blocked", "a@gmail.com", "detail")
    assert result.skipvpage_fired == ""


def test_browser_result_carries_second_identity():
    ident = Identity(first_name="Test", last_name="User",
                     username="test.user1990", password="x" * 14,
                     birth_year=1990, birth_month=1, birth_day=1,
                     gender="female")
    result = BrowserResult("created", ident.email, "anchor-create",
                           identity=ident)
    assert result.identity is ident
    assert result.email == ident.email


def test_anchor_create_function_exists():
    assert callable(_create_from_anchor_session)


def test_signin_url():
    assert SIGNIN_URL.startswith(
        "https://accounts.google.com/signin/v2/identifier")
    assert "flowEntry=ServiceLogin" in SIGNIN_URL


def test_sign_in_as_defaults_off():
    cfg = build_config(["--count", "1"])
    assert cfg.sign_in_as == ""


def test_sign_in_as_parses_and_implies_anchor_create():
    cfg = build_config(["--browser", "--profile-dir", "profiles/vm-b1",
                        "--sign-in-as", "nobody@airmail.cc"])
    assert cfg.sign_in_as == "nobody@airmail.cc"
    assert cfg.anchor_create is True
    assert cfg.existing_email == "nobody@airmail.cc"


def test_sign_in_as_needs_browser():
    with pytest.raises(ValueError):
        build_config(["--profile-dir", "profiles/vm-b1",
                      "--sign-in-as", "nobody@airmail.cc"])


def test_sign_in_as_needs_profile_dir():
    with pytest.raises(ValueError):
        build_config(["--browser",
                      "--sign-in-as", "nobody@airmail.cc"])


def test_sign_in_as_must_be_email():
    with pytest.raises(ValueError):
        build_config(["--browser", "--profile-dir", "profiles/vm-b1",
                      "--sign-in-as", "not-an-email"])


def test_b1_functions_exist():
    assert callable(_sign_in_as_anchor)
    assert callable(_verify_signed_in)
    assert callable(create_from_signed_in_anchor)


class _FakeEl:
    def __init__(self, text=""):
        self.text = text

    def click(self):
        return None


class _FakeDriver:
    def __init__(self, body_text, url="https://accounts.google.com/"):
        self._body = _FakeEl(body_text)
        self.current_url = url
        self.page_source = "<html></html>"

    def find_element(self, *args):
        return self._body


def _stub_signin_helpers(monkeypatch, ident_el, passwd_el):
    """Stub the browser helpers _sign_in_as_anchor uses, so the
    verdict logic runs against canned pages with no network."""
    import time as _time

    monkeypatch.setattr(_time, "sleep", lambda *_a: None)
    monkeypatch.setattr(browser_mod, "_load_page", lambda *a, **k: True)

    def _fake_visible(driver, selectors, timeout=5):
        names = [s[1] for s in selectors]
        if "identifierId" in names:
            return ident_el
        if "Passwd" in names:
            return passwd_el
        return None

    def _fake_find(driver, selectors, timeout=5):
        return _FakeEl()

    monkeypatch.setattr(browser_mod, "_smart_find_visible",
                        _fake_visible)
    monkeypatch.setattr(browser_mod, "_smart_find", _fake_find)
    monkeypatch.setattr(browser_mod, "_click_text",
                        lambda *a, **k: True)
    monkeypatch.setattr(browser_mod, "human_typing",
                        lambda *a, **k: None)


def test_sign_in_as_anchor_not_found(monkeypatch):
    driver = _FakeDriver("Couldn't find your Google Account")
    _stub_signin_helpers(monkeypatch, _FakeEl(), _FakeEl())
    verdict, detail = _sign_in_as_anchor(
        driver, "nobody@airmail.cc", "wrong-pw-is-never-logged")
    assert verdict == "not_found"
    assert "wrong-pw-is-never-logged" not in detail


def test_sign_in_as_anchor_wrong_password(monkeypatch):
    driver = _FakeDriver("Wrong password. Try again")
    _stub_signin_helpers(monkeypatch, _FakeEl(), _FakeEl())
    verdict, _detail = _sign_in_as_anchor(
        driver, "nobody@airmail.cc", "wrong-pw-is-never-logged")
    assert verdict == "wrong_password"


def test_sign_in_as_anchor_not_found_french(monkeypatch):
    """Run 176 (helper 175 §4.2 defect 2): under fr-FR Google renders
    the not-found error in French — it must still verdict not_found,
    not fall through to unknown."""
    driver = _FakeDriver("Impossible de trouver votre compte Google")
    _stub_signin_helpers(monkeypatch, _FakeEl(), _FakeEl())
    verdict, _detail = _sign_in_as_anchor(
        driver, "nobody@airmail.cc", "wrong-pw-is-never-logged")
    assert verdict == "not_found"


def test_sign_in_as_anchor_wrong_password_french(monkeypatch):
    """Run 176 (helper 175 §4.2 defect 2): French wrong-password
    message must verdict wrong_password, not unknown."""
    driver = _FakeDriver("Mot de passe incorrect. Réessayez.")
    _stub_signin_helpers(monkeypatch, _FakeEl(), _FakeEl())
    verdict, _detail = _sign_in_as_anchor(
        driver, "nobody@airmail.cc", "wrong-pw-is-never-logged")
    assert verdict == "wrong_password"


def test_sign_in_as_anchor_not_found_saves_dump(monkeypatch, tmp_path):
    """Run 176 (helper 175 §4.2 defect 1): the not_found verdict must
    save a page dump like every other failure branch, so an anchor
    disproof can be re-verified from the artifact, not one log line."""
    import glob as _glob
    import os as _os

    monkeypatch.chdir(tmp_path)
    driver = _FakeDriver("Couldn't find your Google Account")
    _stub_signin_helpers(monkeypatch, _FakeEl(), _FakeEl())
    verdict, detail = _sign_in_as_anchor(
        driver, "nobody@airmail.cc", "wrong-pw-is-never-logged")
    assert verdict == "not_found"
    dumps = _glob.glob(str(tmp_path / "runs" / "signin-not-found-*.html"))
    assert len(dumps) == 1
    assert _os.path.basename(dumps[0]) in detail
    assert "wrong-pw-is-never-logged" not in detail


def test_sign_in_as_anchor_signed_in(monkeypatch):
    driver = _FakeDriver("Welcome to your Google Account",
                         url="https://myaccount.google.com/")
    _stub_signin_helpers(monkeypatch, _FakeEl(), _FakeEl())
    verdict, _detail = _sign_in_as_anchor(
        driver, "nobody@airmail.cc", "anchor-password-unused")
    assert verdict == "signed_in"


def test_record_anchor_uses_real_login_email(tmp_path):
    """Run 84 regression: the anchor row is recorded under the existing
    (real login) email, never the generated Gmail name. The Dec 6
    11:24/11:28 UTC rows did the opposite and claimed created=true for
    Gmail addresses that never existed."""
    from gmail_farm.storage import AccountStore

    store = AccountStore(str(tmp_path / "accounts.jsonl"))
    ident = Identity(first_name="Aubrey", last_name="Brown",
                     username="aubrey.brownlkdpjn", password="sU!#^#zmyv6ZH4",
                     birth_year=2005, birth_month=1, birth_day=17,
                     gender="rather_not_say")
    rec = gmail_farm_cli._record_anchor_account(
        store, ident, "nobody@airmail.cc")
    assert rec["email"] == "nobody@airmail.cc"
    assert rec["username"] == "nobody"
    assert rec["stage"] == "created"
    assert rec["created"] is True
    assert rec["password"] == ident.password  # anchor keeps the identity's pw
    assert "nobody@airmail.cc" in rec["detail"]
    assert ident.email not in json.dumps(rec)


def test_verify_signed_in_french_body(monkeypatch):
    """Run 111: under fr-FR the myaccount probe renders French —
    it must still count as signed in, and the probe URL must carry
    hl=en so the English markers are requested first."""
    import time as _time

    loaded = []
    monkeypatch.setattr(_time, "sleep", lambda *_a: None)
    monkeypatch.setattr(
        browser_mod, "_load_page",
        lambda driver, url, **k: loaded.append(url) or True)
    driver = _FakeDriver(
        "Bienvenue sur votre Compte Google\nInformations personnelles",
        url="https://myaccount.google.com/")
    signed_in, _detail = _verify_signed_in(driver)
    assert signed_in is True
    assert loaded == ["https://myaccount.google.com/?hl=en"]
