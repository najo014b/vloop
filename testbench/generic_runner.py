"""
Generic cocotb runner (pytest entry point).

Invoked as a subprocess by the engine's DUT runner. All DUT-specific settings
arrive via env GENERIC_RUN_JSON so this file never names a DUT:

    {
      "sources":   ["<rtl file>", ...],
      "toplevel":  "<top entity/module>",
      "module":    "generic_cocotb",
      "simulator": "ghdl",
      "build_dir": "<sim build dir>"
    }

STIMULUS_JSON / GENERIC_CONFIG_JSON / COCOTB_OUTPUT_DIR are inherited from the
environment and forwarded into the cocotb subprocess.
"""
from __future__ import annotations

import json
import os
from pathlib import Path

from cocotb_test.simulator import run

ROOT_DIR = Path(__file__).resolve().parents[1]


def test_generic_dut():
    cfg = json.loads(os.environ["GENERIC_RUN_JSON"])
    sources = [str(Path(s)) for s in cfg["sources"]]
    vhdl = [s for s in sources if s.lower().endswith((".vhd", ".vhdl"))]
    verilog = [s for s in sources if s.lower().endswith((".v", ".sv", ".svh"))]

    pythonpath = os.pathsep.join([
        str(ROOT_DIR / "testbench"),
        str(ROOT_DIR / "verif"),
        os.getenv("PYTHONPATH", ""),
    ])

    extra_env = {
        "PYTHONPATH": pythonpath,
        "STIMULUS_JSON": os.environ["STIMULUS_JSON"],
        "GENERIC_CONFIG_JSON": os.environ["GENERIC_CONFIG_JSON"],
        "COCOTB_OUTPUT_DIR": os.environ.get("COCOTB_OUTPUT_DIR", ""),
    }

    kwargs = dict(
        toplevel=cfg["toplevel"],
        module=cfg.get("module", "generic_cocotb"),
        simulator=cfg.get("simulator", "ghdl"),
        sim_build=cfg.get("build_dir", str(ROOT_DIR / "output" / "cocotb_build")),
        extra_env=extra_env,
    )
    if vhdl:
        kwargs["vhdl_sources"] = vhdl
    if verilog:
        kwargs["verilog_sources"] = verilog

    run(**kwargs)
