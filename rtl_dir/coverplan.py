import json
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from models import FIFOStimulus, FIFOResponse

_HERE = Path(__file__).parent
_PLAN_FILE = _HERE.parent / "output" / "fifo_coverplan.json"


def _load_plan() -> Dict[str, Any]:
    if _PLAN_FILE.exists():
        return json.loads(_PLAN_FILE.read_text(encoding="utf-8"))
    return {"dut": "fifo", "depth": 32, "width": 16, "bins": []}


_PLAN = _load_plan()
DEPTH: int = _PLAN.get("depth", 32)


BIN_CONDITIONS: Dict[str, Any] = {
    "B1":  lambda s, r: s.wr_en == 1 and r.empty == 1 and r.full == 0,
    "B2":  lambda s, r: s.rd_en == 1 and r.full  == 1 and r.empty == 0,
    "B3":  lambda s, r: s.wr_en == 1 and r.count == DEPTH - 1 and r.full == 0,
    "B4":  lambda s, r: s.rd_en == 1 and r.count == 1 and r.empty == 0,
    "B5":  lambda s, r: s.wr_en == 1 and s.rd_en == 1,
    "B6":  lambda s, r: s.wr_en == 1 and r.full  == 1,
    "B7":  lambda s, r: s.rd_en == 1 and r.empty == 1,
    "B8":  lambda s, r: r.count == DEPTH,
    "B9":  lambda s, r: r.count == DEPTH - 1,
    "B10": lambda s, r: r.count == 1,
    "B11": lambda s, r: s.wr_en == 1 and s.wr_data == 0x0000,
    "B12": lambda s, r: s.wr_en == 1 and s.wr_data == 0x00FF,
}


# Per-bin post-assertions: called with (txn, pre_resp, post_resp).
# Return a violation dict if the assertion fails, else None.
_BIN_POST_ASSERTIONS: Dict[str, Any] = {
    "B3": lambda txn, pre, post: (
        {"bin": "B3", "type": "post_assert_fail",
         "msg": "write-to-full did not set full flag",
         "pre_count": pre.count, "post_full": post.full}
        if post.full != 1 else None
    ),
    "B4": lambda txn, pre, post: (
        {"bin": "B4", "type": "post_assert_fail",
         "msg": "read-to-empty did not set empty flag",
         "pre_count": pre.count, "post_empty": post.empty}
        if post.empty != 1 else None
    ),
    "B6": lambda txn, pre, post: (
        {"bin": "B6", "type": "post_assert_fail",
         "msg": "overflow attempt corrupted count above DEPTH",
         "pre_count": pre.count, "post_count": post.count, "depth": DEPTH}
        if post.count > DEPTH else None
    ),
    "B7": lambda txn, pre, post: (
        {"bin": "B7", "type": "post_assert_fail",
         "msg": "underflow attempt produced negative count",
         "pre_count": pre.count, "post_count": post.count}
        if post.count < 0 else None
    ),
    "B5": lambda txn, pre, post: (
        {"bin": "B5", "type": "post_assert_fail",
         "msg": "simultaneous read+write changed count unexpectedly",
         "pre_count": pre.count, "post_count": post.count}
        if post.count != pre.count else None
    ),
}


def get_bin_descriptions() -> List[Dict[str, str]]:
    """Return id + description from the formal JSON plan (used for LLM prompts)."""
    return [
        {"id": b["id"], "description": b["description"]}
        for b in _PLAN.get("bins", [])
    ]


def get_bin_bug_classes() -> Dict[str, str]:
    """Map bin_id -> bug_class string (used for debug reporting)."""
    return {
        b["id"]: b.get("bug_class", "")
        for b in _PLAN.get("bins", [])
    }


def evaluate_coverage(
    stimulus: FIFOStimulus,
    sw_responses: List[FIFOResponse],
) -> Dict[str, bool]:
    hits = {b: False for b in BIN_CONDITIONS}
    prev_response = FIFOResponse(cycle=-1, count=0, empty=1, full=0, source="model")

    for txn, resp in zip(stimulus.transactions, sw_responses):
        for bin_id, condition in BIN_CONDITIONS.items():
            if not hits[bin_id] and condition(txn, prev_response):
                hits[bin_id] = True
        prev_response = resp

    return hits


def evaluate_coverage_with_assertions(
    stimulus: FIFOStimulus,
    sw_responses: List[FIFOResponse],
) -> Tuple[Dict[str, bool], List[Dict[str, Any]]]:
    """Coverage evaluation + formal post-condition assertions on each hit bin."""
    hits = {b: False for b in BIN_CONDITIONS}
    violations: List[Dict[str, Any]] = []
    prev_response = FIFOResponse(cycle=-1, count=0, empty=1, full=0, source="model")

    for txn, resp in zip(stimulus.transactions, sw_responses):
        for bin_id, condition in BIN_CONDITIONS.items():
            if not hits[bin_id] and condition(txn, prev_response):
                hits[bin_id] = True
                checker = _BIN_POST_ASSERTIONS.get(bin_id)
                if checker is not None:
                    v = checker(txn, prev_response, resp)
                    if v is not None:
                        v["cycle"] = txn.cycle
                        violations.append(v)
        prev_response = resp

    return hits, violations


def fitness_score(hits: Dict[str, bool]) -> float:
    return float(sum(hits.values()))
