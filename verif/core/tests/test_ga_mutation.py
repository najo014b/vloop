"""Unit tests for local+havoc mutation (#8) in verif/core/ga.py."""
import random
from collections import Counter

from core import ga
from core.schema import Field, FieldKind, TransactionSchema


def _schema():
    return TransactionSchema([
        Field("reset", 0, 1, FieldKind.RESET, mutable=False),
        Field("write", 0, 1, FieldKind.CONTROL),
        Field("read", 0, 1, FieldKind.CONTROL),
        Field("data_write", 0, 255, FieldKind.DATA),
    ])


# --------------------------------------------------------------------------- #
# select_mutation_site extension point
# --------------------------------------------------------------------------- #

def test_select_mutation_site_within_bounds():
    schema = _schema()
    txns = [{} for _ in range(10)]
    rng = random.Random(0)
    for _ in range(200):
        idx = ga.select_mutation_site(schema, txns, rng, 1, 9)
        assert 1 <= idx <= 9


def test_select_mutation_site_handles_low_equal_high():
    schema = _schema()
    idx = ga.select_mutation_site(schema, [{}], random.Random(0), low=0, high=0)
    assert idx == 0


# --------------------------------------------------------------------------- #
# Havoc k-distribution (#8)
# --------------------------------------------------------------------------- #

def test_sample_havoc_k_stays_within_range():
    rng = random.Random(7)
    ks = [ga.sample_havoc_k(rng, max_k=4) for _ in range(2000)]
    assert set(ks) <= {1, 2, 3, 4}


def test_sample_havoc_k_weighted_toward_small_values():
    rng = random.Random(7)
    counts = Counter(ga.sample_havoc_k(rng, max_k=4) for _ in range(6000))
    assert counts[1] > counts[2] > counts[3] > counts[4]


def test_sample_havoc_k_max_k_one_is_always_one():
    rng = random.Random(3)
    assert all(ga.sample_havoc_k(rng, max_k=1) == 1 for _ in range(50))


def test_sample_havoc_k_respects_escalated_upper_bound():
    """The escalated max_k (stagnating niche) must be able to produce k values
    the default max_k cannot."""
    rng = random.Random(11)
    default_ks = {ga.sample_havoc_k(rng, max_k=2) for _ in range(500)}
    escalated_ks = {ga.sample_havoc_k(rng, max_k=4) for _ in range(2000)}
    assert default_ks <= {1, 2}
    assert 3 in escalated_ks or 4 in escalated_ks


# --------------------------------------------------------------------------- #
# Normalization-once-per-stack (#8)
# --------------------------------------------------------------------------- #

def test_havoc_mutate_normalizes_exactly_once_regardless_of_stack_depth(monkeypatch):
    calls = []
    orig_normalize = ga.normalize

    def counting_normalize(schema, txns):
        calls.append(1)
        return orig_normalize(schema, txns)

    monkeypatch.setattr(ga, "normalize", counting_normalize)
    monkeypatch.setattr(ga, "sample_havoc_k", lambda rng, max_k=2: 3)  # force a 3-operator stack

    schema = _schema()
    stim = ga.random_stimulus(schema, 12, "s0", random.Random(1))
    child = ga.havoc_mutate(schema, stim, rate=0.6, rng=random.Random(2), max_k=4)

    assert len(calls) == 1
    assert len(child.transactions) == len(stim.transactions)


def test_mutate_and_local_variants_each_normalize_once(monkeypatch):
    calls = []
    orig_normalize = ga.normalize

    def counting_normalize(schema, txns):
        calls.append(1)
        return orig_normalize(schema, txns)

    monkeypatch.setattr(ga, "normalize", counting_normalize)
    schema = _schema()
    stim = ga.random_stimulus(schema, 10, "s0", random.Random(4))

    ga.mutate(schema, stim, rate=0.5, rng=random.Random(5))
    assert len(calls) == 1

    calls.clear()
    variants = ga.local_variants(schema, stim, rate=1.0, rng=random.Random(6), sid_prefix="p")
    assert len(calls) == len(variants) == 3  # one normalize call per single-operator variant


# --------------------------------------------------------------------------- #
# Local variants: one per existing operator
# --------------------------------------------------------------------------- #

def test_local_variants_produce_one_per_operator_with_distinct_ids():
    schema = _schema()
    stim = ga.random_stimulus(schema, 10, "elite0", random.Random(9))
    variants = ga.local_variants(schema, stim, rate=1.0, rng=random.Random(10), sid_prefix="gen001_local")
    assert len(variants) == 3
    ids = {v.stimulus_id for v in variants}
    assert ids == {"gen001_local_reset_pulse", "gen001_local_burst", "gen001_local_point"}
    for v in variants:
        assert len(v.transactions) == len(stim.transactions)


# --------------------------------------------------------------------------- #
# Output stays within schema bounds after havoc stacking
# --------------------------------------------------------------------------- #

def test_havoc_mutate_output_respects_field_ranges():
    schema = _schema()
    stim = ga.random_stimulus(schema, 20, "s0", random.Random(21))
    rng = random.Random(22)
    for _ in range(30):
        stim = ga.havoc_mutate(schema, stim, rate=0.5, rng=rng, max_k=4)
        for txn in stim.transactions:
            for f in schema.fields:
                assert f.low <= txn[f.name] <= f.high
