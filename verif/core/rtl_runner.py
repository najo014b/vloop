"""
Runs one stimulus through an RTL design via the generic cocotb driver
(testbench/generic_cocotb.py, spawned through testbench/generic_runner.py).

Used for driving the DUT under test, and - when the golden model is itself
RTL instead of Python/C/C++/SystemC - for driving that reference design the
same way. Both cases are just "simulate this RTL with this stimulus, read
back dut_responses.json", so the logic lives here once.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional


def ghdl_path_env() -> str:
    """PATH with the winget-installed GHDL/make bins added, if present (Windows)."""
    parts = [os.environ.get("PATH", "")]
    lad = os.environ.get("LOCALAPPDATA")
    if lad:
        parts += [
            str(Path(lad) / "Microsoft" / "WinGet" / "Packages"
                / "ghdl.ghdl.ucrt64.mcode_Microsoft.Winget.Source_8wekyb3d8bbwe" / "bin"),
            str(Path(lad) / "Microsoft" / "WinGet" / "Packages"
                / "ezwinports.make_Microsoft.Winget.Source_8wekyb3d8bbwe" / "bin"),
        ]
    return os.pathsep.join(parts)


def run_rtl_stimulus(
    root_dir: Path,
    stimulus: Dict[str, Any],
    output_dir: str,
    clock_signal: str,
    input_signal_map: Dict[str, str],
    output_signal_map: Dict[str, str],
    rtl_sources: List[str],
    toplevel: str,
    cocotb_module: str = "generic_cocotb",
    simulator: str = "ghdl",
    build_dir: Optional[str] = None,
) -> List[Dict[str, int]]:
    """Simulate one RTL design for one stimulus, return its sampled output
    responses. Spawns the generic cocotb runner as a subprocess."""
    out = Path(output_dir)
    out.mkdir(parents=True, exist_ok=True)
    stim_path = (out / "candidate_stimulus.json").resolve()
    stim_path.write_text(json.dumps(stimulus, indent=2), encoding="utf-8")

    cfg = {"clock": clock_signal, "inputs": input_signal_map, "outputs": output_signal_map,
           "output_dir": str(out.resolve())}

    env = os.environ.copy()
    env["PATH"] = ghdl_path_env()
    env["STIMULUS_JSON"] = str(stim_path)
    env["COCOTB_OUTPUT_DIR"] = str(out.resolve())
    env["GENERIC_CONFIG_JSON"] = json.dumps(cfg)
    env["GENERIC_RUN_JSON"] = json.dumps({
        "sources": rtl_sources,
        "toplevel": toplevel,
        "module": cocotb_module,
        "simulator": simulator,
        "build_dir": build_dir or str(root_dir / "output" / "cocotb_build"),
    })

    completed = subprocess.run(
        [sys.executable, "-m", "pytest", "testbench/generic_runner.py", "-q"],
        cwd=root_dir, env=env, capture_output=True, text=True,
    )
    (out / "pytest_stdout.txt").write_text(completed.stdout, encoding="utf-8")
    (out / "pytest_stderr.txt").write_text(completed.stderr, encoding="utf-8")

    resp_path = out / "dut_responses.json"
    if not resp_path.exists():
        raise RuntimeError(
            f"cocotb produced no dut_responses.json for {stimulus.get('stimulus_id')} "
            f"(pytest exit {completed.returncode}); see {out}")
    return json.loads(resp_path.read_text(encoding="utf-8"))
