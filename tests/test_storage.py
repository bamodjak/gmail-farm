"""Account store: append, resume-safety, file mode, bad-line tolerance."""
import json
import os
import random
import stat

from gmail_farm.identities import generate_identity
from gmail_farm.storage import AccountStore, read_records


def test_record_and_read(tmp_path):
    path = tmp_path / "accounts.jsonl"
    store = AccountStore(str(path))
    ident = generate_identity(random.Random(3))
    rec = store.record(ident, "created", "ok", 200)
    assert rec["email"] == ident.email
    assert rec["created"] is True
    assert store.already_attempted(ident.username)
    records = read_records(str(path))
    assert len(records) == 1
    assert records[0]["username"] == ident.username
    # The file holds passwords: owner-only (mode 600).
    # Windows has no Unix permission bits (os.chmod is best-effort there),
    # so the mode check only applies on POSIX.
    if os.name == "posix":
        assert stat.S_IMODE(os.stat(path).st_mode) == 0o600


def test_record_email_override_uses_real_login(tmp_path):
    """Run 84: an anchor row must carry the real login email, not the
    generated Gmail name that does not exist yet."""
    path = tmp_path / "accounts.jsonl"
    store = AccountStore(str(path))
    ident = generate_identity(random.Random(3))
    rec = store.record(ident, "created", "anchor", 0,
                       email="nobody@airmail.cc")
    assert rec["email"] == "nobody@airmail.cc"
    assert rec["username"] == "nobody"
    assert rec["created"] is True
    # The generated Gmail name must not appear anywhere in the row.
    assert ident.email not in json.dumps(rec)
    # ...while the default path is unchanged.
    rec2 = store.record(ident, "blocked", "x", 0)
    assert rec2["email"] == ident.email
    assert rec2["username"] == ident.username


def test_resume_skips_seen_usernames(tmp_path):
    path = tmp_path / "accounts.jsonl"
    store = AccountStore(str(path))
    ident = generate_identity(random.Random(3))
    store.record(ident, "phone_verification", "qr wall")
    store2 = AccountStore(str(path))  # fresh store, same file
    assert store2.already_attempted(ident.username)
    assert not store2.already_attempted("someone.else123")


def test_read_missing_file(tmp_path):
    assert read_records(str(tmp_path / "nope.jsonl")) == []


def test_read_skips_bad_lines(tmp_path):
    path = tmp_path / "accounts.jsonl"
    path.write_text(
        '{"email": "a@b.c", "username": "a"}\nnot json\n\n'
        '{"email": "d@e.f"}\n',
        encoding="utf-8")
    records = read_records(str(path))
    assert len(records) == 2
    assert records[0]["email"] == "a@b.c"


def test_record_appends_without_clobbering(tmp_path):
    path = tmp_path / "accounts.jsonl"
    path.write_text('{"username": "first.one"}\n', encoding="utf-8")
    store = AccountStore(str(path))
    ident = generate_identity(random.Random(9))
    store.record(ident, "created")
    assert len(read_records(str(path))) == 2
    assert json.loads(path.read_text(encoding="utf-8").splitlines()[0])["username"] == "first.one"
