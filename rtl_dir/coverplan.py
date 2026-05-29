from models import FIFOStimulus, FIFOResponse
from typing import List, Dict

DEPTH = 32

BIN_CONDITIONS = {
    "B1":  lambda s, r: s.wr_en == 1 and r.empty == 1 and r.full == 0,   # pre-state empty
    "B2":  lambda s, r: s.rd_en == 1 and r.full  == 1 and r.empty == 0,
    "B3":  lambda s, r: s.wr_en == 1 and r.count == DEPTH - 1 and r.full == 0,
    "B4":  lambda s, r: s.rd_en == 1 and r.count == 1 and r.empty == 0,
    "B5":  lambda s, r: s.wr_en == 1 and s.rd_en == 1,
    "B6":  lambda s, r: s.wr_en == 1 and r.full  == 1,
    "B7":  lambda s, r: s.rd_en == 1 and r.empty == 1,
    "B8":  lambda s, r: r.count == DEPTH,
    "B9":  lambda s, r: r.count == DEPTH - 1,
    "B10": lambda s, r: r.count == 1,
    "B11": lambda s, r: s.wr_en == 1 and s.wr_data == 0x00,
    "B12": lambda s, r: s.wr_en == 1 and s.wr_data == 0xFF,
}

def evaluate_coverage(stimulus: FIFOStimulus,
                       sw_responses: List[FIFOResponse]) -> Dict[str, bool]:
    """
    Check which bins are hit across all cycles.
    Uses PRE-cycle state (sw_response from previous cycle) for accurate bin evaluation.
    """
    hits = {b: False for b in BIN_CONDITIONS}
    prev_response = FIFOResponse(cycle=-1, count=0, empty=1, full=0, source="model")

    for txn, resp in zip(stimulus.transactions, sw_responses):
        for bin_id, condition in BIN_CONDITIONS.items():
            if not hits[bin_id] and condition(txn, prev_response):
                hits[bin_id] = True
        prev_response = resp

    return hits

def fitness_score(hits: Dict[str, bool]) -> float:
    return float(sum(hits.values()))
