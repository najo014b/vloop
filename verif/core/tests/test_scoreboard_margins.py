"""Unit tests for distance-to-failure margin extraction (#2)."""
from types import SimpleNamespace

from core.scoreboard import evaluate_margins, margin_from_threshold


# --------------------------------------------------------------------------- #
# margin_from_threshold: extraction + clamping
# --------------------------------------------------------------------------- #

def test_margin_far_from_failing_is_close_to_one():
    assert margin_from_threshold(value=0, threshold=10) == 1.0


def test_margin_at_threshold_is_zero():
    assert margin_from_threshold(value=10, threshold=10) == 0.0


def test_margin_past_threshold_clamped_to_zero_not_negative():
    assert margin_from_threshold(value=25, threshold=10) == 0.0


def test_margin_linear_between_bounds():
    assert margin_from_threshold(value=5, threshold=10) == 0.5


def test_margin_zero_threshold_edge_case():
    assert margin_from_threshold(value=-1, threshold=0) == 1.0
    assert margin_from_threshold(value=0, threshold=0) == 0.0
    assert margin_from_threshold(value=5, threshold=0) == 0.0


def test_margin_never_exceeds_unit_interval_even_with_negative_operands():
    assert 0.0 <= margin_from_threshold(value=-100, threshold=10) <= 1.0


# --------------------------------------------------------------------------- #
# evaluate_margins: per-cycle collection, min across trace
# --------------------------------------------------------------------------- #

def _adapter(checks):
    return SimpleNamespace(margin_checks=checks, golden=None, output_fields=["count"])


def test_evaluate_margins_takes_min_across_trace():
    check = lambda txn, pre, post: margin_from_threshold(post.get("count", 0), 5)
    adapter = _adapter({"OVF": check})
    transactions = [{"cycle": 0}, {"cycle": 1}, {"cycle": 2}]
    responses = [{"count": 1, "cycle": 0}, {"count": 4, "cycle": 1}, {"count": 2, "cycle": 2}]
    margins = evaluate_margins(adapter, transactions, responses)
    assert margins["OVF"] == margin_from_threshold(4, 5)  # the closest-to-failing cycle wins


def test_evaluate_margins_empty_when_no_checks_defined():
    adapter = _adapter({})
    assert evaluate_margins(adapter, [], []) == {}


def test_evaluate_margins_skips_none_returns():
    check = lambda txn, pre, post: None
    adapter = _adapter({"X": check})
    assert evaluate_margins(adapter, [{"cycle": 0}], [{"cycle": 0}]) == {}


def test_evaluate_margins_survives_a_raising_check():
    def bad_check(txn, pre, post):
        raise ValueError("boom")
    adapter = _adapter({"BAD": bad_check})
    assert evaluate_margins(adapter, [{"cycle": 0}], [{"cycle": 0}]) == {}


def test_evaluate_margins_out_of_range_result_is_clamped():
    check = lambda txn, pre, post: 5.0  # a buggy checker returning outside [0,1]
    adapter = _adapter({"X": check})
    margins = evaluate_margins(adapter, [{"cycle": 0}], [{"cycle": 0}])
    assert margins["X"] == 1.0
