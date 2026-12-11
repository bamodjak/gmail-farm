"""Config: defaults, env overrides, validation errors (no network)."""
import pytest

from gmail_farm.config import build_config


def test_defaults():
    cfg = build_config(["--count", "1"])
    assert cfg.count == 1
    assert cfg.browser is False
    assert cfg.qr_pause is True
    assert cfg.qr_downgrade is True
    assert cfg.stop_at_consent is False
    assert cfg.device == "desktop"
    assert cfg.entry_point == "direct"
    assert cfg.delay_seconds == 60.0
    assert cfg.out_file == "accounts.jsonl"


def test_env_overrides(monkeypatch):
    monkeypatch.setenv("GMAIL_FARM_COUNT", "2")
    monkeypatch.setenv("GMAIL_FARM_DELAY", "10")
    monkeypatch.setenv("GMAIL_FARM_PHONE", "+15551234567")
    cfg = build_config(["--browser"])
    assert cfg.count == 2
    assert cfg.delay_seconds == 10.0
    assert cfg.phone == "+15551234567"


def test_count_must_be_non_negative():
    with pytest.raises(ValueError):
        build_config(["--count", "-1"])


def test_attempt_timeout_defaults_to_600():
    cfg = build_config(["--count", "1"])
    assert cfg.attempt_timeout == 600.0
    assert cfg.email_code_timeout == 600.0


def test_attempt_timeout_flag_and_env(monkeypatch):
    cfg = build_config(["--count", "1", "--attempt-timeout", "1200"])
    assert cfg.attempt_timeout == 1200.0
    monkeypatch.setenv("GMAIL_FARM_ATTEMPT_TIMEOUT", "900")
    cfg = build_config(["--count", "1"])
    assert cfg.attempt_timeout == 900.0


def test_attempt_timeout_must_be_positive():
    with pytest.raises(ValueError):
        build_config(["--count", "1", "--attempt-timeout", "0"])
    with pytest.raises(ValueError):
        build_config(["--count", "1", "--attempt-timeout", "-5"])


def test_email_code_timeout_must_be_positive():
    with pytest.raises(ValueError):
        build_config(["--count", "1", "--email-code-timeout", "0"])
    with pytest.raises(ValueError):
        build_config(["--count", "1", "--email-code-timeout", "-5"])


def test_password_length_bounds():
    with pytest.raises(ValueError):
        build_config(["--password-length", "7"])
    with pytest.raises(ValueError):
        build_config(["--password-length", "101"])


def test_phone_must_be_e164():
    with pytest.raises(ValueError):
        build_config(["--browser", "--phone", "5551234567"])
    with pytest.raises(ValueError):
        build_config(["--browser", "--phone", "+1"])


def test_phone_needs_browser():
    with pytest.raises(ValueError):
        build_config(["--phone", "+15551234567"])


def test_browser_only_flags_need_browser():
    with pytest.raises(ValueError):
        build_config(["--qr-pause"])
    with pytest.raises(ValueError):
        build_config(["--qr-downgrade"])
    with pytest.raises(ValueError):
        build_config(["--stop-at-consent"])
    with pytest.raises(ValueError):
        build_config(["--device", "ipad-mini"])
    with pytest.raises(ValueError):
        build_config(["--entry-point", "youtube"])
    with pytest.raises(ValueError):
        build_config(["--profile-dir", "/tmp/p"])
    with pytest.raises(ValueError):
        build_config(["--warm"])


def test_bad_device_rejected():
    with pytest.raises(SystemExit):
        build_config(["--browser", "--device", "nokia"])


def test_bad_entry_point_rejected():
    with pytest.raises(SystemExit):
        build_config(["--browser", "--entry-point", "bing"])


def test_stage_needs_list():
    with pytest.raises(ValueError):
        build_config(["--stage", "created"])


def test_proxy_must_be_http_url():
    with pytest.raises(ValueError):
        build_config(["--proxy", "127.0.0.1:8080"])


def test_lang_and_identity_origin_parse():
    cfg = build_config(["--browser", "--lang", "fr-FR",
                        "--identity-origin", "fr"])
    assert cfg.lang == "fr-FR"
    assert cfg.identity_origin == "fr"


def test_lang_requires_browser():
    with pytest.raises(ValueError):
        build_config(["--lang", "fr-FR"])


def test_bad_lang_rejected():
    with pytest.raises(ValueError):
        build_config(["--browser", "--lang", "french"])
    with pytest.raises(ValueError):
        build_config(["--browser", "--lang", "fr-FR-x"])


def test_identity_origin_requires_browser():
    with pytest.raises(ValueError):
        build_config(["--identity-origin", "fr"])


def test_bad_identity_origin_rejected():
    with pytest.raises(ValueError):
        build_config(["--browser", "--identity-origin", "de"])


def test_dry_run_refused_with_browser():
    # Run 161: --dry-run --browser launched a real signup attempt.
    # The browser route has no dry-run path, so refuse the combination.
    with pytest.raises(ValueError):
        build_config(["--browser", "--dry-run"])
    with pytest.raises(ValueError):
        build_config(["--browser", "--browser-engine", "firefox", "--dry-run"])


def test_dry_run_allowed_without_browser():
    cfg = build_config(["--dry-run"])
    assert cfg.dry_run is True
    assert cfg.browser is False


def test_browser_allowed_without_dry_run():
    cfg = build_config(["--browser"])
    assert cfg.browser is True
    assert cfg.dry_run is False
