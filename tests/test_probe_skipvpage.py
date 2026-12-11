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
