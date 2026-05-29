from __future__ import annotations

import json
import os
import sys
from pathlib import Path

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
from coverplan import evaluate_coverage, fitness_score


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


def _dut_output_dump(response: FIFOResponse) -> dict:
    return {
        "cycle": response.cycle,
        "empty": response.empty,
        "full": response.full,
        "data_read": response.data_read,
        "source": response.source,
        "note": "DUT internal count is not exposed by fifo.vhd",
    }


def _combined_trace(stimulus: FIFOStimulus, dut_responses, sw_responses, mismatches) -> list:
    mismatches_by_cycle = {}
    for mismatch in mismatches:
        mismatches_by_cycle.setdefault(mismatch.get("cycle"), []).append(mismatch)

    trace = []
    for txn, dut_resp, sw_resp in zip(stimulus.transactions, dut_responses, sw_responses):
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
                "dut_outputs": _dut_output_dump(dut_resp),
                "sw_expected": sw_resp.model_dump(),
                "mismatches": mismatches_by_cycle.get(txn.cycle, []),
            }
        )
    return trace


@cocotb.test()
async def fifo_llm_vs_software_test(dut):
    cocotb.start_soon(Clock(dut.syn_clock, 10, units="ns").start())

    output_dir = Path(os.getenv("COCOTB_OUTPUT_DIR", str(ROOT_DIR / "output" / "cocotb")))
    output_dir.mkdir(parents=True, exist_ok=True)

    stimulus = _load_stimulus()

    sw_model = FIFOSoftwareModel(depth=32, width=16)
    sw_responses = sw_model.run(stimulus)

    dut.syn_reset.value = 0
    dut.write.value = 0
    dut.read.value = 0
    dut.data_write.value = 0

    dut_responses = []

    for txn in stimulus.transactions:
        dut.syn_reset.value = txn.syn_reset
        dut.write.value = txn.wr_en
        dut.read.value = txn.rd_en
        dut.data_write.value = txn.wr_data

        await RisingEdge(dut.syn_clock)
        await ReadOnly()

        dut_resp = FIFOResponse(
            cycle=txn.cycle,
            count=0,  # internal count not exposed by DUT
            empty=_int_sig(dut.empty),
            full=_int_sig(dut.full),
            data_read=_int_sig(dut.data_read),
            source="dut",
        )
        dut_responses.append(dut_resp)
        await FallingEdge(dut.syn_clock)

    mismatches = compare_responses(dut_responses, sw_responses, stimulus=stimulus)
    print_report(mismatches, stimulus.stimulus_id)

    hits = evaluate_coverage(stimulus, sw_responses)
    score = fitness_score(hits)

    with open(output_dir / "stim_001.json", "w") as f:
        f.write(stimulus.model_dump_json(indent=2))

    with open(output_dir / "dut_responses.json", "w") as f:
        json.dump([_dut_output_dump(r) for r in dut_responses], f, indent=2)

    with open(output_dir / "sw_responses.json", "w") as f:
        json.dump([r.model_dump() for r in sw_responses], f, indent=2)

    with open(output_dir / "coverage_hits.json", "w") as f:
        json.dump(hits, f, indent=2)

    with open(output_dir / "mismatches.json", "w") as f:
        json.dump(mismatches, f, indent=2)

    with open(output_dir / "combined_trace.json", "w") as f:
        json.dump(_combined_trace(stimulus, dut_responses, sw_responses, mismatches), f, indent=2)

    if mismatches:
        raise AssertionError(f"Scoreboard found {len(mismatches)} mismatches")

    dut._log.info("Coverage score = %s / 12", score)
