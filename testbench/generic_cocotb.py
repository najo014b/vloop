"""
Generic cocotb driver - DUT-agnostic.

Drives any single-clock synchronous DUT cycle-by-cycle from a stimulus JSON,
using a field->signal map supplied via GENERIC_CONFIG_JSON, and samples every
mapped output each cycle into dut_responses.json. It computes no correctness
itself - the generic engine scoreboards the dumped responses against the golden
model. This one file therefore works for every DUT package.

Config (env GENERIC_CONFIG_JSON):
    {
      "clock":   "<dut clock signal>",
      "inputs":  {"<field>": "<dut input signal>", ...},
      "outputs": {"<field>": "<dut output signal>", ...},
      "output_dir": "<dir to write dut_responses.json>"
    }
Stimulus path comes from env STIMULUS_JSON.
"""
from __future__ import annotations

import json
import os
from pathlib import Path

import cocotb
from cocotb.clock import Clock
from cocotb.triggers import FallingEdge, ReadOnly, RisingEdge


@cocotb.test()
async def generic_dut_test(dut):
    cfg = json.loads(os.environ["GENERIC_CONFIG_JSON"])
    stimulus = json.loads(Path(os.environ["STIMULUS_JSON"]).read_text(encoding="utf-8"))
    transactions = stimulus["transactions"]

    clock = cfg["clock"]
    inputs = cfg["inputs"]    # field -> dut input signal
    outputs = cfg["outputs"]  # field -> dut output signal
    out_dir = Path(cfg["output_dir"])
    out_dir.mkdir(parents=True, exist_ok=True)

    cocotb.start_soon(Clock(getattr(dut, clock), 10, units="ns").start())

    # Initialise all driven inputs low.
    for sig in inputs.values():
        getattr(dut, sig).value = 0

    responses = []
    for txn in transactions:
        for field_name, sig in inputs.items():
            if field_name in txn:
                getattr(dut, sig).value = int(txn[field_name])

        await RisingEdge(getattr(dut, clock))
        await ReadOnly()

        resp = {"cycle": txn.get("cycle"), "source": "dut"}
        for field_name, sig in outputs.items():
            resp[field_name] = int(getattr(dut, sig).value)
        responses.append(resp)

        await FallingEdge(getattr(dut, clock))

    (out_dir / "dut_responses.json").write_text(json.dumps(responses, indent=2), encoding="utf-8")
    # Scoreboarding happens in the engine; emit empty mismatches to satisfy the
    # runner contract (presence of the file == cocotb completed).
    (out_dir / "mismatches.json").write_text("[]", encoding="utf-8")
