"""Tests for the ChromeDriver version pin (run 515).

Offline only: fake drivers, no browser, no Google contact. The pin
exists because a bare ChromeDriverManager() resolves LATEST stable
(159), which mismatches a pinned chrome-for-testing binary
(158.0.8127.36) and fails session creation with HTTP 500 — proven
live Dec 11 12:50 CET (gmail-farm.log 11:50:53 UTC).
"""

import stat

import pytest

from gmail_farm.browser import (
    _installed_chrome_version,
    _version_number,
    create_driver,
)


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
