"""Unit tests for the binary bug-fitness function (verif/core/qd.py)."""
from core.archive import ArchiveInfo
from core.qd import compute_fitness

BASELINE_INFO = ArchiveInfo(is_baseline=True, signatures={"__baseline__"},
                            new_signature=False, beats_elite_on_score=True)

BUG_INFO = ArchiveInfo(is_baseline=False, signatures={"sigA"},
                       new_signature=True, beats_elite_on_score=True)


def test_mismatch_present_is_fit():
    r = {"score": 0.0, "mismatches": [{"type": "post_assert_fail"}]}
    assert compute_fitness(r, BUG_INFO) == 1.0


def test_no_mismatches_is_unfit_regardless_of_score():
    r = {"score": 9.0, "mismatches": []}
    assert compute_fitness(r, BASELINE_INFO) == 0.0


def test_missing_mismatches_key_treated_as_unfit():
    r = {"score": 5.0}
    assert compute_fitness(r, BASELINE_INFO) == 0.0


def test_multiple_mismatches_still_just_fit_not_scaled():
    single = {"score": 1.0, "mismatches": [{"type": "a"}]}
    multi = {"score": 1.0, "mismatches": [{"type": "a"}, {"type": "b"}, {"type": "c"}]}
    assert compute_fitness(single, BUG_INFO) == compute_fitness(multi, BUG_INFO) == 1.0


def test_score_untouched_for_reporting():
    """`score` passed through fitness computation must not itself be mutated -
    only fitness (a separate field) is affected."""
    r = {"score": 4.0, "mismatches": [{"type": "a"}]}
    compute_fitness(r, BUG_INFO)
    assert r["score"] == 4.0
