"""
Field-agnostic genetic operators.

A Stimulus is a list of transaction dicts (each with a "cycle" key plus one key
per schema field). None of these operators name a specific port - they read the
TransactionSchema to learn which fields exist, their ranges, and their kind
(reset / control / data). The same code therefore mutates a FIFO, an ALU, or a
UART-BFM stimulus without edits.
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


# --------------------------------------------------------------------------- #
# Construction
# --------------------------------------------------------------------------- #

def random_transaction(schema: TransactionSchema, cycle: int, rng: random.Random) -> Transaction:
    txn: Transaction = {"cycle": cycle}

    for f in schema.fields:
        if f.kind is FieldKind.DATA:
            # bias data toward corners (more useful than uniform noise)
            txn[f.name] = rng.choice(f.corners()) if rng.random() < 0.5 else rng.randint(f.low, f.high)
        else:
            txn[f.name] = rng.randint(f.low, f.high)
    schema.apply_reset_convention(txn, cycle)
    return txn


def random_stimulus(schema: TransactionSchema, n: int, sid: str, rng: random.Random) -> Stimulus:
    return Stimulus(sid, [random_transaction(schema, c, rng) for c in range(n)])


def normalize(schema: TransactionSchema, transactions: List[Transaction]) -> List[Transaction]:
    """Re-index cycles, clamp every field to its range, re-apply reset convention."""
    out: List[Transaction] = []
    for cycle, txn in enumerate(transactions):
        norm: Transaction = {"cycle": cycle}
        for f in schema.fields:
            norm[f.name] = f.clamp(txn.get(f.name, f.low))
        schema.apply_reset_convention(norm, cycle)
        out.append(norm)
    return out


# --------------------------------------------------------------------------- #
# Crossover / mutation
# --------------------------------------------------------------------------- #

def crossover(schema: TransactionSchema, a: Stimulus, b: Stimulus, sid: str, rng: random.Random) -> Stimulus:
    n = min(len(a.transactions), len(b.transactions))
    if n < 3:
        return a.clone(sid)
    point = rng.randint(1, n - 2)
    txns = a.transactions[:point] + b.transactions[point:]
    return Stimulus(sid, normalize(schema, txns), set(a.target_bins) | set(b.target_bins))


def _apply_burst(schema: TransactionSchema, txns: List[Transaction], start: int, length: int,
                 active: Dict[str, int]) -> None:
    """Set the given control-field values across a contiguous window (skip cycle 0)."""
    for i in range(max(1, start), min(len(txns), start + length)):
        for name, val in active.items():
            txns[i][name] = val


def mutate(schema: TransactionSchema, stim: Stimulus, rate: float, rng: random.Random) -> Stimulus:
    out = stim.clone()
    txns = out.transactions
    n = len(txns)
    controls = schema.control_fields
    datas = schema.data_fields

    # Structural operator: occasionally inject a mid-stream reset pulse. Resets
    # are otherwise driven only by the cycle-0 convention, so reset-recovery
    # scenarios (assert reset while the DUT is mid-transaction) are unreachable
    # without this. Rare by design so it doesn't disrupt long fill sequences.
    rf = schema.reset_field
    if rf is not None and n > 2 and rng.random() < rate * 2:
        idx = rng.randint(1, n - 1)
        txns[idx][rf.name] = schema.reset_value_at_cycle0

    # Structural operator: drive a burst of correlated control activity. Generic
    # analogue of FIFO's burst_write / overflow_probe - works for any DUT with
    # control lines, and is the payload used by stagnation escalation.
    if controls and rng.random() < rate * 3:
        target = rng.choice(controls)
        window = rng.randint(max(2, n // 8), max(3, n // 2))
        start = rng.randint(1, max(1, n - window))
        body = {c.name: c.low for c in controls}
        body[target.name] = target.high  # assert one control line across the burst
        if rng.random() < 0.3 and len(controls) > 1:        # simultaneous assertion
            body[rng.choice(controls).name] = target.high
        _apply_burst(schema, txns, start, window, body)

    # Per-transaction point mutations within each field's declared range.
    for txn in txns[1:]:
        rf = schema.reset_field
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

    out.transactions = normalize(schema, txns)
    return out


# --------------------------------------------------------------------------- #
# Generic structural / corner patterns (no LLM, no quota cost)
# --------------------------------------------------------------------------- #

def pattern_stimulus(schema: TransactionSchema, n: int, sid: str, variant: int, rng: random.Random) -> Stimulus:
    """
    Deterministic-ish structural pattern derived purely from the schema. Used to
    seed local diversity and as the corner payload for stagnation escalation.

    Variants cycle through: all-control-on bursts, single-line walk, alternating
    toggles, data-corner sweep, and idle/active mixes.
    """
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


# --------------------------------------------------------------------------- #
# Diversity
# --------------------------------------------------------------------------- #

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
