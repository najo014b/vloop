"""
Tests for the strategy-comparison arms.

Two jobs:
  1. every strategy proposes a well-formed population of the right size,
     across two generations, with mocked fitness and coverage;
  2. verif/core/ga.py's public signatures are unchanged - the experiment
     imports those functions rather than copying them, so a signature
     drift would silently change what the "ga" arm measures.
"""

from __future__ import annotations

import inspect
import random
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
for _p in (ROOT / "verif", ROOT / "rtl_dir", ROOT / "software_model",
           ROOT / "testbench"):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

from core import ga                                # noqa: E402
from core.adapter import load_adapter              # noqa: E402
from core.strategies import build, encoding        # noqa: E402

POPULATION = 4
GENERATIONS = 2

@pytest.fixture(scope="module")
def adapter():
    return load_adapter(str(ROOT / "verif" / "duts" / "fifo"))

@pytest.fixture
def rng():
    return random.Random(0)

def _mock_fitness(population):
    """Deterministic stand-in for the real fitness function."""
    return [float(i + 1) for i in range(len(population))]

def _mock_coverage(adapter, hit_first_half=True):
    bins = adapter.all_bins
    half = len(bins) // 2
    return {
        b: (i < half if hit_first_half else False)
        for i, b in enumerate(bins)
    }

def _make(name, adapter, **extra):
    return build(
        name,
        schema=adapter.schema,
        n_transactions=adapter.num_transactions,
        population_size=POPULATION,
        seed=0,
        bin_descriptions=adapter.bin_descriptions,
        **extra,
    )

# ----------------------------------------------------------------------
# Per-strategy behaviour
# ----------------------------------------------------------------------

@pytest.mark.parametrize("name", ["random", "ga", "pso", "cdg"])
def test_strategy_two_generations(name, adapter, rng):
    """Two generations, population 4, mocked fitness/coverage."""

    try:
        strategy = _make(name, adapter)
    except ImportError as exc:
        pytest.skip(f"{name} dependency unavailable: {exc}")

    population = [
        ga.random_stimulus(
            adapter.schema, adapter.num_transactions, f"seed_{i}", rng)
        for i in range(POPULATION)
    ]

    for _ in range(GENERATIONS):
        proposed = strategy.propose(
            population,
            _mock_fitness(population),
            _mock_coverage(adapter),
            rng,
        )

        assert len(proposed) == POPULATION, (
            f"{name} returned {len(proposed)} stimuli, expected {POPULATION}; "
            f"unequal population sizes would break the shared budget")

        for stim in proposed:
            assert len(stim.transactions) == adapter.num_transactions
            assert stim.stimulus_id
            for txn in stim.transactions:
                for field in adapter.schema.fields:
                    value = txn.get(field.name)
                    assert value is not None, f"{name}: missing {field.name}"
                    assert field.low <= value <= field.high, (
                        f"{name}: {field.name}={value} outside "
                        f"{field.low}..{field.high}")

        population = proposed

@pytest.mark.parametrize("name", ["random", "ga", "pso", "cdg"])
def test_strategy_ids_unique_within_generation(name, adapter, rng):
    try:
        strategy = _make(name, adapter)
    except ImportError as exc:
        pytest.skip(f"{name} dependency unavailable: {exc}")

    population = [
        ga.random_stimulus(
            adapter.schema, adapter.num_transactions, f"seed_{i}", rng)
        for i in range(POPULATION)
    ]

    proposed = strategy.propose(
        population, _mock_fitness(population), _mock_coverage(adapter), rng)

    ids = [s.stimulus_id for s in proposed]
    assert len(set(ids)) == len(ids), f"{name} produced duplicate ids: {ids}"

# ----------------------------------------------------------------------
# Encoding round trip
# ----------------------------------------------------------------------

@pytest.mark.parametrize("seed", [0, 1, 2, 3, 4])
def test_decode_encode_roundtrip(adapter, seed):
    """decode(encode(s)) == s for schema-valid stimuli."""

    rng = random.Random(seed)
    stim = ga.random_stimulus(
        adapter.schema, adapter.num_transactions, "x", rng)

    bits, values = encoding.encode(adapter.schema, stim)
    back = encoding.decode(
        adapter.schema, bits, values, adapter.num_transactions, "x")

    assert len(back.transactions) == len(stim.transactions)

    for original, restored in zip(stim.transactions, back.transactions):
        for field in adapter.schema.fields:
            assert original.get(field.name) == restored.get(field.name), (
                f"field {field.name} did not survive the round trip")

def test_encoding_dimensions_match_schema(adapter):
    n_bin, n_con = encoding.dimensions(
        adapter.schema, adapter.num_transactions)

    binary_fields, continuous_fields = encoding.optimisable_fields(
        adapter.schema)

    assert n_bin == adapter.num_transactions * len(binary_fields)
    assert n_con == adapter.num_transactions * len(continuous_fields)
    assert n_bin + n_con == adapter.num_transactions * len(adapter.schema.fields)

# ----------------------------------------------------------------------
# Core is untouched
# ----------------------------------------------------------------------

EXPECTED_GA_SIGNATURES = {
    "random_stimulus": ["schema", "n", "sid", "rng"],
    "crossover": ["schema", "a", "b", "sid", "rng"],
    "mutate": ["schema", "stim", "rate", "rng"],
    "havoc_mutate": ["schema", "stim", "rate", "rng", "max_k"],
    "pattern_stimulus": ["schema", "n", "sid", "variant", "rng"],
    "population_avg_diversity": ["schema", "population"],
    "hamming": ["schema", "a", "b"],
    "normalize": ["schema", "transactions"],
}

@pytest.mark.parametrize("fname,params", sorted(EXPECTED_GA_SIGNATURES.items()))
def test_core_ga_signatures_unchanged(fname, params):
    """The experiment imports these; a signature change invalidates the arms."""

    assert hasattr(ga, fname), f"verif/core/ga.py lost {fname}()"

    actual = list(inspect.signature(getattr(ga, fname)).parameters)

    assert actual == params, (
        f"verif/core/ga.py::{fname} signature changed: "
        f"expected {params}, got {actual}")

def test_core_ga_stimulus_shape():
    """Strategies construct Stimulus positionally; field order matters."""

    import dataclasses

    names = [f.name for f in dataclasses.fields(ga.Stimulus)]

    assert names[:4] == [
        "stimulus_id", "transactions", "target_bins", "provenance"]

def test_bin_categories_cover_every_bin(adapter):
    """bin_categories.json must classify every bin in the coverage plan."""

    import json

    path = ROOT / "verif" / "core" / "strategies" / "bin_categories.json"
    data = json.loads(path.read_text(encoding="utf-8"))
    table = data["categories"]

    missing = [b for b in adapter.all_bins if b not in table]
    assert not missing, f"bin_categories.json missing: {missing}"

    valid = {"basic", "state_aware", "corner_case"}
    for b, entry in table.items():
        assert entry["category"] in valid, (
            f"{b} has invalid category {entry['category']!r}")
