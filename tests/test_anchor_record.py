"""Run 140 (P0 step 3): _maybe_record_anchor_row in gmail_farm.py.

A gmail_add_phone outcome in two-step mode must leave the anchor
recorded under its REAL login (the existing email) so the 7-day
follow-on can recover it. Fake store only; no browser, no network.
The CLI lives in gmail_farm.py, but the gmail_farm/ package shadows
that name on sys.path — so load the script by file path, same as
tests/test_cli.py.
"""
import importlib.util
import json
import os

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

_spec = importlib.util.spec_from_file_location(
    "gmail_farm_cli", os.path.join(REPO, "gmail_farm.py"))
gmail_farm_cli = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(gmail_farm_cli)

_maybe_record_anchor_row = gmail_farm_cli._maybe_record_anchor_row

ANCHOR = "nobody@airmail.cc"


class _FakeStore:
    def __init__(self):
        self.rows = []

    def record(self, identity, stage, detail, http_status, email=None):
        row = {"email": email or identity.email,
               "username": (email.split("@")[0] if email
                            else identity.username),
               "stage": stage,
               "created": stage == "created",
               "password": identity.password,
               "detail": detail}
        self.rows.append(row)
        return row


class _Identity:
    username = "lucas.martin7x"
    email = "lucas.martin7x@gmail.com"
    first_name = "Lucas"
    last_name = "Martin"
    password = "s3cret-Pass-1"


def test_phone_outcome_records_anchor_under_real_login():
    store = _FakeStore()
    _maybe_record_anchor_row(
        store, _Identity(), "gmail_add_phone",
        "Gmail-add: Google demands a phone", ANCHOR)
    assert len(store.rows) == 1
    row = store.rows[0]
    assert row["email"] == ANCHOR
    assert row["username"] == "nobody"
    assert row["created"] is False
    # The anchor's Google password IS the generated identity's
    # password (step 1 created the account with it).
    assert row["password"] == "s3cret-Pass-1"


def test_other_stages_record_nothing():
    store = _FakeStore()
    for stage in ("created", "blocked", "error", "phone_verification"):
        _maybe_record_anchor_row(
            store, _Identity(), stage, "detail", ANCHOR)
    assert store.rows == []


def test_no_existing_email_records_nothing():
    store = _FakeStore()
    _maybe_record_anchor_row(
        store, _Identity(), "gmail_add_phone", "detail", "")
    assert store.rows == []


def test_anchor_create_and_sign_in_modes_record_nothing():
    """Those paths record the anchor themselves (and never produce
    gmail_add_phone) — this helper must not double-record."""
    store = _FakeStore()
    _maybe_record_anchor_row(
        store, _Identity(), "gmail_add_phone", "detail", ANCHOR,
        anchor_create=True)
    _maybe_record_anchor_row(
        store, _Identity(), "gmail_add_phone", "detail", ANCHOR,
        sign_in_as=True)
    assert store.rows == []


# --- D1 (run 516): the anchor inbox is spent once step 1 succeeds ----

def _write_pool(path, addresses):
    with open(path, "w", encoding="utf-8") as fh:
        json.dump([{"email": a} for a in addresses], fh)


def test_mark_anchor_inbox_spent_marks_pool_entry(tmp_path):
    pool = tmp_path / "pool.json"
    _write_pool(pool, [ANCHOR, "other@airmail.cc"])
    gmail_farm_cli._mark_anchor_inbox_spent(ANCHOR, pool_path=str(pool))
    with open(pool, encoding="utf-8") as fh:
        entries = json.load(fh)
    marked = [e for e in entries if e["email"] == ANCHOR][0]
    assert marked.get("google_account")
    other = [e for e in entries if e["email"] == "other@airmail.cc"][0]
    assert not other.get("google_account")


def test_mark_anchor_inbox_spent_leaves_file_untouched_when_absent(tmp_path):
    pool = tmp_path / "pool.json"
    _write_pool(pool, ["other@airmail.cc"])
    before = pool.read_text(encoding="utf-8")
    gmail_farm_cli._mark_anchor_inbox_spent(ANCHOR, pool_path=str(pool))
    assert pool.read_text(encoding="utf-8") == before


def test_mark_anchor_inbox_spent_ignores_empty_address():
    # No pool path, no crash — bookkeeping must never fail an attempt.
    gmail_farm_cli._mark_anchor_inbox_spent("")


def test_maybe_record_anchor_row_marks_inbox():
    calls = []
    orig = gmail_farm_cli._mark_anchor_inbox_spent
    gmail_farm_cli._mark_anchor_inbox_spent = (
        lambda e, pool_path=None: calls.append(e))
    try:
        store = _FakeStore()
        _maybe_record_anchor_row(
            store, _Identity(), "gmail_add_phone",
            "Gmail-add: Google demands a phone", ANCHOR)
    finally:
        gmail_farm_cli._mark_anchor_inbox_spent = orig
    assert calls == [ANCHOR]


def test_maybe_record_anchor_row_skips_mark_in_anchor_create_and_sign_in():
    calls = []
    orig = gmail_farm_cli._mark_anchor_inbox_spent
    gmail_farm_cli._mark_anchor_inbox_spent = (
        lambda e, pool_path=None: calls.append(e))
    try:
        store = _FakeStore()
        _maybe_record_anchor_row(
            store, _Identity(), "gmail_add_phone", "detail", ANCHOR,
            anchor_create=True)
        _maybe_record_anchor_row(
            store, _Identity(), "gmail_add_phone", "detail", ANCHOR,
            sign_in_as=True)
    finally:
        gmail_farm_cli._mark_anchor_inbox_spent = orig
    assert calls == []


def test_record_anchor_account_marks_inbox():
    calls = []
    orig = gmail_farm_cli._mark_anchor_inbox_spent
    gmail_farm_cli._mark_anchor_inbox_spent = (
        lambda e, pool_path=None: calls.append(e))
    try:
        store = _FakeStore()
        rec = gmail_farm_cli._record_anchor_account(
            store, _Identity(), ANCHOR)
    finally:
        gmail_farm_cli._mark_anchor_inbox_spent = orig
    assert calls == [ANCHOR]
    assert rec["email"] == ANCHOR


# --- Run 523: anchor loss on blocked/error Gmail-add after step 1 ---

def test_blocked_after_step1_records_anchor():
    """A blocked Gmail-add after verified step-1 success must leave
    the anchor recorded under its real login -- otherwise the Google
    Account is lost (filed under a Gmail name that does not exist)."""
    store = _FakeStore()
    _maybe_record_anchor_row(
        store, _Identity(), "blocked",
        "Gmail-add: no username form", ANCHOR, step1_done=True)
    assert len(store.rows) == 1
    assert store.rows[0]["email"] == ANCHOR
    assert store.rows[0]["created"] is False


def test_error_after_step1_records_anchor_and_marks(tmp_path):
    """Same for stage error; the inbox must be marked spent so a
    later pool run does not pop it again as fresh."""
    calls = []
    orig = gmail_farm_cli._mark_anchor_inbox_spent
    gmail_farm_cli._mark_anchor_inbox_spent = (
        lambda e, pool_path=None: calls.append(e))
    try:
        store = _FakeStore()
        _maybe_record_anchor_row(
            store, _Identity(), "error",
            "Gmail-add: code reader failed", ANCHOR, step1_done=True)
    finally:
        gmail_farm_cli._mark_anchor_inbox_spent = orig
    assert len(store.rows) == 1
    assert store.rows[0]["email"] == ANCHOR
    assert calls == [ANCHOR]


def test_created_after_step1_records_nothing():
    """step1_done must NOT double-record a created outcome: the
    created path records and marks itself."""
    calls = []
    orig = gmail_farm_cli._mark_anchor_inbox_spent
    gmail_farm_cli._mark_anchor_inbox_spent = (
        lambda e, pool_path=None: calls.append(e))
    try:
        store = _FakeStore()
        _maybe_record_anchor_row(
            store, _Identity(), "created", "created", ANCHOR,
            step1_done=True)
    finally:
        gmail_farm_cli._mark_anchor_inbox_spent = orig
    assert store.rows == []
    assert calls == []
