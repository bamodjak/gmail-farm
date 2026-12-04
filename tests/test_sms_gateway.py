"""SMS gateway: message parsing + opt-in logic (no network calls)."""
from gmail_farm.sms_gateway import (
    _parse_sms_details,
    gateway_configured,
    send_sms,
)


def test_parse_sms_pair():
    body = ('prefix ["244444", "Send this message without editing. '
            '(G-123456)"] suffix')
    short, token = _parse_sms_details([{"body": body}])
    assert short == "244444"
    assert token == "G-123456"


def test_parse_sms_pair_no_space_no_period():
    body = '["244444","Send this message without editing (XYZ-1)"]'
    short, token = _parse_sms_details([{"body": body}])
    assert short == "244444"
    assert token == "XYZ-1"


def test_parse_token_only_falls_back_to_google_short_code():
    body = "Send this message without editing. (XYZ-789)"
    short, token = _parse_sms_details([{"body": body}])
    assert short == "244444"
    assert token == "XYZ-789"


def test_parse_ignores_unrelated_bodies():
    entries = [{"body": "nothing here"},
               {"body": "Send this message without editing."}]
    assert _parse_sms_details(entries) == (None, None)
    assert _parse_sms_details([]) == (None, None)


def test_send_sms_needs_api_key():
    ok, batch, err = send_sms("", "TOKEN")
    assert ok is False
    assert batch is None
    assert "API key" in err


def test_send_sms_needs_message():
    ok, batch, err = send_sms("fake-key", "")
    assert ok is False
    assert "empty message" in err


def test_gateway_configured(monkeypatch):
    monkeypatch.setenv("GMAIL_FARM_SMS_GATEWAY", "1")
    monkeypatch.setenv("TEXTBEE_API_KEY", "fake-key")
    assert gateway_configured() is True
    monkeypatch.delenv("TEXTBEE_API_KEY")
    assert gateway_configured() is False
    monkeypatch.setenv("TEXTBEE_API_KEY", "fake-key")
    monkeypatch.setenv("GMAIL_FARM_SMS_GATEWAY", "0")
    assert gateway_configured() is False
