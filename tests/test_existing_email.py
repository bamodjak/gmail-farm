"""Tests for the two-step existing-email module (offline only).

No network, no browser, no pool file touched: the IMAP reader is
tested through extract/looks_like on raw bytes, and pool helpers
through a temp pool file.
"""

import json

import pytest

from gmail_farm.existing_email import (
    CockLiCodeReader,
    CodeReadError,
    extract_google_code,
    looks_like_google_verification,
    lookup_password,
    mark_pool_inbox,
    pop_pool_inbox,
    release_pool_inbox,
)

GOOGLE_MAIL = b"""From: Google <no-reply@accounts.google.com>\r
Subject: Verify your email address\r
Message-ID: <838007.123456@accounts.google.com>\r
Content-Type: text/plain; charset="utf-8"\r
\r
Hi,\r
Your verification code is G-482910.\r
Enter it to verify your email address.\r
"""

GOOGLE_MAIL_LABELLED = b"""From: no-reply@accounts.google.com\r
Subject: Verify your email address\r
Content-Type: text/html; charset="utf-8"\r
\r
<html><body><p>Your verification code is <b>135792</b>.</p></body></html>\r
"""

META_MAIL = b"""From: security@account.meta.com\r
Subject: Confirm your email for your new Meta account\r
Content-Type: text/plain; charset="utf-8"\r
\r
Confirmation code 121641\r
"""


def test_extract_prefers_g_code_over_header_digits():
    # Message-ID header holds 838007 / 123456 — the code must come
    # from the body (G-482910), never from a header artifact.
    assert extract_google_code(GOOGLE_MAIL) == "482910"


def test_extract_labelled_code_from_html():
    assert extract_google_code(GOOGLE_MAIL_LABELLED) == "135792"


def test_extract_none_without_code():
    assert extract_google_code(
        b"From: a@b.com\r\nSubject: hi\r\n\r\nno digits here\r\n") is None


def test_looks_like_google_verification():
    assert looks_like_google_verification(GOOGLE_MAIL) is True
    assert looks_like_google_verification(GOOGLE_MAIL_LABELLED) is True
    assert looks_like_google_verification(META_MAIL) is False


def test_lookup_password(tmp_path):
    pool = tmp_path / "pool.json"
    pool.write_text(json.dumps([
        {"email": "a@airmail.cc", "password": "pw-a", "used": True},
        {"email": "b@airmail.cc", "password": "pw-b", "used": False},
    ]))
    assert lookup_password(str(pool), "b@airmail.cc") == "pw-b"
    assert lookup_password(str(pool), "nope@airmail.cc") is None
    assert lookup_password(str(tmp_path / "missing.json"),
                           "a@airmail.cc") is None


def test_pop_pool_inbox_skips_google_spent(tmp_path):
    pool = tmp_path / "pool.json"
    pool.write_text(json.dumps([
        {"email": "a@airmail.cc", "password": "pw-a", "used": True,
         "google_account": "2026-12-04T00:00:00Z"},
        {"email": "b@airmail.cc", "password": "pw-b", "used": True},
    ]))
    email, password = pop_pool_inbox(str(pool))
    assert (email, password) == ("b@airmail.cc", "pw-b")
    saved = json.loads(pool.read_text())
    assert saved[1].get("google_account")
    # Second pop: exhausted.
    with pytest.raises(RuntimeError, match="pool exhausted"):
        pop_pool_inbox(str(pool))


def test_pop_pool_inbox_skips_malformed_entry(tmp_path):
    # M5: a malformed entry (missing password) is skipped and logged,
    # not fatal -- a later usable entry still pops.
    pool = tmp_path / "pool.json"
    pool.write_text(json.dumps([
        {"email": "a@airmail.cc"},
        {"email": "b@airmail.cc", "password": "pw-b", "used": True},
    ]))
    email, password = pop_pool_inbox(str(pool))
    assert (email, password) == ("b@airmail.cc", "pw-b")
    saved = json.loads(pool.read_text())
    assert "google_account" not in saved[0]  # malformed: untouched
    assert saved[1].get("google_account")


def test_pop_pool_inbox_only_malformed_is_exhausted(tmp_path):
    # M5: a pool of only malformed entries exhausts (nothing usable),
    # and the malformed entry is left unmarked.
    pool = tmp_path / "pool.json"
    pool.write_text(json.dumps([
        {"email": "a@airmail.cc"},
    ]))
    with pytest.raises(RuntimeError, match="pool exhausted"):
        pop_pool_inbox(str(pool))
    saved = json.loads(pool.read_text())
    assert "google_account" not in saved[0]


def test_release_pool_inbox_clears_mark(tmp_path):
    pool = tmp_path / "pool.json"
    pool.write_text(json.dumps([
        {"email": "a@airmail.cc", "password": "pw-a", "used": True,
         "google_account": "2026-12-04T00:00:00Z"},
        {"email": "b@airmail.cc", "password": "pw-b", "used": False,
         "google_account": "2026-12-05T00:00:00Z"},
    ]))
    assert release_pool_inbox(str(pool), "a@airmail.cc") is True
    saved = json.loads(pool.read_text())
    assert "google_account" not in saved[0]
    assert saved[0]["used"] is True  # Muse-farm flag untouched
    assert saved[1].get("google_account")  # other entry untouched
    # Released inbox pops again.
    assert pop_pool_inbox(str(pool))[0] == "a@airmail.cc"


def test_release_pool_inbox_no_mark_or_unknown(tmp_path):
    pool = tmp_path / "pool.json"
    pool.write_text(json.dumps([
        {"email": "a@airmail.cc", "password": "pw-a", "used": False},
    ]))
    assert release_pool_inbox(str(pool), "a@airmail.cc") is False
    assert release_pool_inbox(str(pool), "nope@airmail.cc") is False
    assert release_pool_inbox(str(tmp_path / "missing.json"),
                              "a@airmail.cc") is False
    # File unchanged by the no-op releases.
    assert json.loads(pool.read_text()) == [
        {"email": "a@airmail.cc", "password": "pw-a", "used": False}]


def test_mark_pool_inbox_marks_unmarked(tmp_path):
    # G10 (run 506): explicit-address mode must mark the inbox spent
    # on a created result, so a later `pool` run cannot re-pop it.
    pool = tmp_path / "pool.json"
    pool.write_text(json.dumps([
        {"email": "a@airmail.cc", "password": "pw-a", "used": False},
        {"email": "b@airmail.cc", "password": "pw-b", "used": False},
    ]))
    assert mark_pool_inbox(str(pool), "a@airmail.cc") is True
    saved = json.loads(pool.read_text())
    assert saved[0].get("google_account")  # timestamp set
    assert "google_account" not in saved[1]  # other entry untouched
    assert saved[0]["used"] is False  # Muse-farm flag untouched
    # Marked inbox no longer pops; the next fresh one does.
    assert pop_pool_inbox(str(pool))[0] == "b@airmail.cc"


def test_mark_pool_inbox_already_marked_or_unknown(tmp_path):
    pool = tmp_path / "pool.json"
    pool.write_text(json.dumps([
        {"email": "a@airmail.cc", "password": "pw-a", "used": False,
         "google_account": "2026-12-04T00:00:00Z"},
    ]))
    assert mark_pool_inbox(str(pool), "a@airmail.cc") is False
    assert mark_pool_inbox(str(pool), "nope@airmail.cc") is False
    assert mark_pool_inbox(str(tmp_path / "missing.json"),
                           "a@airmail.cc") is False
    # File unchanged by the no-op marks.
    assert json.loads(pool.read_text()) == [
        {"email": "a@airmail.cc", "password": "pw-a", "used": False,
         "google_account": "2026-12-04T00:00:00Z"}]


def test_reader_holds_credentials():
    reader = CockLiCodeReader("x@airmail.cc", "secret")
    assert reader.address == "x@airmail.cc"
    assert reader.password == "secret"


# --- Run 114: French "use your existing email" (D2) ---

def test_use_existing_email_texts_include_french():
    from gmail_farm.browser import USE_EXISTING_EMAIL_TEXTS

    assert "Utiliser votre adresse e-mail existante" in USE_EXISTING_EMAIL_TEXTS
    assert "Utiliser mon adresse e-mail actuelle" in USE_EXISTING_EMAIL_TEXTS
    assert "Use your existing email" in USE_EXISTING_EMAIL_TEXTS


def test_click_use_existing_email_prefers_href(monkeypatch):
    """The href-based click fires before any text matching, and it
    human-clicks the anchor first (run 39 discipline) with the JS
    click only as fallback."""
    import time as _time

    import gmail_farm.browser as browser_mod
    from gmail_farm.browser import _click_use_existing_email

    monkeypatch.setattr(_time, "sleep", lambda *_a: None)
    calls = []
    clicked = []

    class FakeAnchor:
        pass

    anchor = FakeAnchor()

    class FakeDriver:
        def execute_script(self, script, *args):
            calls.append(script)
            return anchor

    monkeypatch.setattr(browser_mod, "human_click",
                        lambda driver, el: clicked.append(el))
    assert _click_use_existing_email(FakeDriver()) is True
    assert "emailsignup" in calls[0]
    assert clicked == [anchor]
    assert not any("arguments[0].click()" in c for c in calls)


def test_click_use_existing_email_js_fallback(monkeypatch):
    """Human click raising falls back to the JS click on the anchor."""
    import time as _time

    import gmail_farm.browser as browser_mod
    from gmail_farm.browser import _click_use_existing_email

    monkeypatch.setattr(_time, "sleep", lambda *_a: None)
    calls = []

    class FakeAnchor:
        pass

    anchor = FakeAnchor()

    class FakeDriver:
        def execute_script(self, script, *args):
            calls.append(script)
            return anchor

    def _boom(driver, el):
        raise RuntimeError("no mouse")

    monkeypatch.setattr(browser_mod, "human_click", _boom)
    assert _click_use_existing_email(FakeDriver()) is True
    assert "emailsignup" in calls[0]
    assert any("arguments[0].click()" in c for c in calls)


def test_click_use_existing_email_falls_back_to_french_text(monkeypatch):
    """No emailsignup href: the French strings are attempted after
    the English ones."""
    import gmail_farm.browser as browser_mod
    from gmail_farm.browser import _click_use_existing_email

    tried = []

    class FakeDriver:
        def execute_script(self, script):
            return False

    monkeypatch.setattr(
        browser_mod, "_click_text",
        lambda driver, text, timeout=5: tried.append(text) or False)
    assert _click_use_existing_email(FakeDriver()) is False
    assert tried == list(browser_mod.USE_EXISTING_EMAIL_TEXTS)
    assert "Utiliser votre adresse e-mail existante" in tried


def test_skip_phone_selectors_include_french():
    from gmail_farm.browser import SKIP_PHONE_SELECTORS

    joined = " ".join(SKIP_PHONE_SELECTORS)
    assert "Ignorer" in joined
    assert "Pas maintenant" in joined
    # English first: the French variants are fallbacks only.
    assert joined.index("Skip") < joined.index("Ignorer")
    assert joined.index("Not now") < joined.index("Pas maintenant")


# --- Run 178: run-144 Diff B (newest code wins) ---

def _google_code_mail(code, when):
    import email.utils
    date = email.utils.formatdate(when, usegmt=True)
    return (f"From: Google <no-reply@accounts.google.com>\r\n"
            f"Subject: Verify your email address\r\n"
            f"Date: {date}\r\n"
            f"Content-Type: text/plain; charset=\"utf-8\"\r\n\r\n"
            f"Hi,\r\nYour verification code is G-{code}.\r\n").encode()


class _FakeIMAP:
    """Minimal IMAP stub for wait_code (run 464: UID-aware).

    Mails live per folder as (uid, raw) pairs; UIDs are stable while
    sequence numbers shift when a mail is expunged — exactly the
    property wait_code now relies on. ``mails`` is the INBOX list
    (back-compat); ``folders`` overrides with a full folder map
    ({name: [raw, ...]} auto-UIDs from 101, or [(uid, raw), ...]).
    All mail is UNSEEN (BODY.PEEK[] never marks Seen) unless
    ``mark_seen`` is called (F4: another client FETCHed without
    PEEK). ``select`` returns NO for a folder that does not exist."""

    def __init__(self, mails, folders=None):
        if folders is None:
            folders = {"INBOX": list(mails)}
        self._folders = {}
        for name, items in folders.items():
            entries = []
            for i, item in enumerate(items):
                if isinstance(item, tuple):
                    uid, raw = item
                else:
                    uid, raw = 101 + i, item
                entries.append({"uid": uid, "raw": raw, "seen": False})
            self._folders[name] = entries
        self.mails = list(mails)  # back-compat: INBOX raws
        self._selected = None
        self.fetch_specs = []
        self.store_calls = []
        self.select_calls = []
        self.search_criteria = []  # F4: criteria of each uid SEARCH

    def mark_seen(self, folder, uid):
        """Simulate another client marking a mail \\Seen (F4)."""
        for e in self._folders.get(folder, []):
            if e["uid"] == uid:
                e["seen"] = True
                return
        raise KeyError((folder, uid))

    def _entries(self):
        return self._folders.get(self._selected or "INBOX", [])

    def select(self, folder="INBOX", *_a):
        self.select_calls.append(folder)
        if folder not in self._folders:
            return ("NO", [b"Mailbox does not exist"])
        self._selected = folder
        return ("OK", [str(len(self._folders[folder])).encode()])

    def search(self, *_a):
        # Sequence-based, kept for back-compat: sequence numbers are
        # 1-based positions in the currently selected folder, so an
        # expunge shifts them.
        return ("OK", [b" ".join(str(i + 1).encode()
                                 for i in range(len(self._entries())))])

    def fetch(self, mid, spec):
        self.fetch_specs.append(spec)
        i = int(mid) - 1
        return ("OK", [(b"%d (RFC822)" % (i + 1),
                        self._entries()[i]["raw"])])

    def uid(self, command, *args):
        entries = self._entries()
        if command == "SEARCH":
            # F4: UNSEEN hides mail another client marked Seen;
            # ALL returns everything. Record the criteria so tests
            # can prove the fallback fires late, not on poll 1.
            criteria = args[1] if len(args) > 1 else "ALL"
            self.search_criteria.append(criteria)
            if criteria == "UNSEEN":
                entries = [e for e in entries if not e["seen"]]
            return ("OK", [b" ".join(str(e["uid"]).encode()
                                     for e in entries)])
        if command == "FETCH":
            uid = int(args[0])
            spec = args[1]
            self.fetch_specs.append(spec)
            for e in entries:
                if e["uid"] == uid:
                    return ("OK", [(b"%d (UID %d BODY[])" % (uid, uid),
                                    e["raw"])])
            return ("NO", [b"no such message"])
        raise ValueError(command)

    def expunge_uid(self, folder, uid):
        """Simulate another client expunging one mail: later mail's
        sequence numbers shift, survivor UIDs are unchanged."""
        self._folders[folder] = [
            e for e in self._folders.get(folder, [])
            if e["uid"] != uid]
        self.mails = [e["raw"]
                      for e in self._folders.get("INBOX", [])]

    def store(self, *args):
        self.store_calls.append(args)

    def close(self):
        pass

    def logout(self):
        pass


def _reader_with_folders(monkeypatch, folders):
    reader = CockLiCodeReader("x@airmail.cc", "secret")
    fake = _FakeIMAP([], folders=folders)
    monkeypatch.setattr(reader, "_imap", lambda: fake)
    return reader, fake


def _reader_with_mails(monkeypatch, mails):
    reader = CockLiCodeReader("x@airmail.cc", "secret")
    fake = _FakeIMAP(mails)
    monkeypatch.setattr(reader, "_imap", lambda: fake)
    return reader


def test_wait_code_newest_code_wins(monkeypatch):
    """Run 144 §1.3 / Diff B: after a resubmit the inbox holds two
    code mails; the older one is superseded — the newest code must
    be returned first, not the oldest."""
    now = 1796000000.0  # fixed epoch; Date headers are absolute
    reader = _reader_with_mails(monkeypatch, [
        _google_code_mail("111111", now),
        _google_code_mail("222222", now + 30),
    ])
    assert reader.wait_code(since_epoch=now - 60, timeout=30) == "222222"


def test_wait_code_stale_mail_skipped(monkeypatch):
    """Run 68 guard still holds under Diff B: a stale code mail
    (dated before since_epoch - 120) is skipped, the newer one is
    returned."""
    now = 1796000000.0
    reader = _reader_with_mails(monkeypatch, [
        _google_code_mail("111111", now - 1000),
        _google_code_mail("222222", now + 30),
    ])
    assert reader.wait_code(since_epoch=now, timeout=30) == "222222"


# --- Run 179: run-144 Diff C+D (CodeReadError + BODY.PEEK[] + caller staging) ---

def _google_unparseable_mail(when):
    import email.utils
    date = email.utils.formatdate(when, usegmt=True)
    return (f"From: Google <no-reply@accounts.google.com>\r\n"
            f"Subject: Verify your email address\r\n"
            f"Date: {date}\r\n"
            f"Content-Type: text/plain; charset=\"utf-8\"\r\n\r\n"
            f"Hi,\r\nPlease verify your email address by clicking "
            f"the link in this message.\r\n").encode()


def test_wait_code_fetch_uses_peek(monkeypatch):
    """Run 152 §1.3 C3: fetch must use BODY.PEEK[] (RFC822 would
    implicitly set \\Seen); no store call may set \\Seen."""
    now = 1796000000.0
    reader = CockLiCodeReader("x@airmail.cc", "secret")
    fake = _FakeIMAP([_google_code_mail("111111", now)])
    monkeypatch.setattr(reader, "_imap", lambda: fake)
    assert reader.wait_code(since_epoch=now - 60, timeout=30) == "111111"
    assert fake.fetch_specs and all("PEEK" in s for s in fake.fetch_specs)
    assert fake.store_calls == []


def test_wait_code_never_connected_raises_imap_unreachable(monkeypatch):
    """Run 152 §1.3 C2: 3 consecutive connect failures with no
    success raise CodeReadError('imap_unreachable') well before
    the 600 s timeout (worst case ~105 s live; instant here with
    sleep stubbed)."""
    import time as _time
    attempts = []
    reader = CockLiCodeReader("x@airmail.cc", "secret")

    def _fail():
        attempts.append(1)
        raise OSError("proxy CONNECT failed")

    monkeypatch.setattr(reader, "_imap", _fail)
    monkeypatch.setattr(_time, "sleep", lambda _s: None)
    with pytest.raises(CodeReadError) as excinfo:
        reader.wait_code(since_epoch=0.0, timeout=600)
    assert excinfo.value.kind == "imap_unreachable"
    assert len(attempts) == 3


def test_wait_code_unparseable_raises_code_unparseable(monkeypatch):
    """Run 152 §1.3 C4/C5: a Google-looking mail with no extractable
    code raises CodeReadError('code_unparseable') at the deadline,
    and the log names the mail."""
    import time as _time
    now = 1796000000.0
    notes = []
    reader = CockLiCodeReader("x@airmail.cc", "secret",
                              log=lambda m: notes.append(m))
    fake = _FakeIMAP([_google_unparseable_mail(now)])
    monkeypatch.setattr(reader, "_imap", lambda: fake)
    monkeypatch.setattr(_time, "sleep", lambda _s: None)
    with pytest.raises(CodeReadError) as excinfo:
        reader.wait_code(since_epoch=now - 60, timeout=0.1)
    assert excinfo.value.kind == "code_unparseable"
    assert any("no 6-digit code" in n and "Verify your email" in n
               for n in notes)


def test_wait_code_plain_timeout_returns_none(monkeypatch):
    """Run 152 §1.3 C5: healthy polling with no mail still returns
    None — existing behaviour preserved."""
    import time as _time
    reader = _reader_with_mails(monkeypatch, [])
    monkeypatch.setattr(_time, "sleep", lambda _s: None)
    assert reader.wait_code(since_epoch=0.0, timeout=0.1) is None


def test_wait_code_logs_each_poll(monkeypatch):
    """Run 485: every completed poll logs its number, per-folder
    unseen/new counts and elapsed time — a timeout with no code is
    then provably healthy polling, not a silent stall (Dec 5
    row-25: the reader returned None although the code had
    arrived, and the log could not tell the two apart)."""
    import time as _time
    notes = []
    reader = CockLiCodeReader("x@airmail.cc", "secret",
                              log=lambda m: notes.append(m))
    fake = _FakeIMAP([], folders={"INBOX": [], "Spam": []})
    monkeypatch.setattr(reader, "_imap", lambda: fake)
    monkeypatch.setattr(_time, "sleep", lambda _s: None)
    assert reader.wait_code(since_epoch=0.0, timeout=0.1) is None
    poll_notes = [n for n in notes if n.startswith("cockli IMAP poll ")]
    assert poll_notes, notes
    assert "poll 1:" in poll_notes[0]
    assert "INBOX unseen=0 new=0" in poll_notes[0]
    assert "Spam unseen=0 new=0" in poll_notes[0]
    assert "no code yet, T+" in poll_notes[0]


def test_wait_code_poll_errors_raise_imap_poll_unstable(monkeypatch):
    """Run 485: connected at least once, then every poll fails —
    the wait must raise CodeReadError('imap_poll_unstable'), not
    return None as if Google never sent a code (Dec 5 row-25
    candidate 3: silent post-first-connect transport failures)."""
    import time as _time
    reader = CockLiCodeReader("x@airmail.cc", "secret")
    fake = _FakeIMAP([])
    monkeypatch.setattr(reader, "_imap", lambda: fake)

    def _boom(*_a, **_k):
        raise RuntimeError("IMAP select failed")

    monkeypatch.setattr(fake, "select", _boom)
    monkeypatch.setattr(_time, "sleep", lambda _s: None)
    with pytest.raises(CodeReadError) as excinfo:
        reader.wait_code(since_epoch=0.0, timeout=0.1)
    assert excinfo.value.kind == "imap_poll_unstable"
    assert "IMAP select failed" in excinfo.value.detail


def test_wait_code_cross_step_reread_blocked(monkeypatch):
    """Run 152 §1.3 / helper 148 §9: under BODY.PEEK[] the step-1
    code mail stays UNSEEN; a second wait_code on the same reader
    must not return it again (per-instance seen set)."""
    import time as _time
    now = 1796000000.0
    reader = _reader_with_mails(monkeypatch, [
        _google_code_mail("111111", now),
    ])
    monkeypatch.setattr(_time, "sleep", lambda _s: None)
    assert reader.wait_code(since_epoch=now - 60, timeout=30) == "111111"
    assert reader.wait_code(since_epoch=now - 60, timeout=0.1) is None


# --- Run 464: UID-based seen tracking + Spam coverage (gap-1 path) ---

def test_wait_code_uid_dedup_survives_expunge_shift(monkeypatch):
    """Run 464 / runbook §8: another client expunges a mail between
    the step-1 and step-2 waits. Sequence numbers shift (the step-1
    code mail moves 2 -> 1), so a sequence-keyed seen set would
    re-read it; the UID-keyed set must not."""
    import time as _time
    now = 1796000000.0
    reader, fake = _reader_with_folders(monkeypatch, {
        "INBOX": [(101, _google_code_mail("111111", now)),
                  (102, _google_code_mail("222222", now + 30))]})
    monkeypatch.setattr(_time, "sleep", lambda _s: None)
    assert reader.wait_code(since_epoch=now - 60, timeout=30) == "222222"
    fake.expunge_uid("INBOX", 101)
    # The shift is real: the survivor is now sequence 1, UID still 102.
    assert fake.search(None, "UNSEEN")[1] == [b"1"]
    assert fake.uid("SEARCH", None, "UNSEEN")[1] == [b"102"]
    # Second wait (Gmail-add) must not re-read the step-1 code.
    assert reader.wait_code(since_epoch=now - 60, timeout=0.1) is None


def test_wait_code_finds_code_in_spam(monkeypatch):
    """Run 464 / runbook §8: the code mail landed in Spam (INBOX
    holds only a non-Google mail). The old INBOX-only search read
    this as "no code arrived"."""
    now = 1796000000.0
    reader, fake = _reader_with_folders(monkeypatch, {
        "INBOX": [(101, META_MAIL)],
        "Spam": [(201, _google_code_mail("333333", now))]})
    assert reader.wait_code(since_epoch=now - 60, timeout=30) == "333333"
    assert fake.select_calls == ["INBOX", "Spam"]


def test_wait_code_inbox_code_unchanged_with_empty_spam(monkeypatch):
    """Run 464 (3): nothing expunged, code in INBOX, Spam present
    but empty — the old behaviour: the INBOX code is returned and
    Spam is never even selected."""
    now = 1796000000.0
    reader, fake = _reader_with_folders(monkeypatch, {
        "INBOX": [(101, _google_code_mail("111111", now))],
        "Spam": []})
    assert reader.wait_code(since_epoch=now - 60, timeout=30) == "111111"
    assert fake.select_calls == ["INBOX"]
    assert fake.fetch_specs and all("PEEK" in s for s in fake.fetch_specs)


def test_wait_code_missing_spam_folder_skipped(monkeypatch):
    """Run 464: a server with no Spam folder answers select("Spam")
    with NO — that must be skipped, not raised, and an empty INBOX
    still ends as a plain timeout (None). L1 adds "Junk" and
    "[Gmail]/Spam" to the polled folders; both are likewise skipped
    when the server answers NO."""
    import time as _time
    reader, fake = _reader_with_folders(monkeypatch, {"INBOX": []})
    monkeypatch.setattr(_time, "sleep", lambda _s: None)
    assert reader.wait_code(since_epoch=0.0, timeout=0.1) is None
    # The 0.1 s deadline with stubbed sleep spins many polls; every
    # poll selects all four folders and tolerates the NO answers.
    assert fake.select_calls[:4] == ["INBOX", "Spam", "Junk",
                                     "[Gmail]/Spam"]
    assert set(fake.select_calls) == {"INBOX", "Spam", "Junk",
                                      "[Gmail]/Spam"}


def test_wait_code_same_uid_in_inbox_and_spam_no_collision(monkeypatch):
    """Run 464: UIDs are per-folder, so the seen key must be
    folder-qualified. The step-1 code (INBOX UID 105) is returned
    first; the Gmail-add code (Spam UID 105, a different mail) must
    still be found by the second wait, not skipped as "seen"."""
    import time as _time
    now = 1796000000.0
    reader, _fake = _reader_with_folders(monkeypatch, {
        "INBOX": [(105, _google_code_mail("111111", now))],
        "Spam": [(105, _google_code_mail("222222", now + 30))]})
    monkeypatch.setattr(_time, "sleep", lambda _s: None)
    assert reader.wait_code(since_epoch=now - 60, timeout=30) == "111111"
    assert reader.wait_code(since_epoch=now - 60, timeout=0.1) == "222222"


# --- F4 (Dec 11 audit): UNSEEN-only fallback (SEARCH ALL) ---

def test_wait_code_fallback_finds_seen_code(monkeypatch):
    """F4: a code mail another client marked SEEN is invisible to
    the UNSEEN search; the late-wait ALL fallback must still find
    it, under the same since_epoch guard."""
    import time as _time
    now = 1796000000.0
    reader, fake = _reader_with_folders(monkeypatch, {
        "INBOX": [(101, _google_code_mail("444444", now))]})
    fake.mark_seen("INBOX", 101)
    monkeypatch.setattr(_time, "sleep", lambda _s: None)
    assert reader.wait_code(since_epoch=now - 60, timeout=30) == "444444"
    assert "ALL" in fake.search_criteria


def test_wait_code_fallback_skips_stale_seen_code(monkeypatch):
    """F4: the fallback re-scans SEEN mail, but the run-68 guard
    still holds — a stale SEEN code mail is skipped, not submitted."""
    import time as _time
    now = 1796000000.0
    reader, fake = _reader_with_folders(monkeypatch, {
        "INBOX": [(101, _google_code_mail("111111", now - 1000))]})
    fake.mark_seen("INBOX", 101)
    monkeypatch.setattr(_time, "sleep", lambda _s: None)
    assert reader.wait_code(since_epoch=now, timeout=0.1) is None


def test_wait_code_fallback_fires_late_not_early(monkeypatch):
    """F4: with only a SEEN non-Google mail in INBOX, the loop runs
    to the deadline and the first ALL search must come after 12
    completed polls — the fallback is late-wait, not poll 1. (13
    UNSEEN searches precede it: 12 completed polls plus the 13th
    poll's own UNSEEN search, which runs before the fallback in
    the same pass.)"""
    import time as _time
    reader, fake = _reader_with_folders(monkeypatch, {
        "INBOX": [(101, META_MAIL)]})
    fake.mark_seen("INBOX", 101)
    monkeypatch.setattr(_time, "sleep", lambda _s: None)
    assert reader.wait_code(since_epoch=0.0, timeout=0.1) is None
    assert fake.search_criteria.index("ALL") == 13


def test_wait_code_fallback_code_not_reread(monkeypatch):
    """F4: a code found via the ALL fallback joins the per-instance
    seen set — a second wait must not return it again."""
    import time as _time
    now = 1796000000.0
    reader, fake = _reader_with_folders(monkeypatch, {
        "INBOX": [(101, _google_code_mail("444444", now))]})
    fake.mark_seen("INBOX", 101)
    monkeypatch.setattr(_time, "sleep", lambda _s: None)
    assert reader.wait_code(since_epoch=now - 60, timeout=30) == "444444"
    assert reader.wait_code(since_epoch=now - 60, timeout=0.1) is None


# --- Dec 11 audit (D1/D2/D3): logout-after-code, atomic pool write,
# corrupt pool ---

class _FakeIMAPDeadLogout(_FakeIMAP):
    """logout() raises (dead socket on the flaky egress) — the D1
    repro: wait_code must still return a code it already found."""

    def logout(self):
        raise RuntimeError("socket dead on logout")


def test_wait_code_returns_code_when_logout_raises(monkeypatch):
    """D1: the code-found branch did a bare imap.logout() before
    `return code`; a raising logout was caught by the poll handler,
    the code was never returned, and it was already in _seen so no
    later poll re-read it — the wait ended as 'no code arrived'
    even though the code arrived and parsed."""
    now = 1796000000.0
    reader = CockLiCodeReader("x@airmail.cc", "secret")
    fake = _FakeIMAPDeadLogout([_google_code_mail("333333", now)])
    monkeypatch.setattr(reader, "_imap", lambda: fake)
    assert reader.wait_code(since_epoch=now - 60, timeout=30) == "333333"


def _pool_file(tmp_path, entries):
    path = tmp_path / "pool.json"
    path.write_text(json.dumps(entries), encoding="utf-8")
    return path


def test_pop_pool_inbox_write_failure_raises_and_keeps_file(
        tmp_path, monkeypatch):
    """D2: pop used to swallow a pool-write OSError (returning the
    inbox as if spent while the file still showed it unmarked) and
    the write was non-atomic (truncate-then-dump could leave a
    0-byte pool). A failed write must now raise, and the file must
    be byte-identical — never truncated."""
    import gmail_farm.existing_email as ee

    pool = _pool_file(tmp_path, [
        {"email": "a@airmail.cc", "password": "pw1"},
        {"email": "b@airmail.cc", "password": "pw2"},
    ])
    before = pool.read_bytes()

    def _boom(*_a, **_k):
        raise OSError("disk full")

    monkeypatch.setattr(ee.json, "dump", _boom)
    with pytest.raises(RuntimeError) as excinfo:
        pop_pool_inbox(str(pool))
    assert "not persisted" in str(excinfo.value)
    assert pool.read_bytes() == before


def test_pop_pool_inbox_corrupt_file_raises_runtime_error(tmp_path):
    """D3: a truncated/corrupt pool.json raised raw JSONDecodeError
    out of main() as a traceback (only OSError was caught, and the
    caller catches RuntimeError only). It must now be a clean
    RuntimeError, matching the sibling helpers."""
    pool = tmp_path / "pool.json"
    pool.write_text('[{"email": "a@airmail.cc", "passwo',
                    encoding="utf-8")
    with pytest.raises(RuntimeError) as excinfo:
        pop_pool_inbox(str(pool))
    assert "pool file unreadable" in str(excinfo.value)


def _connect_request(proxy_url, monkeypatch):
    """Run CockLiCodeReader._imap() against a fake socket and return
    the CONNECT request bytes it sent. login() is stubbed: only the
    proxy handshake is under test, not the IMAP protocol."""
    import imaplib
    import io
    import socket
    import ssl

    sent = []

    class _FakeSock:
        def sendall(self, data):
            sent.append(data)

        def recv(self, _n):
            return b"HTTP/1.1 200 OK\r\n\r\n"

        def close(self):
            pass

        def shutdown(self, *_a):
            pass

        def makefile(self, _mode):
            # imaplib reads the server greeting from this on connect.
            return io.BytesIO(b"* OK fake greeting\r\n")

    class _FakeCtx:
        def wrap_socket(self, sock, server_hostname=None):
            return _FakeSock()

    monkeypatch.setattr(socket, "create_connection",
                        lambda *a, **k: _FakeSock())
    monkeypatch.setattr(ssl, "create_default_context", lambda: _FakeCtx())
    # Skip the greeting/CAPABILITY reads imaplib does on connect:
    # only the CONNECT handshake bytes are under test here.
    monkeypatch.setattr(imaplib.IMAP4, "_connect", lambda self: None)
    monkeypatch.setattr(imaplib.IMAP4_SSL, "login",
                        lambda self, _u, _p: ("OK", [b"ok"]))
    monkeypatch.setenv("https_proxy", proxy_url)
    monkeypatch.delenv("HTTPS_PROXY", raising=False)
    reader = CockLiCodeReader("a@airmail.cc", "pw")
    reader._imap()
    assert sent, "no CONNECT request was sent"
    return sent[0]


def test_proxied_imap_omits_auth_header_without_proxy_creds(monkeypatch):
    """D7: a credential-less https_proxy sent 'Basic None:None'
    (base64 of the literal 'None:None'), failing as a confusing
    407. No Proxy-Authorization header must be sent at all."""
    req = _connect_request("http://127.0.0.1:3128", monkeypatch)
    assert req.startswith(b"CONNECT mail.cock.li:993 HTTP/1.1\r\n")
    assert b"Proxy-Authorization" not in req
    assert b"None" not in req


def test_proxied_imap_sends_basic_auth_with_proxy_creds(monkeypatch):
    """D7 (positive control): a proxy URL with credentials still
    sends the correct Basic header."""
    import base64
    req = _connect_request("http://user:pass@127.0.0.1:3128", monkeypatch)
    expected = b"Proxy-Authorization: Basic " + base64.b64encode(
        b"user:pass")
    assert expected in req
