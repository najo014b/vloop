"""
Tests for the coverage-bin selection policy in ``verif.bin_tracker``.

Policy under test (see docstrings in ``verif/bin_tracker.py``):
  1. Never-hit ("unexplored") bins are always selected before any bin
     that has already been hit at least once.
  2. Once a bin has been hit, it stays eligible for future selection only
     while its clean-hit success rate is strictly below 0.5.
  3. Among bins of equal exploration status, selection is round-robin by
     lowest LLM-exposure count, with canonical bin order as the final
     deterministic tie-break.
  4. ``focus_override`` only pins bins that are already eligible
     (``active_bins``); it cannot resurrect a well-covered bin, and when
     unset the exploration policy runs unmodified.
"""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from verif.bin_tracker import BinSelector, BinSuccessTracker

ALL_13 = [f"B{i}" for i in range(1, 14)]


def make_tracker(tmp_path: Path) -> BinSuccessTracker:
    return BinSuccessTracker(path=tmp_path / "bin_success_rates.json")


def hit(tracker: BinSuccessTracker, bin_id: str, total: int, clean: int) -> None:
    """Record ``total`` hits on ``bin_id`` with ``clean`` of them clean."""
    for i in range(total):
        mismatches = [] if i < clean else ["mismatch"]
        tracker.record_evaluation({bin_id: True}, mismatches)


def run_generation(
    tracker: BinSuccessTracker,
    selector: BinSelector,
    all_bins: list[str] = ALL_13,
    focus_override=None,
) -> list[str]:
    """Mimic LLMStimulusGenerator._target_bins for one selection round."""
    active = tracker.active_bins(all_bins, threshold=0.5)
    unexplored = set(tracker.unexplored_bins(all_bins))
    return selector.select(active, unexplored_bins=unexplored, focus_override=focus_override)


# ---------------------------------------------------------------------
# 1. All bins initially unexplored
# ---------------------------------------------------------------------

def test_all_unexplored_selects_by_canonical_order(tmp_path):
    tracker = make_tracker(tmp_path)
    selector = BinSelector(ALL_13, batch_size=4)

    selected = run_generation(tracker, selector)

    assert selected == ["B1", "B2", "B3", "B4"]


# ---------------------------------------------------------------------
# 2. Exploration across multiple generations
# ---------------------------------------------------------------------

def test_exploration_walks_through_all_bins_before_repeating(tmp_path):
    """
    With no hits ever recorded (a pure "which bins have been shown" probe),
    every bin stays unexplored, so the walk simply marches through
    canonical order in fixed-size batches - never repeating early.
    """
    tracker = make_tracker(tmp_path)
    selector = BinSelector(ALL_13, batch_size=4)

    gen1 = run_generation(tracker, selector)
    gen2 = run_generation(tracker, selector)
    gen3 = run_generation(tracker, selector)
    gen4 = run_generation(tracker, selector)

    assert gen1 == ["B1", "B2", "B3", "B4"]
    assert gen2 == ["B5", "B6", "B7", "B8"]
    assert gen3 == ["B9", "B10", "B11", "B12"]
    # B13 was never shown (exposure 0), so it still wins the unexplored
    # group's round-robin; the rest of the (still unexplored) batch fills
    # in by lowest exposure / canonical order, i.e. B1-B3 (not B4-B12,
    # which are tied at the same exposure but lose the canonical tie-break).
    assert gen4 == ["B13", "B1", "B2", "B3"]


def test_generation1_exact_scenario_from_spec(tmp_path):
    """Reproduce the 'Important example' from the task description."""
    tracker = make_tracker(tmp_path)
    selector = BinSelector(ALL_13, batch_size=4)

    # Generation 1 selects and "runs" B1-B4.
    gen1 = run_generation(tracker, selector)
    assert gen1 == ["B1", "B2", "B3", "B4"]

    hit(tracker, "B1", total=5, clean=4)  # 80%
    hit(tracker, "B2", total=5, clean=2)  # 40%
    hit(tracker, "B3", total=5, clean=3)  # 60%
    hit(tracker, "B4", total=5, clean=1)  # 20%

    gen2 = run_generation(tracker, selector)
    assert gen2 == ["B5", "B6", "B7", "B8"]

    # These four get evaluated too and come back well-covered, so by the
    # time generation 4 runs, the only "still needs work" bins left are
    # B2/B4 (explored-but-failing) and whatever has never been hit at all.
    for b in ("B5", "B6", "B7", "B8"):
        hit(tracker, b, total=5, clean=5)  # 100%

    gen3 = run_generation(tracker, selector)
    assert gen3 == ["B9", "B10", "B11", "B12"]

    for b in ("B9", "B10", "B11", "B12"):
        hit(tracker, b, total=5, clean=5)  # 100%

    gen4 = run_generation(tracker, selector)
    # B13 is the only remaining never-hit bin; B2 (40%) and B4 (20%) are
    # explored-but-failing and eligible again, B1 (80%) and B3 (60%) are
    # well-covered (>= 0.5) and must not reappear.
    assert gen4[0] == "B13"
    assert set(gen4) == {"B13", "B2", "B4"}
    assert "B1" not in gen4
    assert "B3" not in gen4


# ---------------------------------------------------------------------
# 3. Success rate thresholds
# ---------------------------------------------------------------------

def test_success_rate_below_50pct_remains_eligible(tmp_path):
    tracker = make_tracker(tmp_path)
    hit(tracker, "B1", total=10, clean=4)  # 40%
    active = tracker.active_bins(["B1"], threshold=0.5)
    assert active == ["B1"]


def test_success_rate_exactly_50pct_is_excluded(tmp_path):
    tracker = make_tracker(tmp_path)
    hit(tracker, "B1", total=10, clean=5)  # exactly 50%
    active = tracker.active_bins(["B1"], threshold=0.5)
    assert active == []


def test_success_rate_above_50pct_is_excluded(tmp_path):
    tracker = make_tracker(tmp_path)
    hit(tracker, "B1", total=10, clean=7)  # 70%
    active = tracker.active_bins(["B1"], threshold=0.5)
    assert active == []


# ---------------------------------------------------------------------
# 4. Mixed unexplored + failing bins
# ---------------------------------------------------------------------

def test_unexplored_bins_rank_ahead_of_failing_explored_bins(tmp_path):
    """
    Even if an explored-but-failing bin happens to have LOWER exposure
    than an unexplored bin (e.g. it was hit "for free" via GA mutation
    without ever being selected), the unexplored bin must still win.
    This is the scenario the old exposure-only sort got wrong.
    """
    tracker = make_tracker(tmp_path)
    selector = BinSelector(["B1", "B2"], batch_size=1)

    # B1 was hit via mutation/crossover without ever going through the
    # selector, so its exposure stays 0 - identical to B2's exposure.
    hit(tracker, "B1", total=4, clean=1)  # 25%, explored
    # B2 has never been hit: unexplored.

    active = tracker.active_bins(["B1", "B2"], threshold=0.5)
    unexplored = set(tracker.unexplored_bins(["B1", "B2"]))
    assert unexplored == {"B2"}

    selected = selector.select(active, unexplored_bins=unexplored)
    assert selected == ["B2"]


def test_exposure_and_hits_are_tracked_independently(tmp_path):
    """A bin shown to the LLM but never hit must still count as unexplored."""
    tracker = make_tracker(tmp_path)
    selector = BinSelector(["B1", "B2"], batch_size=1)

    selected = selector.select(["B1", "B2"], unexplored_bins={"B1", "B2"})
    assert selected == ["B1"]  # B1 shown, exposure=1, but never hit

    # B1 has exposure but zero hits -> still unexplored -> still outranks
    # nothing here since B2 is also unexplored, but exposure fairness
    # correctly demotes B1 below B2 now.
    unexplored = set(tracker.unexplored_bins(["B1", "B2"]))
    assert unexplored == {"B1", "B2"}
    selected2 = selector.select(["B1", "B2"], unexplored_bins=unexplored)
    assert selected2 == ["B2"]


# ---------------------------------------------------------------------
# 5. Round-robin fairness after full exploration
# ---------------------------------------------------------------------

def test_round_robin_fairness_among_failing_bins(tmp_path):
    tracker = make_tracker(tmp_path)
    bins = ["B1", "B2", "B3"]
    selector = BinSelector(bins, batch_size=1)

    for b in bins:
        hit(tracker, b, total=4, clean=1)  # all 25%, all explored

    unexplored = set()  # none left
    seen = []
    for _ in range(6):
        active = tracker.active_bins(bins, threshold=0.5)
        selected = selector.select(active, unexplored_bins=unexplored)
        seen.extend(selected)

    # Lower exposure preferred, canonical order as tie-break -> a clean
    # round-robin cycle: B1,B2,B3,B1,B2,B3
    assert seen == ["B1", "B2", "B3", "B1", "B2", "B3"]


def test_lower_exposure_preferred_over_higher(tmp_path):
    selector = BinSelector(["B1", "B2", "B3"], batch_size=1)
    # Manually bump B1's exposure so it should be deprioritized.
    selector._exposure["B1"] = 5

    selected = selector.select(["B1", "B2", "B3"], unexplored_bins=set())
    assert selected == ["B2"]


# ---------------------------------------------------------------------
# 6. focus_override
# ---------------------------------------------------------------------

def test_focus_override_pins_bin_ahead_of_policy(tmp_path):
    selector = BinSelector(ALL_13, batch_size=4)
    selected = selector.select(ALL_13, unexplored_bins=set(ALL_13), focus_override={"B9"})
    assert selected[0] == "B9"
    assert len(selected) == 4


def test_focus_override_cannot_resurrect_well_covered_bin(tmp_path):
    """focus_override can only pin bins already in active_bins."""
    tracker = make_tracker(tmp_path)
    hit(tracker, "B1", total=10, clean=9)  # 90%, well covered
    active = tracker.active_bins(ALL_13, threshold=0.5)
    assert "B1" not in active

    selector = BinSelector(ALL_13, batch_size=4)
    selected = selector.select(active, unexplored_bins=set(active), focus_override={"B1"})
    assert "B1" not in selected


def test_no_focus_override_leaves_policy_unmodified(tmp_path):
    """Default (no focus_override) must reproduce the plain exploration order."""
    tracker = make_tracker(tmp_path)
    selector = BinSelector(ALL_13, batch_size=4)

    with_none = run_generation(tracker, selector, focus_override=None)
    assert with_none == ["B1", "B2", "B3", "B4"]


# ---------------------------------------------------------------------
# 7. Batch sizes smaller / larger than the number of active bins
# ---------------------------------------------------------------------

def test_batch_size_smaller_than_active_bins(tmp_path):
    selector = BinSelector(ALL_13, batch_size=2)
    selected = selector.select(ALL_13, unexplored_bins=set(ALL_13))
    assert selected == ["B1", "B2"]


def test_batch_size_larger_than_active_bins(tmp_path):
    small = ["B1", "B2", "B3"]
    selector = BinSelector(small, batch_size=10)
    selected = selector.select(small, unexplored_bins=set(small))
    assert selected == ["B1", "B2", "B3"]  # capped at available bins


def test_batch_size_larger_than_active_bins_with_focus_override(tmp_path):
    small = ["B1", "B2", "B3"]
    selector = BinSelector(small, batch_size=10)
    selected = selector.select(small, unexplored_bins=set(small), focus_override={"B2"})
    assert selected[0] == "B2"
    assert set(selected) == {"B1", "B2", "B3"}


# ---------------------------------------------------------------------
# BinSuccessTracker basics used by the policy
# ---------------------------------------------------------------------

def test_is_explored_and_unexplored_bins(tmp_path):
    tracker = make_tracker(tmp_path)
    hit(tracker, "B1", total=1, clean=1)

    assert tracker.is_explored("B1") is True
    assert tracker.is_explored("B2") is False
    assert tracker.unexplored_bins(["B1", "B2"]) == ["B2"]


def test_success_rate_persists_across_tracker_instances(tmp_path):
    path = tmp_path / "bin_success_rates.json"
    t1 = BinSuccessTracker(path=path)
    hit(t1, "B1", total=4, clean=1)
    t1.save()

    t2 = BinSuccessTracker(path=path)
    assert t2.success_rate("B1") == pytest.approx(0.25)
    assert t2.is_explored("B1") is True
