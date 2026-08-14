"""
Genetic operators (mutation, crossover, corner patterns) - none of them know
any specific port name, they just read the TransactionSchema for field names/
ranges/kinds. So the same code mutates a FIFO stimulus, an ALU stimulus, a
UART-BFM stimulus, whatever, with no changes needed.

A Stimulus is a list of transaction dicts, each with a "cycle" key plus one
key per schema field.
"""
from __future__ import annotations

import random
from dataclasses import dataclass, field
from typing import Dict, List, Set

from .schema import Field, FieldKind, TransactionSchema

Transaction = Dict[str, int]


@dataclass
class Stimulus:
    stimulus_id: str
    transactions: List[Transaction]
    target_bins: Set[str] = field(default_factory=set)

    def clone(self, new_id: str | None = None) -> "Stimulus":
        return Stimulus(
            stimulus_id=new_id or self.stimulus_id,
            transactions=[dict(t) for t in self.transactions],
            target_bins=set(self.target_bins),
        )


# construction

def random_transaction(schema: TransactionSchema, cycle: int, rng: random.Random) -> Transaction:
    txn: Transaction = {"cycle": cycle}

    for f in schema.fields:
        if f.kind is FieldKind.DATA:
            # half the time pick a corner value instead of pure random noise
            txn[f.name] = rng.choice(f.corners()) if rng.random() < 0.5 else rng.randint(f.low, f.high)
        else:
            txn[f.name] = rng.randint(f.low, f.high)
    schema.apply_reset_convention(txn, cycle)
    return txn


def random_stimulus(schema: TransactionSchema, n: int, sid: str, rng: random.Random) -> Stimulus:
    return Stimulus(sid, [random_transaction(schema, c, rng) for c in range(n)])


def normalize(schema: TransactionSchema, transactions: List[Transaction]) -> List[Transaction]:
    """Fix up cycle numbers, clamp fields to range, re-apply reset convention."""
    out: List[Transaction] = []
    for cycle, txn in enumerate(transactions):
        norm: Transaction = {"cycle": cycle}
        for f in schema.fields:
            norm[f.name] = f.clamp(txn.get(f.name, f.low))
        schema.apply_reset_convention(norm, cycle)
        out.append(norm)
    return out


# crossover / mutation

def crossover(schema: TransactionSchema, a: Stimulus, b: Stimulus, sid: str, rng: random.Random) -> Stimulus:
    n = min(len(a.transactions), len(b.transactions))
    if n < 3:
        return a.clone(sid)
    point = rng.randint(1, n - 2)
    txns = a.transactions[:point] + b.transactions[point:]
    return Stimulus(sid, normalize(schema, txns), set(a.target_bins) | set(b.target_bins))


def _apply_burst(schema: TransactionSchema, txns: List[Transaction], start: int, length: int,
                 active: Dict[str, int]) -> None:
    """Set the given control-field values over a window of cycles (never touches cycle 0)."""
    for i in range(max(1, start), min(len(txns), start + length)):
        for name, val in active.items():
            txns[i][name] = val


def select_mutation_site(schema: TransactionSchema, txns: List[Transaction], rng: random.Random,
                         low: int = 1, high: int | None = None) -> int:
    """Pick where a single-site operator (reset pulse, burst start) lands.
    Just uniform random over [low, high] for now - kept as its own function
    so a smarter strategy can be dropped in later without touching callers."""
    n = len(txns)
    if high is None:
        high = max(low, n - 1)
    high = max(low, high)
    return rng.randint(low, high)


def _apply_reset_pulse(schema: TransactionSchema, txns: List[Transaction], rng: random.Random) -> None:
    """Drop a reset pulse somewhere in the middle of the stream. Without this
    the only reset ever happens at cycle 0, so reset-recovery mid-transaction
    would never get exercised."""
    rf = schema.reset_field
    n = len(txns)
    if rf is None or n <= 2:
        return
    idx = select_mutation_site(schema, txns, rng, 1, n - 1)
    txns[idx][rf.name] = schema.reset_value_at_cycle0


def _apply_burst_operator(schema: TransactionSchema, txns: List[Transaction], rng: random.Random) -> None:
    """Drive a burst of control activity - like a FIFO's burst_write, but
    generic to any DUT that has control lines."""
    controls = schema.control_fields
    n = len(txns)
    if not controls:
        return
    target = rng.choice(controls)
    window = rng.randint(max(2, n // 8), max(3, n // 2))
    start = select_mutation_site(schema, txns, rng, 1, max(1, n - window))
    body = {c.name: c.low for c in controls}
    body[target.name] = target.high  # assert one control line across the burst
    if rng.random() < 0.3 and len(controls) > 1:        # simultaneous assertion
        body[rng.choice(controls).name] = target.high
    _apply_burst(schema, txns, start, window, body)


def _apply_point(schema: TransactionSchema, txns: List[Transaction], rate: float, rng: random.Random) -> None:
    """Per-transaction point mutations within each field's declared range."""
    controls = schema.control_fields
    datas = schema.data_fields
    rf = schema.reset_field
    for txn in txns[1:]:
        if rf is not None and txn.get(rf.name, 0) == schema.reset_value_at_cycle0:
            continue
        if rng.random() >= rate:
            continue
        choices = []
        if controls:
            choices.append("control")
        if datas:
            choices.append("data")
        choices.append("idle")
        kind = rng.choice(choices)
        if kind == "control":
            f = rng.choice(controls)
            txn[f.name] = f.high if txn.get(f.name, 0) == f.low else f.low
        elif kind == "data":
            f = rng.choice(datas)
            txn[f.name] = rng.choice(f.corners())
        else:  # idle: deassert all control lines
            for f in controls:
                txn[f.name] = f.low


_OPERATORS = ("reset_pulse", "burst", "point")


def _apply_operator(schema: TransactionSchema, txns: List[Transaction], rate: float,
                    rng: random.Random, op: str) -> None:
    """Dispatch to exactly one mutation operator, in place, with no normalization."""
    if op == "reset_pulse":
        _apply_reset_pulse(schema, txns, rng)
    elif op == "burst":
        _apply_burst_operator(schema, txns, rng)
    elif op == "point":
        _apply_point(schema, txns, rate, rng)
    else:
        raise ValueError(f"unknown mutation operator: {op!r}")


def mutate(schema: TransactionSchema, stim: Stimulus, rate: float, rng: random.Random) -> Stimulus:
    out = stim.clone()
    txns = out.transactions
    n = len(txns)

    # Structural operators fire probabilistically; point mutation always runs
    # (its own per-transaction rate check gates individual edits).
    if schema.reset_field is not None and n > 2 and rng.random() < rate * 2:
        _apply_reset_pulse(schema, txns, rng)
    if schema.control_fields and rng.random() < rate * 3:
        _apply_burst_operator(schema, txns, rng)
    _apply_point(schema, txns, rate, rng)

    out.transactions = normalize(schema, txns)
    return out


def local_variants(schema: TransactionSchema, elite: Stimulus, rate: float, rng: random.Random,
                   sid_prefix: str) -> List[Stimulus]:
    """Make one variant per mutation operator, each a small nudge off of
    ``elite`` rather than something totally new."""
    variants: List[Stimulus] = []
    for op in _OPERATORS:
        child = elite.clone(f"{sid_prefix}_{op}")
        _apply_operator(schema, child.transactions, rate, rng, op)
        child.transactions = normalize(schema, child.transactions)
        variants.append(child)
    return variants


def sample_havoc_k(rng: random.Random, max_k: int = 2) -> int:
    """Pick how many operators to stack, weighted toward small numbers (1-2)
    so most offspring don't turn into total noise even when max_k is high."""
    max_k = max(1, max_k)
    weights = [0.5 ** i for i in range(max_k)]
    total = sum(weights)
    r = rng.random() * total
    acc = 0.0
    for i, w in enumerate(weights, start=1):
        acc += w
        if r <= acc:
            return i
    return max_k


def havoc_mutate(schema: TransactionSchema, stim: Stimulus, rate: float, rng: random.Random,
                 max_k: int = 2) -> Stimulus:
    """Stack k random operators (k from sample_havoc_k) on one child, then
    normalize once at the end - not after each operator, so an in-between
    out-of-range value doesn't get clamped away before the next operator sees it."""
    out = stim.clone()
    txns = out.transactions
    k = sample_havoc_k(rng, max_k)
    for _ in range(k):
        op = rng.choice(_OPERATORS)
        _apply_operator(schema, txns, rate, rng, op)
    out.transactions = normalize(schema, txns)
    return out


# generic structural / corner patterns (no llm, no quota cost)

def pattern_stimulus(schema: TransactionSchema, n: int, sid: str, variant: int, rng: random.Random) -> Stimulus:
    """Build a structural stimulus straight from the schema, no randomness needed.
    Cycles through 5 patterns: all-control-on, walk one line at a time,
    alternating toggle, first-half-on, and a random active mix."""
    controls = schema.control_fields
    datas = schema.data_fields
    txns: List[Transaction] = []
    mode = variant % 5

    for cycle in range(n):
        txn: Transaction = {"cycle": cycle}
        for f in schema.fields:
            txn[f.name] = f.low
        if cycle > 0 and controls:
            if mode == 0:                                  # assert all control lines
                for f in controls:
                    txn[f.name] = f.high
            elif mode == 1:                                # walk one line at a time
                f = controls[cycle % len(controls)]
                txn[f.name] = f.high
            elif mode == 2:                                # alternating toggle
                if cycle % 2 == 0:
                    for f in controls:
                        txn[f.name] = f.high
            elif mode == 3:                                # first half on, then off
                if cycle <= n // 2:
                    for f in controls:
                        txn[f.name] = f.high
            else:                                          # random active mix
                for f in controls:
                    txn[f.name] = rng.randint(f.low, f.high)
        # sweep data corners
        for i, f in enumerate(datas):
            corners = f.corners()
            txn[f.name] = corners[(cycle + i) % len(corners)]
        schema.apply_reset_convention(txn, cycle)
        txns.append(txn)

    return Stimulus(sid, txns)


# diversity

def hamming(schema: TransactionSchema, a: Stimulus, b: Stimulus) -> float:
    n = min(len(a.transactions), len(b.transactions))
    if n == 0:
        return 0.0
    controls = [f.name for f in schema.control_fields] or schema.names
    diffs = 0
    for ta, tb in zip(a.transactions[:n], b.transactions[:n]):
        if any(ta.get(c) != tb.get(c) for c in controls):
            diffs += 1
    return diffs / n


def diversity_score(schema: TransactionSchema, stim: Stimulus, others: List[Stimulus]) -> float:
    if not others:
        return 1.0
    return sum(hamming(schema, stim, o) for o in others) / len(others)


def population_avg_diversity(schema: TransactionSchema, population: List[Stimulus]) -> float:
    if len(population) <= 1:
        return 1.0
    total, count = 0.0, 0
    for i in range(len(population)):
        for j in range(i + 1, len(population)):
            total += hamming(schema, population[i], population[j])
            count += 1
    return total / count if count else 1.0
