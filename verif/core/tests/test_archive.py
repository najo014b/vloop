"""
Unit tests for the MAP-Elites-style bug-signature archive (verif/core/archive.py).

These operate on plain eval_result dicts (score/mismatches/fitness/stimulus)
rather than real Stimulus objects - the archive itself is agnostic to what
"stimulus" holds, so a sentinel string is enough to check identity.
"""
import random

from core.archive import BASELINE_NICHE, MISC_NICHE, Archive, bug_signature, signatures_for


def _violation(bin_id="B1", vtype="post_assert_fail", cycle=0):
    return {"bin": bin_id, "type": vtype, "cycle": cycle}


def _bug_result(score, fitness, violation=None, stimulus="s"):
    return {"score": score, "fitness": fitness, "mismatches": [violation or _violation()], "stimulus": stimulus}


def _baseline_result(score, fitness, margins=None, stimulus="s"):
    return {"score": score, "fitness": fitness, "mismatches": [], "margins": margins or {}, "stimulus": stimulus}


# --------------------------------------------------------------------------- #
# Bug signatures
# --------------------------------------------------------------------------- #

def test_signature_is_deterministic_for_identical_violations():
    v = _violation("B6", "post_assert_fail", cycle=10)
    assert bug_signature(v) == bug_signature(dict(v))


def test_signature_differs_across_assertion_id_checker_or_cycle_bucket():
    base = bug_signature(_violation("B6", "post_assert_fail", cycle=0))
    diff_bin = bug_signature(_violation("B7", "post_assert_fail", cycle=0))
    diff_type = bug_signature(_violation("B6", "assertion_error", cycle=0))
    diff_far_cycle = bug_signature(_violation("B6", "post_assert_fail", cycle=64))
    assert len({base, diff_bin, diff_type, diff_far_cycle}) == 4


def test_signature_same_within_one_cycle_bucket():
    a = bug_signature(_violation("B6", "post_assert_fail", cycle=0), bucket_size=8)
    b = bug_signature(_violation("B6", "post_assert_fail", cycle=7), bucket_size=8)
    assert a == b


def test_signatures_for_dedupes_multiple_violations_same_bug():
    v = _violation("B6")
    assert signatures_for([v, dict(v)]) == {bug_signature(v)}


# --------------------------------------------------------------------------- #
# New-signature detection (#1) and baseline routing
# --------------------------------------------------------------------------- #

def test_new_signature_true_on_first_sighting():
    archive = Archive()
    info = archive.classify(_bug_result(3.0, 3.0))
    assert not info.is_baseline
    assert info.new_signature is True


def test_new_signature_false_once_archived():
    archive = Archive()
    v = _violation("B6")
    first = _bug_result(3.0, 3.0, v)
    archive.commit(first, archive.classify(first))

    second = _bug_result(1.0, 1.0, v)
    info = archive.classify(second)
    assert info.new_signature is False


def test_zero_mismatch_individual_routes_to_baseline_niche():
    archive = Archive()
    info = archive.classify(_baseline_result(5.0, -5.0))
    assert info.is_baseline
    assert info.signatures == {BASELINE_NICHE}


# --------------------------------------------------------------------------- #
# Per-niche elite replacement (#5)
# --------------------------------------------------------------------------- #

def test_elite_replaced_only_when_fitness_beats_current():
    archive = Archive()
    v = _violation("B6")
    weak = _bug_result(3.0, 3.0, v, "weak")
    archive.commit(weak, archive.classify(weak))
    sig = bug_signature(v)
    assert archive.niches[sig].elite is weak

    worse = _bug_result(1.0, 2.0, v, "worse")
    archive.commit(worse, archive.classify(worse))
    assert archive.niches[sig].elite is weak  # not replaced: lower fitness

    better = _bug_result(9.0, 5.0, v, "better")
    archive.commit(better, archive.classify(better))
    assert archive.niches[sig].elite is better  # replaced: higher fitness


def test_elite_replacement_creates_new_niche_automatically():
    archive = Archive()
    v = _violation("B9")
    assert bug_signature(v) not in archive.niches
    r = _bug_result(2.0, 2.0, v)
    archive.commit(r, archive.classify(r))
    assert bug_signature(v) in archive.niches
    assert archive.niches[bug_signature(v)].elite is r


def test_diversity_breaks_exact_fitness_ties():
    archive = Archive()
    v = _violation("B6")
    sig = bug_signature(v)

    first = _bug_result(3.0, 3.0, v, "first")
    archive.commit(first, archive.classify(first), diversity=0.1)

    less_diverse_tie = _bug_result(3.0, 3.0, v, "less_diverse")
    archive.commit(less_diverse_tie, archive.classify(less_diverse_tie), diversity=0.05)
    assert archive.niches[sig].elite is first

    more_diverse_tie = _bug_result(3.0, 3.0, v, "more_diverse")
    archive.commit(more_diverse_tie, archive.classify(more_diverse_tie), diversity=0.5)
    assert archive.niches[sig].elite is more_diverse_tie


def test_baseline_fitness_inversion_lower_coverage_ranks_as_elite():
    """Sanity check that the archive itself is direction-agnostic: whichever
    fitness qd.compute_fitness() hands it (already inverted for baseline) wins
    the niche, regardless of the raw score ordering."""
    archive = Archive()
    thorough_but_safe = _baseline_result(score=9.0, fitness=-9.0 + 0.05, stimulus="safe")
    sparse_but_near_miss = _baseline_result(score=1.0, fitness=-1.0 + 0.45, stimulus="near_miss")

    archive.commit(thorough_but_safe, archive.classify(thorough_but_safe))
    archive.commit(sparse_but_near_miss, archive.classify(sparse_but_near_miss))
    assert archive.niches[BASELINE_NICHE].elite["stimulus"] == "near_miss"


# --------------------------------------------------------------------------- #
# Weighted parent sampling (#6) and baseline quota (#6)
# --------------------------------------------------------------------------- #

def test_weighted_sampling_favors_thinly_visited_niches():
    archive = Archive(visit_cap=20)
    sig_a = bug_signature(_violation("A"))
    sig_b = bug_signature(_violation("B"))
    ra = _bug_result(1.0, 1.0, _violation("A"), "stimA")
    rb = _bug_result(1.0, 1.0, _violation("B"), "stimB")
    archive.commit(ra, archive.classify(ra))
    archive.commit(rb, archive.classify(rb))

    for _ in range(15):
        archive.niches[sig_a].bump_visit(archive.visit_cap)  # A visited heavily, B barely

    rng = random.Random(42)
    picks = archive.sample_parents(2000, rng, baseline_quota=0.0)
    count_a = sum(1 for sig, _ in picks if sig == sig_a)
    count_b = sum(1 for sig, _ in picks if sig == sig_b)
    assert count_b > count_a


def test_baseline_quota_enforced_even_when_heavily_visited():
    archive = Archive(visit_cap=20)
    baseline_r = _baseline_result(10.0, -10.0, stimulus="base")
    archive.commit(baseline_r, archive.classify(baseline_r))
    for _ in range(100):
        archive.niches[BASELINE_NICHE].bump_visit(archive.visit_cap)  # weight decays to the floor

    bug_r = _bug_result(1.0, 1.0, _violation("X"), "bug")
    archive.commit(bug_r, archive.classify(bug_r))

    rng = random.Random(1)
    picks = archive.sample_parents(100, rng, baseline_quota=0.2)
    baseline_count = sum(1 for sig, _ in picks if sig == BASELINE_NICHE)
    assert baseline_count >= 20


def test_sample_parents_returns_nothing_from_empty_archive():
    archive = Archive()
    assert archive.sample_parents(5, random.Random(0)) == []


# --------------------------------------------------------------------------- #
# Per-niche stagnation independence (#9)
# --------------------------------------------------------------------------- #

def test_per_niche_patience_counters_are_independent():
    archive = Archive()
    v1, v2 = _violation("A"), _violation("B")
    sig1, sig2 = bug_signature(v1), bug_signature(v2)
    r1 = _bug_result(1.0, 1.0, v1, "s1")
    r2 = _bug_result(1.0, 1.0, v2, "s2")
    archive.commit(r1, archive.classify(r1))
    archive.commit(r2, archive.classify(r2))

    # Next generation: only niche 1 improves.
    r1b = _bug_result(2.0, 2.0, v1, "s1b")
    touched = archive.commit(r1b, archive.classify(r1b))
    archive.end_generation(touched)

    assert archive.niches[sig1].gens_since_improvement == 0
    assert archive.niches[sig2].gens_since_improvement == 1

    # Another generation: neither improves.
    archive.end_generation(set())
    assert archive.niches[sig1].gens_since_improvement == 1
    assert archive.niches[sig2].gens_since_improvement == 2


# --------------------------------------------------------------------------- #
# Archive size cap (#10)
# --------------------------------------------------------------------------- #

def test_archive_cap_buckets_overflow_into_misc():
    archive = Archive(max_niches=2)
    for i in range(4):
        r = _bug_result(float(i), float(i), _violation(f"B{i}"), f"s{i}")
        archive.commit(r, archive.classify(r))

    archive.end_generation(set())  # age every niche so bucketing has something to pick from
    archive.cap_size()

    assert len(archive.bug_niches) <= archive.max_niches
    assert MISC_NICHE in archive.niches


def test_archive_cap_keeps_best_fitness_elite_in_misc():
    archive = Archive(max_niches=1)
    weak = _bug_result(1.0, 1.0, _violation("B1"), "weak")
    strong = _bug_result(9.0, 9.0, _violation("B2"), "strong")
    archive.commit(weak, archive.classify(weak))
    archive.commit(strong, archive.classify(strong))
    archive.end_generation(set())

    archive.cap_size()
    assert len(archive.bug_niches) == 1
    # whichever niche stayed independent, MISC should hold the elite that got bucketed
    misc = archive.niches[MISC_NICHE]
    assert misc.elite is not None
