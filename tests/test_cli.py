"""CLI entry points that need no network, no Chrome, no signup.

--help / --version / --list / --export are run as the real CLI in a
subprocess, exactly as a user runs them. --check is NOT run here: it
downloads ChromeDriver and needs Chrome, so it belongs in setup.sh,
not in the unit suite.
"""
import importlib.util
import os
import subprocess
import sys

import pytest

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

# The CLI lives in gmail_farm.py, but the gmail_farm/ package shadows
# that name on sys.path — so load the script by file path instead.
_spec = importlib.util.spec_from_file_location(
    "gmail_farm_cli", os.path.join(REPO, "gmail_farm.py"))
gmail_farm_cli = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(gmail_farm_cli)

_check_import = gmail_farm_cli._check_import
_find_chrome = gmail_farm_cli._find_chrome


def run_cli(*args, env=None):
    full_env = dict(os.environ)
    if env:
        full_env.update(env)
    return subprocess.run(
        [sys.executable, "gmail_farm.py", *args],
        cwd=REPO, env=full_env, capture_output=True, text=True,
        timeout=60)


def test_help():
    result = run_cli("--help")
    assert result.returncode == 0
    assert "--browser" in result.stdout
    assert "--count" in result.stdout


def test_version():
    result = run_cli("--version")
    assert result.returncode == 0
    assert "gmail-farm" in result.stdout


def test_list_empty(tmp_path):
    result = run_cli("--list", "--out", str(tmp_path / "none.jsonl"))
    assert result.returncode == 0
    assert "No accounts yet" in result.stdout


def test_export_empty(tmp_path):
    out = tmp_path / "out.csv"
    result = run_cli("--export", str(out),
                     "--out", str(tmp_path / "none.jsonl"))
    assert result.returncode == 0
    assert out.exists()
    assert out.read_text(encoding="utf-8").startswith(
        "email,password,stage")


def test_list_and_export_with_records(tmp_path):
    src = tmp_path / "accounts.jsonl"
    src.write_text(
        '{"email": "a.b12@gmail.com", "username": "a.b12", '
        '"password": "Secret1!", "stage": "created", "ts": '
        '"2026-01-01T00:00:00+00:00", "detail": ""}\n',
        encoding="utf-8")
    result = run_cli("--list", "--out", str(src))
    assert result.returncode == 0
    assert "a.b12@gmail.com" in result.stdout
    assert "Secret1!" in result.stdout
    out = tmp_path / "out.csv"
    result = run_cli("--export", str(out), "--out", str(src))
    assert result.returncode == 0
    assert "a.b12@gmail.com" in out.read_text(encoding="utf-8")


def test_bad_config_exits_1():
    result = run_cli("--count", "-1")
    assert result.returncode == 1
    assert "config error" in result.stderr


def _env_without(*names):
    """os.environ with the named vars removed (deterministic refusal)."""
    env = dict(os.environ)
    for name in names:
        env.pop(name, None)
    return env


def test_sign_in_as_refusal_is_logged(tmp_path):
    # Run 119: the Dec 6 B1 runs died at the GMAIL_FARM_ANCHOR_PASSWORD
    # refusal with no trace in gmail-farm.log (print to stderr only).
    # The refusal must now also land in the log file.
    log = tmp_path / "farm.log"
    result = run_cli("--browser", "--sign-in-as", "anchor@example.com",
                     "--profile-dir", str(tmp_path / "prof"),
                     "--no-qr-pause", "--count", "1",
                     "--log-file", str(log),
                     "--out", str(tmp_path / "accounts.jsonl"),
                     env=_env_without("GMAIL_FARM_ANCHOR_PASSWORD"))
    assert result.returncode == 1
    assert "GMAIL_FARM_ANCHOR_PASSWORD is unset" in result.stderr
    assert "GMAIL_FARM_ANCHOR_PASSWORD is unset" in log.read_text(
        encoding="utf-8")


def test_existing_email_no_password_refusal_is_logged(tmp_path):
    # Same silent-death class: unknown address, no pool entry, no env
    # password — must exit 1 AND leave the refusal in the log.
    log = tmp_path / "farm.log"
    result = run_cli("--browser", "--existing-email",
                     "not-in-pool-xyz@example.com",
                     "--no-qr-pause", "--count", "1",
                     "--log-file", str(log),
                     "--out", str(tmp_path / "accounts.jsonl"),
                     env=_env_without("GMAIL_FARM_EXISTING_EMAIL_PASSWORD"))
    assert result.returncode == 1
    assert "no password for not-in-pool-xyz@example.com" in result.stderr
    assert "no password for not-in-pool-xyz@example.com" in log.read_text(
        encoding="utf-8")


def test_check_import_stdlib():
    ok, _ = _check_import("json")
    assert ok is True


def test_check_import_missing():
    ok, _ = _check_import("definitely_not_a_real_module_xyz")
    assert ok is False


def test_find_chrome_returns_tuple():
    path, how = _find_chrome()
    assert how in ("", "env", "standard", "cache")
    if path is not None:
        assert os.path.isfile(path)


def test_module_has_main():
    assert callable(gmail_farm_cli.main)


@pytest.mark.skipif(sys.version_info < (3, 9), reason="needs Python 3.9+")
def test_python_version_supported():
    assert sys.version_info >= (3, 9)
