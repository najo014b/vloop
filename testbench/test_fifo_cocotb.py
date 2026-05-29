from __future__ import annotations

import json
import os
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional

ROOT_DIR = Path(__file__).resolve().parents[1]
for path in ("verif", "software_model", "rtl_dir"):
    absolute = ROOT_DIR / path
    if str(absolute) not in sys.path:
        sys.path.insert(0, str(absolute))

import cocotb
from cocotb.clock import Clock
from cocotb.triggers import FallingEdge, ReadOnly, RisingEdge

from models import FIFOStimulus, FIFOResponse
from software_model import FIFOSoftwareModel
from scoreboard import compare_responses, print_report
from coverplan import (
    evaluate_coverage_with_assertions,
    fitness_score,
    BIN_CONDITIONS,
    DEPTH,
)


DUT_DEPTH = DEPTH


def _int_sig(sig) -> int:
    return int(sig.value)


def _latest_stimulus_path() -> Path:
    env_path = os.getenv("STIMULUS_JSON")
    if env_path:
        return Path(env_path)

    latest_run_file = ROOT_DIR / "output" / "latest_run.txt"
    if latest_run_file.exists():
        run_dir = Path(latest_run_file.read_text(encoding="utf-8").strip())
        if not run_dir.is_absolute():
            run_dir = ROOT_DIR / run_dir
        stimulus_path = run_dir / "stim_001.json"
        if stimulus_path.exists():
            return stimulus_path

    return ROOT_DIR / "output" / "stim_001.json"


def _load_stimulus() -> FIFOStimulus:
    stimulus_path = _latest_stimulus_path()
    if not stimulus_path.exists():
        raise FileNotFoundError(
            f"Stimulus file not found: {stimulus_path}. "
            "Run verif/main.py first or set STIMULUS_JSON."
        )
    return FIFOStimulus.model_validate_json(stimulus_path.read_text(encoding="utf-8"))


def _dut_output_dump(response: FIFOResponse, shadow_count: int) -> dict:
    return {
        "cycle": response.cycle,
        "empty": response.empty,
        "full": response.full,
        "data_read": response.data_read,
        "inferred_count": shadow_count,
        "source": response.source,
    }


def _combined_trace(
    stimulus: FIFOStimulus,
    dut_responses: List[FIFOResponse],
    sw_responses: List[FIFOResponse],
    shadow_counts: List[int],
    mismatches: List[Dict[str, Any]],
    bin_assertions: List[Dict[str, Any]],
) -> list:
    mismatches_by_cycle: Dict[Optional[int], list] = {}
    for mm in mismatches:
        mismatches_by_cycle.setdefault(mm.get("cycle"), []).append(mm)

    assertions_by_cycle: Dict[Optional[int], list] = {}
    for a in bin_assertions:
        assertions_by_cycle.setdefault(a.get("cycle"), []).append(a)

    trace = []
    for i, (txn, dut_resp, sw_resp) in enumerate(
        zip(stimulus.transactions, dut_responses, sw_responses)
    ):
        sc = shadow_counts[i] if i < len(shadow_counts) else -1
        trace.append(
            {
                "cycle": txn.cycle,
                "stimulus": {
                    "syn_reset": txn.syn_reset,
                    "wr_en": txn.wr_en,
                    "rd_en": txn.rd_en,
                    "wr_data": txn.wr_data,
                    "wr_data_hex": f"0x{txn.wr_data:04X}",
                },
                "dut_outputs": _dut_output_dump(dut_resp, sc),
                "sw_expected": sw_resp.model_dump(),
                "mismatches": mismatches_by_cycle.get(txn.cycle, []),
                "bin_assertion_failures": assertions_by_cycle.get(txn.cycle, []),
            }
        )
    return trace


def _check_dut_bin_assertions(
    stimulus: FIFOStimulus,
    dut_responses: List[FIFOResponse],
    shadow_counts: List[int],
) -> List[Dict[str, Any]]:
    """
    Check DUT outputs against per-bin post-conditions.

    For each cycle where a coverage bin fires (using shadow count as pre-state),
    assert the DUT's post-state satisfies the bin's formal post-condition.
    Returns a list of assertion failure dicts.
    """
    violations: List[Dict[str, Any]] = []

    prev_shadow = FIFOResponse(cycle=-1, count=0, empty=1, full=0, source="shadow")
    prev_dut = FIFOResponse(cycle=-1, count=0, empty=1, full=0, source="dut")

    for i, (txn, dut_r) in enumerate(zip(stimulus.transactions, dut_responses)):
        sc = shadow_counts[i] if i < len(shadow_counts) else 0

        # B3: write when count==DEPTH-1 -> post must have full==1
        if BIN_CONDITIONS["B3"](txn, prev_shadow) and dut_r.full != 1:
            violations.append({
                "bin": "B3", "type": "dut_post_assert_fail",
                "msg": "DUT full not set after write-to-full",
                "cycle": txn.cycle, "dut_full": dut_r.full, "inferred_count": sc,
            })

        # B4: read when count==1 -> post must have empty==1
        if BIN_CONDITIONS["B4"](txn, prev_shadow) and dut_r.empty != 1:
            violations.append({
                "bin": "B4", "type": "dut_post_assert_fail",
                "msg": "DUT empty not set after read-to-empty",
                "cycle": txn.cycle, "dut_empty": dut_r.empty, "inferred_count": sc,
            })

        # B6: write when full -> post full must still be 1 (overflow blocked)
        if BIN_CONDITIONS["B6"](txn, prev_shadow) and dut_r.full != 1:
            violations.append({
                "bin": "B6", "type": "dut_post_assert_fail",
                "msg": "DUT full cleared unexpectedly after overflow attempt",
                "cycle": txn.cycle, "dut_full": dut_r.full,
            })

        # B7: read when empty -> post empty must still be 1 (underflow blocked)
        if BIN_CONDITIONS["B7"](txn, prev_shadow) and dut_r.empty != 1:
            violations.append({
                "bin": "B7", "type": "dut_post_assert_fail",
                "msg": "DUT empty cleared unexpectedly after underflow attempt",
                "cycle": txn.cycle, "dut_empty": dut_r.empty,
            })

        # Update pre-state for next iteration
        prev_shadow = FIFOResponse(
            cycle=txn.cycle,
            count=sc,
            empty=1 if sc == 0 else 0,
            full=1 if sc >= DUT_DEPTH else 0,
            source="shadow",
        )
        prev_dut = dut_r

    return violations


@cocotb.test()
async def fifo_llm_vs_software_test(dut):
    cocotb.start_soon(Clock(dut.syn_clock, 10, units="ns").start())

    output_dir = Path(os.getenv("COCOTB_OUTPUT_DIR", str(ROOT_DIR / "output" / "cocotb")))
    output_dir.mkdir(parents=True, exist_ok=True)

    stimulus = _load_stimulus()

    sw_model = FIFOSoftwareModel(depth=DUT_DEPTH, width=16)
    sw_responses = sw_model.run(stimulus)

    dut.syn_reset.value = 0
    dut.write.value = 0
    dut.read.value = 0
    dut.data_write.value = 0

    dut_responses: List[FIFOResponse] = []
    shadow_counts: List[int] = []
    shadow_count = 0

    for txn in stimulus.transactions:
        dut.syn_reset.value = txn.syn_reset
        dut.write.value = txn.wr_en
        dut.read.value = txn.rd_en
        dut.data_write.value = txn.wr_data

        await RisingEdge(dut.syn_clock)
        await ReadOnly()

        dut_resp = FIFOResponse(
            cycle=txn.cycle,
            count=0,
            empty=_int_sig(dut.empty),
            full=_int_sig(dut.full),
            data_read=_int_sig(dut.data_read),
            source="dut",
        )
        dut_responses.append(dut_resp)

        # Advance shadow count after capturing DUT outputs
        if txn.syn_reset == 1:
            shadow_count = 0
        else:
            was_full = shadow_count >= DUT_DEPTH
            was_empty = shadow_count == 0
            do_write = txn.wr_en == 1 and not was_full
            do_read = txn.rd_en == 1 and not was_empty
            if do_write and not do_read:
                shadow_count += 1
            elif do_read and not do_write:
                shadow_count -= 1
        shadow_counts.append(shadow_count)

        await FallingEdge(dut.syn_clock)

    mismatches = compare_responses(
        dut_responses, sw_responses, stimulus=stimulus, depth=DUT_DEPTH
    )
    bin_assertions = _check_dut_bin_assertions(stimulus, dut_responses, shadow_counts)
    all_violations = mismatches + bin_assertions

    print_report(all_violations, stimulus.stimulus_id)

    hits, sw_bin_violations = evaluate_coverage_with_assertions(stimulus, sw_responses)
    score = fitness_score(hits)

    with open(output_dir / "stim_001.json", "w") as f:
        f.write(stimulus.model_dump_json(indent=2))

    with open(output_dir / "dut_responses.json", "w") as f:
        json.dump(
            [_dut_output_dump(r, shadow_counts[i]) for i, r in enumerate(dut_responses)],
            f, indent=2,
        )

    with open(output_dir / "sw_responses.json", "w") as f:
        json.dump([r.model_dump() for r in sw_responses], f, indent=2)

    with open(output_dir / "coverage_hits.json", "w") as f:
        json.dump(hits, f, indent=2)

    with open(output_dir / "mismatches.json", "w") as f:
        json.dump(all_violations, f, indent=2)

    with open(output_dir / "bin_assertions.json", "w") as f:
        json.dump(bin_assertions + sw_bin_violations, f, indent=2)

    with open(output_dir / "combined_trace.json", "w") as f:
        json.dump(
            _combined_trace(
                stimulus, dut_responses, sw_responses, shadow_counts,
                mismatches, bin_assertions,
            ),
            f, indent=2,
        )

    if all_violations:
        raise AssertionError(
            f"Found {len(all_violations)} violation(s): "
            f"{len(mismatches)} scoreboard, {len(bin_assertions)} bin assertions"
        )

    dut._log.info("Coverage score = %s / 12, all assertions PASS", score)
