"""Unit tests for probe_skipvpage.classify_skipvpage_probe (pure, no browser)."""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from probe_skipvpage import classify_skipvpage_probe  # noqa: E402


def test_created_is_breakthrough():
    v = classify_skipvpage_probe("created", "account home reached",
                                 "ABC")
    assert v["verdict"] == "SKIP_AFFORDANCE"
    assert v["variants_requested"] == "ABC"


def test_plain_phone_wall_is_same_wall():
    v = classify_skipvpage_probe(
        "phone_verification",
        "consent page: Send SMS clicked, verify page Try Again only",
        "BC")
    assert v["verdict"] == "SAME_WALL"
    assert v["affordance_marker"] == ""


def test_skip_word_in_detail_is_affordance():
    v = classify_skipvpage_probe(
        "phone_verification",
        "phone step offered a Skip link under the number field", "A")
    assert v["verdict"] == "SKIP_AFFORDANCE"
    assert v["affordance_marker"] == "skip"


def test_recovery_email_in_detail_is_affordance():
    v = classify_skipvpage_probe(
        "phone_verification",
        "recovery email field offered instead of phone", "B")
    assert v["verdict"] == "SKIP_AFFORDANCE"
    assert v["affordance_marker"] == "recovery email"


# --- "skip" false positives (helper 514, Dec 11 2026) ---------------
# The old bare-substring "skip" match fired on all of these. The
# classifier now requires a standalone "skip" in an affirmative
# context (see _skip_affordance in probe_skipvpage.py).

def test_skip_failed_sentence_is_not_affordance():
    v = classify_skipvpage_probe(
        "phone_verification", "the skip failed", "ABC")
    assert v["verdict"] == "SAME_WALL"
    assert v["affordance_marker"] == ""


def test_skipped_word_is_not_affordance():
    v = classify_skipvpage_probe(
        "phone_verification",
        "skipped — consent page, Send SMS clicked, Try Again only",
        "BC")
    assert v["verdict"] == "SAME_WALL"
    assert v["affordance_marker"] == ""


def test_skipvpage_had_no_effect_is_not_affordance():
    v = classify_skipvpage_probe(
        "phone_verification",
        "skipvpage had no effect; same QR wall", "A")
    assert v["verdict"] == "SAME_WALL"
    assert v["affordance_marker"] == ""


def test_skip_present_false_is_not_affordance():
    # Real anchor-branch detail shape (browser.py:4288):
    # the page itself reported no skip control.
    v = classify_skipvpage_probe(
        "phone_verification",
        "(page: https://accounts.google.com/signup/v2/webcreateaccount "
        "| skip_present=False | phone field present)", "ABC")
    assert v["verdict"] == "SAME_WALL"
    assert v["affordance_marker"] == ""


def test_no_skip_button_is_not_affordance():
    v = classify_skipvpage_probe(
        "phone_verification",
        "no skip button found on the consent page", "ABC")
    assert v["verdict"] == "SAME_WALL"
    assert v["affordance_marker"] == ""


def test_skip_button_did_nothing_is_not_affordance():
    # Found but inert: per _try_skip_phone's contract a click that
    # changes nothing is not a skip.
    v = classify_skipvpage_probe(
        "phone_verification",
        "skip button did nothing when clicked", "ABC")
    assert v["verdict"] == "SAME_WALL"
    assert v["affordance_marker"] == ""


def test_skipvpage_probe_log_line_is_not_affordance():
    v = classify_skipvpage_probe(
        "phone_verification",
        "skipvpage probe B-crossflow: landed on same QR wall", "B")
    assert v["verdict"] == "SAME_WALL"
    assert v["affordance_marker"] == ""


# --- "skip" true positives (structural signal still fires) -----------

def test_skip_button_visible_is_affordance():
    v = classify_skipvpage_probe(
        "phone_verification",
        "Skip button visible on the phone page", "A")
    assert v["verdict"] == "SKIP_AFFORDANCE"
    assert v["affordance_marker"] == "skip"


def test_skip_clicked_with_advance_is_affordance():
    # Real anchor-branch detail shape (browser.py:4282): the skip
    # was clicked AND the page advanced.
    v = classify_skipvpage_probe(
        "phone_verification",
        "skip clicked (skip_present=True): page advanced to ToS", "ABC")
    assert v["verdict"] == "SKIP_AFFORDANCE"
    assert v["affordance_marker"] == "skip"


def test_skip_present_true_is_affordance():
    v = classify_skipvpage_probe(
        "phone_verification",
        "phone step url=... skip_present=True", "ABC")
    assert v["verdict"] == "SKIP_AFFORDANCE"
    assert v["affordance_marker"] == "skip"


def test_quoted_skip_label_is_affordance():
    v = classify_skipvpage_probe(
        "phone_verification",
        "'Skip' link found on the verify page", "B")
    assert v["verdict"] == "SKIP_AFFORDANCE"
    assert v["affordance_marker"] == "skip"


def test_blocked_is_other_not_wall_verdict():
    v = classify_skipvpage_probe("blocked", "unknownerror", "ABC")
    assert v["verdict"] == "OTHER"


def test_error_is_other():
    v = classify_skipvpage_probe("error", "driver crashed", "C")
    assert v["verdict"] == "OTHER"


def test_empty_detail_does_not_crash():
    v = classify_skipvpage_probe("phone_verification", "", "ABC")
    assert v["verdict"] == "SAME_WALL"


def test_verdict_records_variants_fired():
    # G2 (run 516): the verdict must record what fired, not only
    # what was requested — a SAME_WALL with B/C unfired means the
    # flag never ran.
    v = classify_skipvpage_probe(
        "phone_verification",
        "consent page: Send SMS clicked, verify page Try Again only",
        "ABC", "A")
    assert v["verdict"] == "SAME_WALL"
    assert v["variants_requested"] == "ABC"
    assert v["variants_fired"] == "A"


def test_variants_fired_defaults_to_empty():
    v = classify_skipvpage_probe("phone_verification", "needs phone",
                                 "ABC")
    assert v["variants_fired"] == ""


def test_run_probe_driver_failure_emits_other_verdict(monkeypatch, tmp_path):
    """M4: a driver-build failure still emits an OTHER verdict JSON
    instead of a bare traceback."""
    import guard_gates
    import gmail_farm.browser as browser_mod
    import probe_skipvpage

    monkeypatch.setattr(guard_gates, "enforce_gates", lambda: None)

    def _boom(*args, **kwargs):
        raise RuntimeError("chromedriver mismatch")

    monkeypatch.setattr(browser_mod, "create_account", _boom)
    verdict = probe_skipvpage.run_probe(
        "A", headless=True, timeout=60, profile_dir=None,
        dump_dir=str(tmp_path))
    assert verdict["verdict"] == "OTHER"
    assert "driver build failed" in verdict["detail"]
    assert verdict["variants_fired"] == ""
    assert verdict["probe"] == "skipvpage"
