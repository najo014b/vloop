from __future__ import annotations

from typing import Any, Dict, List, Optional

from models import FIFOResponse


def run_scoreboard(
    stimulus: Any,
    sw_responses: List[FIFOResponse],
    depth: int = 32,
) -> List[Dict[str, Any]]:
    """
    Oracle check: verify SW model outputs satisfy all FIFO behavioral invariants
    using an independent shadow model.  Returns one violation dict per failure.

    Checks:
      - count matches independently tracked shadow count
      - empty flag <-> count == 0
      - full  flag <-> count == depth
      - data_read matches FIFO-ordered write queue (data integrity)
    """
    if len(stimulus.transactions) != len(sw_responses):
        return [
            {
                "type": "length_mismatch",
                "stimulus_cycles": len(stimulus.transactions),
                "sw_cycles": len(sw_responses),
            }
        ]

    violations: List[Dict[str, Any]] = []
    shadow_count = 0
    write_queue: List[int] = []
    last_data_read = 0

    for txn, resp in zip(stimulus.transactions, sw_responses):
        if txn.syn_reset == 1:
            shadow_count = 0
            write_queue.clear()
            last_data_read = 0
        else:
            was_full = shadow_count >= depth
            was_empty = shadow_count == 0

            do_write = txn.wr_en == 1 and not was_full
            do_read = txn.rd_en == 1 and not was_empty

            if do_read:
                if write_queue:
                    last_data_read = write_queue.pop(0)

            if do_write:
                write_queue.append(txn.wr_data & 0xFFFF)

            if do_write and not do_read:
                shadow_count += 1
            elif do_read and not do_write:
                shadow_count -= 1

        exp_empty = 1 if shadow_count == 0 else 0
        exp_full = 1 if shadow_count >= depth else 0

        if resp.count != shadow_count:
            violations.append({
                "type": "sw_count_violation",
                "cycle": txn.cycle,
                "expected": shadow_count,
                "got": resp.count,
                "inputs": {
                    "wr_en": txn.wr_en,
                    "rd_en": txn.rd_en,
                    "syn_reset": txn.syn_reset,
                    "wr_data": f"0x{txn.wr_data:04X}",
                },
            })
        if resp.empty != exp_empty:
            violations.append({
                "type": "sw_empty_violation",
                "cycle": txn.cycle,
                "expected": exp_empty,
                "got": resp.empty,
                "shadow_count": shadow_count,
            })
        if resp.full != exp_full:
            violations.append({
                "type": "sw_full_violation",
                "cycle": txn.cycle,
                "expected": exp_full,
                "got": resp.full,
                "shadow_count": shadow_count,
            })
        if txn.syn_reset != 1 and txn.rd_en == 1 and not was_empty:
            if resp.data_read != last_data_read:
                violations.append({
                    "type": "sw_data_integrity_violation",
                    "cycle": txn.cycle,
                    "expected": f"0x{last_data_read:04X}",
                    "got": f"0x{resp.data_read:04X}",
                })

    return violations


def compare_responses(
    dut_responses: List[FIFOResponse],
    sw_responses: List[FIFOResponse],
    stimulus: Any = None,
    depth: int = 32,
) -> List[Dict[str, Any]]:
    """
    Compare DUT outputs against SW model reference.

    Beyond basic empty/full/data_read signal comparison this also:
      - Tracks a shadow count inferred from stimulus so the DUT is checked
        even if the SW model shares a silent bug.
      - Verifies data_read returns values in correct FIFO order (data integrity).
    """
    mismatches: List[Dict[str, Any]] = []

    if len(dut_responses) != len(sw_responses):
        mismatches.append({
            "type": "length_mismatch",
            "dut_cycles": len(dut_responses),
            "sw_cycles": len(sw_responses),
        })
        return mismatches

    shadow_count = 0
    write_queue: List[int] = []

    for i, (dut_r, sw_r) in enumerate(zip(dut_responses, sw_responses)):
        txn = stimulus.transactions[i] if stimulus and i < len(stimulus.transactions) else None
        expected_data: Optional[int] = None

        if txn is not None:
            if txn.syn_reset == 1:
                shadow_count = 0
                write_queue.clear()
            else:
                was_full = shadow_count >= depth
                was_empty_local = shadow_count == 0
                do_write = txn.wr_en == 1 and not was_full
                do_read = txn.rd_en == 1 and not was_empty_local

                if do_read and write_queue:
                    expected_data = write_queue.pop(0)
                if do_write:
                    write_queue.append(txn.wr_data & 0xFFFF)

                if do_write and not do_read:
                    shadow_count += 1
                elif do_read and not do_write:
                    shadow_count -= 1

            exp_empty = 1 if shadow_count == 0 else 0
            exp_full = 1 if shadow_count >= depth else 0

            if dut_r.empty != exp_empty:
                mismatches.append({
                    "type": "dut_empty_inferred_violation",
                    "cycle": dut_r.cycle,
                    "inferred_count": shadow_count,
                    "dut_empty": dut_r.empty,
                    "expected_empty": exp_empty,
                })
            if dut_r.full != exp_full:
                mismatches.append({
                    "type": "dut_full_inferred_violation",
                    "cycle": dut_r.cycle,
                    "inferred_count": shadow_count,
                    "dut_full": dut_r.full,
                    "expected_full": exp_full,
                })
            if expected_data is not None and dut_r.data_read != expected_data:
                mismatches.append({
                    "type": "dut_data_integrity_violation",
                    "cycle": dut_r.cycle,
                    "expected_data": f"0x{expected_data:04X}",
                    "dut_data": f"0x{dut_r.data_read:04X}",
                })

        if dut_r.empty != sw_r.empty:
            mismatches.append({
                "type": "empty_mismatch",
                "cycle": dut_r.cycle,
                "dut": dut_r.empty,
                "sw": sw_r.empty,
            })
        if dut_r.full != sw_r.full:
            mismatches.append({
                "type": "full_mismatch",
                "cycle": dut_r.cycle,
                "dut": dut_r.full,
                "sw": sw_r.full,
            })
        if dut_r.data_read != sw_r.data_read:
            mismatches.append({
                "type": "data_read_mismatch",
                "cycle": dut_r.cycle,
                "dut": f"0x{dut_r.data_read:04X}",
                "sw": f"0x{sw_r.data_read:04X}",
            })

    return mismatches


def print_report(mismatches: List[Dict[str, Any]], stimulus_id: str) -> None:
    if not mismatches:
        print(f"  PASS: no violations for {stimulus_id}")
        return

    by_type: Dict[str, int] = {}
    for mm in mismatches:
        by_type[mm["type"]] = by_type.get(mm["type"], 0) + 1

    print(f"  FAIL: {len(mismatches)} violation(s) for {stimulus_id}")
    for t, n in sorted(by_type.items()):
        print(f"    [{n:2d}x] {t}")
    for mm in mismatches[:8]:
        print(f"         {mm}")
    if len(mismatches) > 8:
        print(f"         ... {len(mismatches) - 8} more")
