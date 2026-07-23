"""
Generic scoreboard + coverage evaluation.

Both are DUT-agnostic: the scoreboard compares two response vectors field-by-
field over the golden model's declared output fields; coverage evaluation runs
the adapter's bin predicates and post-assertions. Nothing here names a port.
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
    """Field-by-field DUT-vs-golden comparison over the declared output fields."""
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
    """
    Run bin predicates over (transaction, previous-response) and any post-
    assertions over (transaction, pre-response, post-response).

    Returns (hits, violations). 'previous response' for cycle 0 is an all-zero
    response so the first transaction can still fire edge bins.
    """

    hits = {b: False for b in adapter.bins}
    violations: List[Dict[str, Any]] = []
    # Seed the pre-state. A golden model may expose initial_response() to define
    # its reset state (e.g. a FIFO is empty=1 at cycle 0); otherwise use zeros.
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
    """
    Run the adapter's trace-wide ASSERTIONS over EVERY cycle (unlike
    POST_ASSERTIONS, which fire only when a paired coverage bin first trips).

    Each assertion is ``check(txn, prev_response, response) -> violation | None``
    and is the golden-free oracle: it encodes an invariant the DUT trace must
    never break (mutual exclusion, reset flush, range, stability, ...). Returns
    the list of violations across the whole trace.
    """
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
