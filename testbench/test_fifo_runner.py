from __future__ import annotations

import os
import shutil
from datetime import datetime
from pathlib import Path

from cocotb_test.simulator import run


ROOT_DIR = Path(__file__).resolve().parents[1]
COCOTB_RESULT_FILES = (
    "stim_001.json",
    "dut_responses.json",
    "sw_responses.json",
    "coverage_hits.json",
    "mismatches.json",
    "combined_trace.json",
)


def _prepare_cocotb_output_dir() -> Path:
    env_output_dir = os.getenv("COCOTB_OUTPUT_DIR")
    if env_output_dir:
        output_dir = Path(env_output_dir)
        output_dir.mkdir(parents=True, exist_ok=True)
        return output_dir

    output_dir = ROOT_DIR / "output" / "cocotb"
    archive_root = ROOT_DIR / "output" / "cocotb_archive"

    old_files = [output_dir / name for name in COCOTB_RESULT_FILES if (output_dir / name).exists()]
    if old_files:
        archive_dir = archive_root / datetime.now().strftime("%Y%m%d_%H%M%S")
        archive_dir.mkdir(parents=True, exist_ok=True)
        for old_file in old_files:
            shutil.move(str(old_file), str(archive_dir / old_file.name))

    output_dir.mkdir(parents=True, exist_ok=True)
    (ROOT_DIR / "output" / "latest_cocotb_run.txt").write_text(str(output_dir), encoding="utf-8")
    return output_dir


def test_fifo_vhdl_with_saved_stimulus():
    stimulus_json = os.getenv("STIMULUS_JSON")
    latest_run_file = ROOT_DIR / "output" / "latest_run.txt"

    if stimulus_json is None and latest_run_file.exists():
        run_dir = Path(latest_run_file.read_text(encoding="utf-8").strip())
        if not run_dir.is_absolute():
            run_dir = ROOT_DIR / run_dir
        latest_stimulus = run_dir / "stim_001.json"
        if latest_stimulus.exists():
            stimulus_json = str(latest_stimulus)

    if stimulus_json is None:
        stimulus_json = str(ROOT_DIR / "output" / "stim_001.json")

    if not Path(stimulus_json).exists():
        raise FileNotFoundError(
            f"Stimulus file not found: {stimulus_json}. "
            "Run verif/main.py first or set STIMULUS_JSON."
        )

    source_stimulus = Path(stimulus_json).resolve()
    stimulus_text = source_stimulus.read_text(encoding="utf-8")
    cocotb_output_dir = _prepare_cocotb_output_dir()
    stable_stimulus = cocotb_output_dir / "input_stimulus.json"
    stable_stimulus.write_text(stimulus_text, encoding="utf-8")

    pythonpath = os.pathsep.join(
        [
            str(ROOT_DIR / "testbench"),
            str(ROOT_DIR / "verif"),
            str(ROOT_DIR / "software_model"),
            str(ROOT_DIR / "rtl_dir"),
        ]
    )

    extra_env = {
        "PYTHONPATH": pythonpath + os.pathsep + os.getenv("PYTHONPATH", ""),
        "STIMULUS_JSON": str(stable_stimulus),
        "COCOTB_OUTPUT_DIR": str(cocotb_output_dir),
    }

    run(
        vhdl_sources=[str(ROOT_DIR / "rtl_dir" / "fifo.vhd")],
        toplevel="fifo",
        module="test_fifo_cocotb",
        simulator="ghdl",
        sim_build=str(ROOT_DIR / "output" / "cocotb_build"),
        extra_env=extra_env,
    )
