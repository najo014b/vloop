from __future__ import annotations

from typing import List, Dict, Any

from models import FIFOResponse


def _stimulus_at_cycle(stimulus: Any, cycle: int) -> Dict[str, Any] | None:
    if stimulus is None:
        return None

    for txn in stimulus.transactions:
        if txn.cycle == cycle:
            data = txn.model_dump()
            data["wr_data_hex"] = f"0x{txn.wr_data:04X}"
            return data

    return None


def _with_stimulus(mismatch: Dict[str, Any], stimulus: Any) -> Dict[str, Any]:
    txn = _stimulus_at_cycle(stimulus, mismatch.get("cycle", mismatch.get("dut_cycle", -1)))
    if txn is not None:
        mismatch["stimulus"] = txn
    return mismatch


def compare_responses(
    dut_responses: List[FIFOResponse],
    sw_responses: List[FIFOResponse],
    stimulus: Any = None,
) -> List[Dict[str, Any]]:
    mismatches: List[Dict[str, Any]] = []

    if len(dut_responses) != len(sw_responses):
        mismatches.append(
            {
                "type": "length_mismatch",
                "dut_cycles": len(dut_responses),
                "sw_cycles": len(sw_responses),
            }
        )
        return mismatches

    for dut_r, sw_r in zip(dut_responses, sw_responses):
        if dut_r.cycle != sw_r.cycle:
            mismatches.append(
                _with_stimulus(
                    {
                        "type": "cycle_mismatch",
                        "dut_cycle": dut_r.cycle,
                        "sw_cycle": sw_r.cycle,
                    },
                    stimulus,
                )
            )

        if dut_r.empty != sw_r.empty:
            mismatches.append(
                _with_stimulus(
                    {"type": "empty_mismatch", "cycle": dut_r.cycle, "dut": dut_r.empty, "sw": sw_r.empty},
                    stimulus,
                )
            )

        if dut_r.full != sw_r.full:
            mismatches.append(
                _with_stimulus(
                    {"type": "full_mismatch", "cycle": dut_r.cycle, "dut": dut_r.full, "sw": sw_r.full},
                    stimulus,
                )
            )

        if dut_r.data_read != sw_r.data_read:
            mismatches.append(
                _with_stimulus(
                    {
                        "type": "data_read_mismatch",
                        "cycle": dut_r.cycle,
                        "dut": dut_r.data_read,
                        "sw": sw_r.data_read,
                    },
                    stimulus,
                )
            )

    return mismatches


def run_scoreboard(stimulus: Any, sw_responses: List[FIFOResponse]) -> List[Dict[str, Any]]:
    if len(stimulus.transactions) != len(sw_responses):
        return [
            {
                "type": "length_mismatch",
                "stimulus_cycles": len(stimulus.transactions),
                "sw_cycles": len(sw_responses),
            }
        ]

    return []


def print_report(mismatches: List[Dict[str, Any]], stimulus_id: str) -> None:
    if not mismatches:
        print(f"  PASS: DUT and software model matched for {stimulus_id}")
        return

    print(f"  FAIL: Found {len(mismatches)} mismatches for {stimulus_id}")
    for mm in mismatches:
        print(f"    - {mm}")
