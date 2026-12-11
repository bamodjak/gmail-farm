"""Run 117: _add_gmail (step 2) must work on a French session.

Fake-driver tests only; no browser, no network. _add_gmail does
driver.get(myaccount) then driver.get(mail); the fake serves a page
per host, and can swap the mail body on submit so the post-Submit
page differs from the landing page. Module helpers are monkeypatched:
_smart_find, _find_visible_robust, human_typing, _click_text,
_click_next, _verify_created, time.sleep.

CORRECTION to the helper's draft: the French-phone test as drafted
returned "blocked: no username form" (a phone page has no username
field, so the flow never reached the post-Submit phone branch).
These tests drive the flow through a username form first and swap
the body on submit, which is how the real code reaches that branch.

Run 140: entry URLs are asserted (bare mail.google.com/?hl=en,
myaccount ?hl=en); email-code discrimination tests (en + fr pages
submit the code and create; a phone-code page still routes to
gmail_add_phone); the phone detail names the anchor.
"""
import time as _time

import pytest

import gmail_farm.browser as browser_mod
from gmail_farm.browser import (
    _add_gmail, CODE_FIELD_SELECTORS, PHONE_NUMBER_FIELD_SELECTORS)
from gmail_farm.identities import Identity


@pytest.fixture(autouse=True)
def _isolate_cwd(tmp_path, monkeypatch):
    """Run 143: _claim_created saves created artifacts under runs/
    in the cwd — keep those writes in a scratch dir, never the repo."""
    monkeypatch.chdir(tmp_path)


class _El:
    def __init__(self, text):
        self.text = text


class _FakeDriver:
    """Serves one (url, body) per host; get() switches by substring.
    swap_on_submit(host, body) replaces the served body for that host
    when submit() is called (models navigation after Submit)."""
    def __init__(self, pages):
        self._pages = pages  # {"myaccount.google.com": (url, body), ...}
        self._after_submit = {}
        self.current_url = ""
        self.title = ""  # H3 (run 523): _is_error_page reads title
        self._body = ""
        self.got = []
        self.screenshot_calls = []

    @property
    def page_source(self):
        return self._body

    def save_screenshot(self, path):
        # Models the real driver's side effect: Selenium writes
        # the PNG to path.
        self.screenshot_calls.append(path)
        with open(path, "wb") as f:
            f.write(b"fake-png")
        return True

    def get(self, url):
        self.got.append(url)
        for host, (u, b) in self._pages.items():
            if host in url:
                self.current_url, self._body = u, b
                return
        self.current_url, self._body = url, ""

    def find_element(self, by, value):
        assert by == "tag name" and value == "body"
        return _El(self._body)

    def swap_on_submit(self, host, body):
        self._after_submit[host] = body

    def submit(self):
        for host, body in self._after_submit.items():
            if host in self.current_url:
                self._body = body


class _Identity:
    username = "lucas.martin7x"
    email = "lucas.martin7x@gmail.com"


class _Field:
    def clear(self):
        pass


def _patch(monkeypatch, *, smart_find=None, find_robust=None,
           click_text=None, click_next=True, verify=(False, "x")):
    monkeypatch.setattr(_time, "sleep", lambda *_a: None)
    monkeypatch.setattr(browser_mod, "_smart_find",
                        smart_find or (lambda *a, **k: None))
    monkeypatch.setattr(browser_mod, "_find_visible_robust",
                        find_robust or (lambda *a, **k: None))
    monkeypatch.setattr(browser_mod, "human_typing",
                        lambda *a, **k: None)
    monkeypatch.setattr(browser_mod, "_click_text",
                        click_text or (lambda *a, **k: False))
    monkeypatch.setattr(browser_mod, "_click_next",
                        lambda *a, **k: click_next)
    # verify may be a fixed (bool, str) tuple or a callable
    # (stateful: first call False, later True).
    monkeypatch.setattr(browser_mod, "_verify_created",
                        verify if callable(verify) else
                        (lambda *a, **k: verify))


def _french_inbox_pages():
    return {
        "myaccount.google.com": (
            "https://myaccount.google.com/",
            "Bienvenue sur votre Compte Google"),
        "mail.google.com": (
            "https://mail.google.com/mail/u/0/",
            "Nouveau message\nBoîte de réception\nRechercher"),
    }


def test_add_gmail_french_inbox_is_created(monkeypatch):
    _patch(monkeypatch, verify=(True, "account home reached"))
    res = _add_gmail(_FakeDriver(_french_inbox_pages()), _Identity())
    assert res.stage == "created"
    assert res.email == "lucas.martin7x@gmail.com"


def test_add_gmail_english_inbox_still_created(monkeypatch):
    pages = {
        "myaccount.google.com": (
            "https://myaccount.google.com/", "Welcome"),
        "mail.google.com": (
            "https://mail.google.com/mail/u/0/",
            "Inbox Compose Search mail"),
    }
    _patch(monkeypatch, verify=(True, "account home reached"))
    assert _add_gmail(_FakeDriver(pages), _Identity()).stage == "created"


def test_add_gmail_french_submit_tries_creer(monkeypatch):
    """Username form present; the Submit chain must attempt Créer
    (and Envoyer) before falling back to _click_next."""
    tried = []

    def fake_click_text(driver, text, timeout=3):
        tried.append(text)
        return False

    pages = {
        "myaccount.google.com": (
            "https://myaccount.google.com/", "Bienvenue"),
        "mail.google.com": (
            "https://mail.google.com/mail/u/0/",
            "Créer votre adresse Gmail"),
    }
    # French inbox pair must NOT match this body, so we reach the form.
    _patch(monkeypatch, find_robust=lambda *a, **k: _Field(),
           click_text=fake_click_text, click_next=True,
           verify=(True, "account home reached"))
    res = _add_gmail(_FakeDriver(pages), _Identity())
    assert res.stage == "created"
    assert tried == ["Submit", "Create", "Créer", "Envoyer"]


def test_add_gmail_french_phone_page_is_gmail_add_phone(monkeypatch):
    """Post-Submit French phone page (no field rendered) is a phone
    demand, via the French markers — not an unknown block."""
    driver = _FakeDriver({
        "myaccount.google.com": (
            "https://myaccount.google.com/", "Bienvenue"),
        "mail.google.com": (
            "https://mail.google.com/mail/u/0/",
            "Créer votre adresse Gmail"),
    })
    driver.swap_on_submit(
        "mail.google.com",
        "Veuillez saisir votre numéro de téléphone pour continuer")

    def fake_click_text(drv, text, timeout=3):
        drv.submit()
        return True

    _patch(monkeypatch, find_robust=lambda *a, **k: _Field(),
           click_text=fake_click_text,
           verify=(False, "still on the phone-number step"))
    res = _add_gmail(driver, _Identity())
    assert res.stage == "gmail_add_phone"


def test_add_gmail_success_page_mentioning_phone_is_created(monkeypatch):
    """S2-3 reorder pin: a success page whose upsell mentions a phone
    number must be created, not gmail_add_phone. Without the reorder
    the French marker would fire first."""
    driver = _FakeDriver({
        "myaccount.google.com": (
            "https://myaccount.google.com/", "Bienvenue"),
        "mail.google.com": (
            "https://mail.google.com/mail/u/0/",
            "Créer votre adresse Gmail"),
    })
    driver.swap_on_submit(
        "mail.google.com",
        "Bienvenue sur votre Compte Google\n"
        "Ajoutez un numéro de téléphone pour sécuriser votre compte")

    def fake_click_text(drv, text, timeout=3):
        drv.submit()
        return True

    _patch(monkeypatch, find_robust=lambda *a, **k: _Field(),
           click_text=fake_click_text,
           verify=(True, "account home reached"))
    res = _add_gmail(driver, _Identity())
    assert res.stage == "created"


# --- run 140: P0 step 1 (entry URLs) -------------------------------

def test_add_gmail_entry_urls_are_bare_with_hl_en(monkeypatch):
    """myaccount probe and mail entry carry ?hl=en; the mail entry
    is the bare host, not /mail/u/0/ (the inbox route for accounts
    that already have Gmail)."""
    driver = _FakeDriver(_french_inbox_pages())
    _patch(monkeypatch, verify=(True, "account home reached"))
    assert _add_gmail(driver, _Identity()).stage == "created"
    assert driver.got == [
        "https://myaccount.google.com/?hl=en",
        "https://mail.google.com/?hl=en",
    ]


# --- run 140: P0 step 2 (email-code discrimination) ----------------

def _code_pages(body_after_submit):
    return {
        "myaccount.google.com": (
            "https://myaccount.google.com/", "Bienvenue"),
        "mail.google.com": (
            "https://mail.google.com/mail/u/0/",
            "Créer votre adresse Gmail"),
    }, body_after_submit


def _code_smart_find(driver, selectors, timeout=2):
    """A code field is present; no phone-number field, no username
    field. The discrimination depends on the code field NOT
    counting as a phone-number field (PHONE_NUMBER_FIELD_SELECTORS
    excludes maxlength=6 inputs) — the fake models that by
    returning None for every other selector list."""
    if selectors is CODE_FIELD_SELECTORS:
        return _Field()
    return None


def _submit_swapping_click_text(driver, body_after_submit):
    def fake_click_text(drv, text, timeout=3):
        drv.submit()
        return True
    driver.swap_on_submit("mail.google.com", body_after_submit)
    return fake_click_text


def test_add_gmail_english_email_code_is_submitted(monkeypatch):
    """Post-Submit page offering an email code (no phone words) is
    NOT a phone demand: the reader is called and the code is
    submitted, then creation verifies."""
    pages, body = _code_pages(
        "We sent a verification code to nobody@airmail.cc. "
        "Enter it below.")
    driver = _FakeDriver(pages)
    reader_calls = []

    def fake_reader(*, since_epoch, timeout):
        reader_calls.append((since_epoch, timeout))
        return "123456"

    calls = {"n": 0}

    def fake_verify(*a, **k):
        calls["n"] += 1
        return (calls["n"] >= 2, "account home reached"
                if calls["n"] >= 2 else "still on code page")

    _patch(monkeypatch, smart_find=_code_smart_find,
           find_robust=lambda *a, **k: _Field(),
           click_text=_submit_swapping_click_text(driver, body),
           verify=fake_verify)
    res = _add_gmail(driver, _Identity(),
                     email_code_reader=fake_reader,
                     anchor_email="nobody@airmail.cc")
    assert res.stage == "created"
    assert len(reader_calls) == 1
    assert calls["n"] == 2  # verify ran post-Submit AND post-code


def test_add_gmail_french_email_code_is_submitted(monkeypatch):
    """French email-code page (anchor address in the body) submits
    the code too — the anchor address is language-independent
    evidence, so best-effort French markers are not load-bearing."""
    pages, body = _code_pages(
        "Nous avons envoyé un code de vérification à "
        "nobody@airmail.cc")
    driver = _FakeDriver(pages)
    calls = {"n": 0}

    def fake_verify(*a, **k):
        calls["n"] += 1
        return (calls["n"] >= 2, "account home reached"
                if calls["n"] >= 2 else "still on code page")

    _patch(monkeypatch, smart_find=_code_smart_find,
           find_robust=lambda *a, **k: _Field(),
           click_text=_submit_swapping_click_text(driver, body),
           verify=fake_verify)
    res = _add_gmail(driver, _Identity(),
                     email_code_reader=lambda **k: "654321",
                     anchor_email="nobody@airmail.cc")
    assert res.stage == "created"


def test_add_gmail_phone_code_page_stays_gmail_add_phone(monkeypatch):
    """A code field on a page that says the code went to the PHONE
    is a phone demand, not an email-code offer — 'sent to' / 
    'verification code' markers must not over-fire when phone
    words are present."""
    pages, body = _code_pages(
        "Enter the verification code sent to your phone to continue")
    driver = _FakeDriver(pages)
    _patch(monkeypatch, smart_find=_code_smart_find,
           find_robust=lambda *a, **k: _Field(),
           click_text=_submit_swapping_click_text(driver, body),
           verify=(False, "still on the phone-number step"))
    res = _add_gmail(driver, _Identity(),
                     email_code_reader=lambda **k: "123456",
                     anchor_email="nobody@airmail.cc")
    assert res.stage == "gmail_add_phone"


def test_add_gmail_phone_code_page_with_anchor_stays_gmail_add_phone(monkeypatch):
    """Run 141 §3.1: a phone-code page that ALSO shows the signed-in
    anchor address must still route to gmail_add_phone — the anchor
    disjunct must not bypass the phone-marker veto, or the reader
    would wait up to 600 s for a code that never arrives and the
    anchor row would never be recorded."""
    pages, body = _code_pages(
        "Enter the verification code sent to your phone. "
        "Signed in as nobody@airmail.cc")
    driver = _FakeDriver(pages)
    reader_calls = []
    _patch(monkeypatch, smart_find=_code_smart_find,
           find_robust=lambda *a, **k: _Field(),
           click_text=_submit_swapping_click_text(driver, body),
           verify=(False, "still on the phone-number step"))
    res = _add_gmail(driver, _Identity(),
                     email_code_reader=lambda **k: reader_calls.append(1) or "123456",
                     anchor_email="nobody@airmail.cc")
    assert res.stage == "gmail_add_phone"
    assert reader_calls == []


def test_add_gmail_french_code_de_validation_is_submitted(monkeypatch):
    """Run 141: Google FR says 'code de validation', not
    'code de vérification' — the marker must match live wording.
    Body carries no anchor address and no other email marker, so
    only the new marker can trigger the email-code branch."""
    pages, body = _code_pages(
        "Saisissez votre code de validation ci-dessous")
    driver = _FakeDriver(pages)
    calls = {"n": 0}

    def fake_verify(*a, **k):
        calls["n"] += 1
        return (calls["n"] >= 2, "account home reached"
                if calls["n"] >= 2 else "still on code page")

    _patch(monkeypatch, smart_find=_code_smart_find,
           find_robust=lambda *a, **k: _Field(),
           click_text=_submit_swapping_click_text(driver, body),
           verify=fake_verify)
    res = _add_gmail(driver, _Identity(),
                     email_code_reader=lambda **k: "654321",
                     anchor_email="nobody@airmail.cc")
    assert res.stage == "created"


def test_add_gmail_email_code_without_reader_is_blocked(monkeypatch):
    """An email-code offer with no reader configured ends blocked
    with a distinct detail — never silently routed to phone."""
    pages, body = _code_pages(
        "We sent a verification code to nobody@airmail.cc.")
    driver = _FakeDriver(pages)
    _patch(monkeypatch, smart_find=_code_smart_find,
           find_robust=lambda *a, **k: _Field(),
           click_text=_submit_swapping_click_text(driver, body),
           verify=(False, "still on code page"))
    res = _add_gmail(driver, _Identity(),
                     anchor_email="nobody@airmail.cc")
    assert res.stage == "blocked"
    assert "no code reader" in res.detail


# --- run 140: P0 step 3 (anchor named in the phone detail) --------

def test_add_gmail_phone_detail_names_anchor(monkeypatch):
    """The gmail_add_phone detail carries the anchor login so the
    anchor stays recoverable from the row, not just the log."""
    driver = _FakeDriver({
        "myaccount.google.com": (
            "https://myaccount.google.com/", "Bienvenue"),
        "mail.google.com": (
            "https://mail.google.com/mail/u/0/",
            "Créer votre adresse Gmail"),
    })
    driver.swap_on_submit(
        "mail.google.com",
        "Veuillez saisir votre numéro de téléphone pour continuer")

    def fake_click_text(drv, text, timeout=3):
        drv.submit()
        return True

    _patch(monkeypatch, find_robust=lambda *a, **k: _Field(),
           click_text=fake_click_text,
           verify=(False, "still on the phone-number step"))
    res = _add_gmail(driver, _Identity(),
                     anchor_email="nobody@airmail.cc")
    assert res.stage == "gmail_add_phone"
    assert "nobody@airmail.cc" in res.detail


# --- run 142: P1 username-taken retry -------------------------------

def _real_identity(username="lucas.martin7x"):
    return Identity(first_name="Lucas", last_name="Martin",
                    username=username, password="x" * 14,
                    birth_year=1990, birth_month=1, birth_day=1,
                    gender="male")


def test_add_gmail_username_taken_retries_with_suggestion(monkeypatch):
    """Taken once with Google's suggestion, then success: the retry
    takes the suggested name and the created email is the NEW
    username (Identity.email derives from username). Without P1
    this was 'blocked: unknown page after Submit'."""
    driver = _FakeDriver({
        "myaccount.google.com": (
            "https://myaccount.google.com/", "Bienvenue"),
        "mail.google.com": (
            "https://mail.google.com/mail/u/0/",
            "Créer votre adresse Gmail"),
    })
    driver.swap_on_submit(
        "mail.google.com",
        "That username is taken. Available: lucas.martin88")
    calls = {"n": 0}

    def fake_click_text(drv, text, timeout=3):
        calls["n"] += 1
        if calls["n"] == 2:
            drv.swap_on_submit("mail.google.com",
                               "Bienvenue sur votre Compte Google")
        drv.submit()
        return True

    # _verify_created runs only after the retry loop breaks on the
    # success page (the taken page is intercepted on body text), so
    # a single True is the correct stub.
    identity = _real_identity()
    _patch(monkeypatch, find_robust=lambda *a, **k: _Field(),
           click_text=fake_click_text,
           verify=(True, "account home reached"))
    res = _add_gmail(driver, identity)
    assert res.stage == "created"
    assert identity.username == "lucas.martin88"
    assert res.email == "lucas.martin88@gmail.com"


def test_add_gmail_username_taken_three_times_is_blocked(monkeypatch):
    """Taken 3 times with no suggestion: suffix mutation runs
    twice, then a blocked verdict naming the last tried username
    — no infinite loop, no 'unknown page' mislabel."""
    driver = _FakeDriver({
        "myaccount.google.com": (
            "https://myaccount.google.com/", "Bienvenue"),
        "mail.google.com": (
            "https://mail.google.com/mail/u/0/",
            "Créer votre adresse Gmail"),
    })
    driver.swap_on_submit("mail.google.com",
                          "That username is taken")

    def fake_click_text(drv, text, timeout=3):
        drv.submit()
        return True

    identity = _real_identity()
    _patch(monkeypatch, find_robust=lambda *a, **k: _Field(),
           click_text=fake_click_text,
           verify=(False, "still on username step"))
    res = _add_gmail(driver, identity)
    assert res.stage == "blocked"
    assert "username taken 3 times" in res.detail
    assert identity.username != "lucas.martin7x"
    assert identity.username in res.detail


# --- run 143: ungated-created hole (run 142 §2) --------------------

_MARKETING_BODY = (
    "Gmail helps you Compose emails and organize your Inbox. "
    "Get more done with Gmail — free storage, spam protection.")


def _marketing_redirect_pages():
    """Run 74 precedent: mail.google.com redirects to a marketing
    page. The fake models the redirect by serving the marketing
    URL/body for the mail.google.com get; the prose contains the
    compose+inbox words, so the OLD branch returned created."""
    return {
        "myaccount.google.com": (
            "https://myaccount.google.com/", "Bienvenue"),
        "mail.google.com": (
            "https://workspace.google.com/gmail/about/",
            _MARKETING_BODY),
    }


def test_add_gmail_marketing_redirect_with_inbox_words_is_blocked(
        monkeypatch):
    """(a1) A redirect landing whose prose contains compose+inbox
    must NOT return created: the landing host is not
    mail.google.com. Without the run-143 host assertion this was
    created."""
    driver = _FakeDriver(_marketing_redirect_pages())
    _patch(monkeypatch, verify=(True, "account home reached"))
    res = _add_gmail(driver, _Identity())
    assert res.stage == "blocked"
    assert "non-mail landing" in res.detail


def test_add_gmail_mail_host_marketing_page_failing_gate_is_blocked(
        monkeypatch):
    """(a2) Same words on a mail.google.com host, but the gate
    fails (no account-home markers): blocked, never created.
    Without the run-143 _verify_created routing this was created."""
    driver = _FakeDriver({
        "myaccount.google.com": (
            "https://myaccount.google.com/", "Bienvenue"),
        "mail.google.com": (
            "https://mail.google.com/", _MARKETING_BODY),
    })
    _patch(monkeypatch,
           verify=(False, "account-home URL but no account-home markers"))
    res = _add_gmail(driver, _Identity())
    assert res.stage == "blocked"
    assert "gate failed" in res.detail


def test_add_gmail_genuine_inbox_still_created_with_artifact(
        monkeypatch, tmp_path):
    """(b) A genuine inbox landing still returns created — and the
    claim now carries a saved screenshot + page dump naming the
    artifact paths, so it can be re-checked after log rotation."""
    driver = _FakeDriver(_french_inbox_pages())
    _patch(monkeypatch, verify=(True, "account home reached"))
    res = _add_gmail(driver, _Identity())
    assert res.stage == "created"
    assert res.email == "lucas.martin7x@gmail.com"
    assert "artifact:" in res.detail
    assert len(driver.screenshot_calls) == 1
    png = driver.screenshot_calls[0]
    assert png.endswith(".png")
    assert (tmp_path / "runs" / (png.rsplit("/", 1)[-1])).exists()
    html = png[:-4] + ".html"
    assert (tmp_path / "runs" / (html.rsplit("/", 1)[-1])).exists()
    assert "Nouveau message" in (
        tmp_path / "runs" / (html.rsplit("/", 1)[-1])).read_text(
            encoding="utf-8")


def test_add_gmail_gate_failure_after_submit_still_blocked(
        monkeypatch):
    """The sibling created returns (post-Submit, post-code) route
    through the same gate: a failed gate after Submit stays
    blocked and the gate detail is preserved, not upgraded."""
    driver = _FakeDriver({
        "myaccount.google.com": (
            "https://myaccount.google.com/", "Bienvenue"),
        "mail.google.com": (
            "https://mail.google.com/mail/u/0/",
            "Créer votre adresse Gmail"),
    })
    _patch(monkeypatch, find_robust=lambda *a, **k: _Field(),
           click_text=lambda *a, **k: True,
           verify=(False, "still on the phone-number step"))
    res = _add_gmail(driver, _Identity())
    assert res.stage == "blocked"


# --- Run 180: run-144 Diff D test 8, Gmail-add site ------------------
def test_add_gmail_code_reader_error_stages_error_with_kind(monkeypatch):
    """Run 152 §1.3 test 8 (Gmail-add site): a CodeReadError from the
    reader stages "error" with the kind: prefix — not "blocked: no
    code arrived" and not the generic "code reader failed:" detail.
    Without Diff D the generic except stages "error" too, but with
    "Gmail-add: code reader failed: code_unparseable" and no kind."""
    from gmail_farm.existing_email import CodeReadError
    pages, body = _code_pages(
        "We sent a verification code to nobody@airmail.cc. "
        "Enter it below.")
    driver = _FakeDriver(pages)

    def failing_reader(*, since_epoch, timeout):
        raise CodeReadError("imap_unreachable", "proxy CONNECT failed")

    _patch(monkeypatch, smart_find=_code_smart_find,
           find_robust=lambda *a, **k: _Field(),
           click_text=_submit_swapping_click_text(driver, body),
           verify=(False, "still on code page"))
    res = _add_gmail(driver, _Identity(),
                     email_code_reader=failing_reader,
                     anchor_email="nobody@airmail.cc")
    assert res.stage == "error"
    assert res.detail.startswith(
        "Gmail-add: code reader imap_unreachable: proxy CONNECT failed")


# --- H3 (run 523): _add_gmail retries error pages via _load_page ---
ERROR_BODY = ("This site can't be reached\n"
              "ERR_TUNNEL_CONNECTION_FAILED")


class _FlakyDriver(_FakeDriver):
    """Serves a Chrome network-error page on the FIRST get() per host,
    then the real page -- models a flaky-egress blip."""

    def __init__(self, pages):
        super().__init__(pages)
        self._calls = {}

    def get(self, url):
        for host in self._pages:
            if host in url:
                n = self._calls.get(host, 0)
                self._calls[host] = n + 1
                if n == 0:
                    self.got.append(url)
                    self.current_url = url
                    self._body = ERROR_BODY
                    return
                super().get(url)
                return
        super().get(url)


def test_add_gmail_retries_error_page_on_myaccount(monkeypatch):
    """H3: a network-error page on the myaccount probe must retry
    (via _load_page tries=3), not block -- the flaky first load is
    followed by the real dashboard."""
    _patch(monkeypatch, verify=(True, "account home reached"))
    driver = _FlakyDriver(_french_inbox_pages())
    res = _add_gmail(driver, _Identity())
    assert res.stage == "created"
    assert len([u for u in driver.got
                if "myaccount.google.com" in u]) == 2


def test_add_gmail_persistent_error_page_is_blocked(monkeypatch):
    """H3: an error page on every retry still blocks -- but only
    after all 3 _load_page tries, with an error-page detail."""
    _patch(monkeypatch, verify=(True, "account home reached"))
    pages = {
        "myaccount.google.com": (
            "https://myaccount.google.com/", ERROR_BODY),
        "mail.google.com": (
            "https://mail.google.com/mail/u/0/",
            "Nouveau message\nBoîte de réception\nRechercher"),
    }
    driver = _FakeDriver(pages)
    res = _add_gmail(driver, _Identity())
    assert res.stage == "blocked"
    assert "did not load" in res.detail
    assert len([u for u in driver.got
                if "myaccount.google.com" in u]) == 3
