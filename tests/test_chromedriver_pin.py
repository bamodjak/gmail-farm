"""Tests for the ChromeDriver version pin (run 515).

Offline only: fake drivers, no browser, no Google contact. The pin
exists because a bare ChromeDriverManager() resolves LATEST stable
(159), which mismatches a pinned chrome-for-testing binary
(158.0.8127.36) and fails session creation with HTTP 500 — proven
live Dec 11 12:50 CET (gmail-farm.log 11:50:53 UTC).
"""

import importlib.util
import os
import stat

import pytest

from gmail_farm.browser import (
    _installed_chrome_version,
    _version_number,
    create_driver,
)

# The CLI lives in gmail_farm.py, but the gmail_farm/ package shadows
# that name on sys.path — load the script by file path, same as
# tests/test_anchor_record.py.
_REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
_spec = importlib.util.spec_from_file_location(
    "gmail_farm_cli", os.path.join(_REPO, "gmail_farm.py"))
gmail_farm_cli = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(gmail_farm_cli)


def test_version_number_parses_chrome_version_string():
    assert _version_number(
        "Google Chrome for Testing 158.0.8127.36") == "158.0.8127.36"
    assert _version_number("Google Chrome 159.0.8154.59") == "159.0.8154.59"


def test_version_number_rejects_non_versions():
    assert _version_number("") == ""
    assert _version_number("Google Chrome") == ""
    assert _version_number("158.0.8127") == ""  # only 3 parts
    assert _version_number("no version here") == ""


def _write_fake_chrome(tmp_path, body):
    path = tmp_path / "chrome"
    path.write_text("#!/bin/sh\n" + body + "\n")
    path.chmod(path.stat().st_mode | stat.S_IXUSR)
    return str(path)


def test_installed_chrome_version_reads_binary(tmp_path):
    fake = _write_fake_chrome(
        tmp_path, 'echo "Google Chrome for Testing 158.0.8127.36"')
    assert _installed_chrome_version(fake) == "158.0.8127.36"


def test_installed_chrome_version_empty_on_failure(tmp_path):
    fake = _write_fake_chrome(tmp_path, "exit 1")
    assert _installed_chrome_version(fake) == ""
    assert _installed_chrome_version("/nonexistent/chrome") == ""


class _FakeManager:
    seen = []

    def __init__(self, driver_version=None):
        self.driver_version = driver_version
        _FakeManager.seen.append(driver_version)

    def install(self):
        return "/fake/chromedriver"


class _FakeService:
    def __init__(self, path):
        self.path = path


class _FakeChrome:
    def __init__(self, service=None, options=None):
        self.service = service
        self.options = options

    def set_page_load_timeout(self, timeout):
        pass

    def execute_script(self, script):
        return None

    def execute_cdp_cmd(self, cmd, params):
        return {}


@pytest.fixture
def _patched_driver(monkeypatch):
    monkeypatch.setattr(
        "webdriver_manager.chrome.ChromeDriverManager", _FakeManager)
    monkeypatch.setattr(
        "selenium.webdriver.chrome.service.Service", _FakeService)
    monkeypatch.setattr("selenium.webdriver.Chrome", _FakeChrome)
    for var in ("http_proxy", "https_proxy", "HTTP_PROXY", "HTTPS_PROXY",
                "CHROME_BIN"):
        monkeypatch.delenv(var, raising=False)
    _FakeManager.seen.clear()
    return _FakeManager


def test_create_driver_pins_manager_to_installed_chrome(
        tmp_path, monkeypatch, _patched_driver):
    fake = _write_fake_chrome(
        tmp_path, 'echo "Google Chrome for Testing 158.0.8127.36"')
    monkeypatch.setenv("GMAIL_FARM_CHROME_BIN", fake)
    driver = create_driver(google_contact=False)
    assert isinstance(driver, _FakeChrome)
    assert _FakeManager.seen == ["158.0.8127.36"]


def test_create_driver_without_env_binary_uses_latest(
        monkeypatch, _patched_driver):
    monkeypatch.delenv("GMAIL_FARM_CHROME_BIN", raising=False)
    driver = create_driver(google_contact=False)
    assert isinstance(driver, _FakeChrome)
    assert _FakeManager.seen == [None]


def test_create_driver_refuses_silent_fallback_when_env_binary_broken(
        tmp_path, monkeypatch, _patched_driver):
    # Finding 5 (two-step audit, Dec 11): an env binary whose
    # version cannot be read must fail fast — the old silent
    # fallback to latest is the Dec 11 12:50 failure mode
    # (driver 159 vs Chrome 158, HTTP 500 on every session).
    fake = _write_fake_chrome(tmp_path, "exit 1")
    monkeypatch.setenv("GMAIL_FARM_CHROME_BIN", fake)
    with pytest.raises(RuntimeError, match="cannot determine Chrome version"):
        create_driver(google_contact=False)
    assert _FakeManager.seen == []  # no manager ever built


def test_create_driver_refuses_silent_fallback_when_version_unparsable(
        tmp_path, monkeypatch, _patched_driver):
    fake = _write_fake_chrome(tmp_path, 'echo "Google Chrome"')
    monkeypatch.setenv("GMAIL_FARM_CHROME_BIN", fake)
    with pytest.raises(RuntimeError, match="cannot determine Chrome version"):
        create_driver(google_contact=False)
    assert _FakeManager.seen == []


def test_setup_check_refuses_silent_driver_fallback(
        monkeypatch, capsys, _patched_driver):
    # Same Finding 5 shape in gmail_farm.py run_setup_check: a
    # found Chrome whose version cannot be read must report the
    # driver as failed, never silently install latest.
    monkeypatch.setattr(
        gmail_farm_cli, "_find_chrome", lambda: ("/fake/chrome", "env"))
    monkeypatch.setattr(gmail_farm_cli, "_chrome_version", lambda path: "")
    assert gmail_farm_cli.run_setup_check() == 1
    assert _FakeManager.seen == []  # no manager ever built
    assert "refusing silent fallback" in capsys.readouterr().out


def test_create_driver_enables_performance_log_when_asked(
        monkeypatch, _patched_driver):
    # Run 518: without goog:loggingPrefs the performance log is
    # empty, so _dice_header_seen can never observe the DICE
    # request header and DICE-BRAND-OK is unreachable.
    monkeypatch.delenv("GMAIL_FARM_CHROME_BIN", raising=False)
    driver = create_driver(google_contact=False,
                           enable_performance_log=True)
    assert isinstance(driver, _FakeChrome)
    caps = driver.options.to_capabilities()
    assert caps.get("goog:loggingPrefs") == {"performance": "ALL"}


def test_create_driver_no_performance_log_by_default(
        monkeypatch, _patched_driver):
    # Opt-in only: the farm engine never needs the log.
    monkeypatch.delenv("GMAIL_FARM_CHROME_BIN", raising=False)
    driver = create_driver(google_contact=False)
    assert isinstance(driver, _FakeChrome)
    assert "goog:loggingPrefs" not in driver.options.to_capabilities()
