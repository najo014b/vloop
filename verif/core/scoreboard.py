"""
Scoreboard + coverage evaluation. Neither one names a specific DUT port -
the scoreboard just diffs two response lists field by field, and coverage
evaluation runs whatever bin predicates / assertions the adapter gives it.
"""
from __future__ import annotations

from typing import Any, Dict, List, Tuple

from .adapter import DUTAdapter

Response = Dict[str, int]
Transaction = Dict[str, int]


def compare_responses(
    dut_responses: List[Response],
    sw_responses: List[Response],
    output_fields: List[str],
) -> List[Dict[str, Any]]:
    """Compare DUT output to golden model output, field by field."""
    mismatches: List[Dict[str, Any]] = []
    if len(dut_responses) != len(sw_responses):
        return [{"type": "length_mismatch",
                 "dut_cycles": len(dut_responses), "sw_cycles": len(sw_responses)}]

    for dut_r, sw_r in zip(dut_responses, sw_responses):
        for fname in output_fields:
            dv, sv = dut_r.get(fname), sw_r.get(fname)
            if dv != sv:
                mismatches.append({
                    "type": "output_mismatch",
                    "field": fname,
                    "cycle": dut_r.get("cycle", sw_r.get("cycle")),
                    "dut": dv,
                    "sw": sv,
                })
    return mismatches


def evaluate_coverage(
    adapter: DUTAdapter,
    transactions: List[Transaction],
    responses: List[Response],
) -> Tuple[Dict[str, bool], List[Dict[str, Any]]]:
    """Run each bin predicate over (transaction, previous response), and any
    matching post-assertion when a bin first fires. Returns (hits, violations)."""

    hits = {b: False for b in adapter.bins}
    violations: List[Dict[str, Any]] = []
    # start from the golden model's reset state if it has one, else all zeros
    init = getattr(adapter.golden, "initial_response", None)
    prev: Response = dict(init()) if callable(init) else {fname: 0 for fname in adapter.output_fields}
    prev["cycle"] = -1

    for txn, resp in zip(transactions, responses):
        for bin_id, predicate in adapter.bins.items():
            if hits[bin_id]:
                continue
            try:
                fired = predicate(txn, prev)
            except Exception as e:  # a faulty predicate must not crash the engine
                fired = False
                violations.append({"bin": bin_id, "type": "predicate_error",
                                    "cycle": txn.get("cycle"), "error": str(e)})
            if fired:
                hits[bin_id] = True
                checker = adapter.post_assertions.get(bin_id)
                if checker is not None:
                    v = checker(txn, prev, resp)
                    if v is not None:
                        v.setdefault("cycle", txn.get("cycle"))
                        violations.append(v)
        prev = resp

    return hits, violations


def evaluate_assertions(
    adapter: DUTAdapter,
    transactions: List[Transaction],
    responses: List[Response],
) -> List[Dict[str, Any]]:
    """Run the adapter's ASSERTIONS on every cycle (unlike POST_ASSERTIONS,
    which only check once when their bin first fires). This is the oracle
    used in golden-free mode."""
    checks = getattr(adapter, "assertions", {})
    if not checks:
        return []

    violations: List[Dict[str, Any]] = []
    init = getattr(adapter.golden, "initial_response", None)
    prev: Response = dict(init()) if callable(init) else {f: 0 for f in adapter.output_fields}
    prev["cycle"] = -1

    for txn, resp in zip(transactions, responses):
        for aid, check in checks.items():
            try:
                v = check(txn, prev, resp)
            except Exception as e:  # a faulty assertion must not crash the engine
                v = {"assertion": aid, "type": "assertion_error",
                     "cycle": txn.get("cycle"), "error": str(e)}
            if v is not None:
                v.setdefault("assertion", aid)
                v.setdefault("cycle", txn.get("cycle"))
                violations.append(v)
        prev = resp

    return violations


def fitness_score(hits: Dict[str, bool]) -> float:
    return float(sum(hits.values()))


# distance-to-failure instrumentation

def margin_from_threshold(value: float, threshold: float) -> float:
    """Turn a (value, threshold) pair into a 0-1 "how close to failing" number.
    0 means it already failed, small positive means a near-miss."""
    if threshold == 0:
        return 0.0 if value >= 0 else 1.0
    margin = (threshold - value) / threshold
    return max(0.0, min(1.0, margin))


def evaluate_margins(
    adapter: DUTAdapter,
    transactions: List[Transaction],
    responses: List[Response],
) -> Dict[str, float]:
    """Run the adapter's optional MARGIN_CHECKS over every cycle, return the
    smallest margin seen per check id. No MARGIN_CHECKS defined means an
    empty dict back - callers treat that as "no signal"."""
    checks = getattr(adapter, "margin_checks", {})
    if not checks:
        return {}

    mins: Dict[str, float] = {}
    init = getattr(adapter.golden, "initial_response", None)
    prev: Response = dict(init()) if callable(init) else {f: 0 for f in adapter.output_fields}
    prev["cycle"] = -1

    for txn, resp in zip(transactions, responses):
        for aid, check in checks.items():
            try:
                m = check(txn, prev, resp)
            except Exception:
                m = None  # a faulty margin check must not crash the engine
            if m is None:
                continue
            m = max(0.0, min(1.0, float(m)))
            if aid not in mins or m < mins[aid]:
                mins[aid] = m
        prev = resp

    return mins
