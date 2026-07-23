"""
FIFO_UART cross-module DUT package - GOLDEN-FREE (input #2 without a reference
model) + stimulus schema.

Targets the *hierarchical* wrapper ``rtl_dir/FIFO_UART/TOP_WRAPPER.vhd`` (entity
``f_uart_wfsm``), which instantiates two sub-modules:

    f_uart_wfsm (top)
      |- fifo            (rtl_dir/FIFO_UART/FIFO.vhd)
      |- UART_TX_wfsm    (rtl_dir/FIFO_UART/UART_TX.vhd)
      |- control FSM     (IDLE -> READ_FIFO -> START_UART)

The generic cocotb driver only ever drives / samples the *top wrapper* ports
(clk, rst, write, data_write -> tx_serial, fifo_full, fifo_empty); the two
sub-modules are internal to the RTL and are not visible here.

This file defines no ``GOLDEN`` / ``build_golden()``, so the engine runs in
"assertion mode": there is no software twin recomputing expected outputs. The
RTL is executed via the generic cocotb driver and its response trace is judged
purely by coverage.py's BINS (what to exercise) + ASSERTIONS (per-cycle
invariants - the pass/fail oracle). See verif/duts/fifo_uart/coverage.py.

Consequence of having no golden: BINS/ASSERTIONS may reference ONLY the
stimulus fields and the sampled DUT outputs (tx_serial / fifo_full /
fifo_empty) - not internal signals like FIFO occupancy or FSM state, since
nothing computes those without a golden.
"""
from __future__ import annotations

import sys
from pathlib import Path

# Make the generic core importable regardless of how this package is loaded.
_VERIF = Path(__file__).resolve().parents[2]
if str(_VERIF) not in sys.path:
    sys.path.insert(0, str(_VERIF))

from core.schema import Field, FieldKind, TransactionSchema  # noqa: E402

# Wrapper generics (TOP_WRAPPER.vhd).
WIDTH = 8
_MASK = (1 << WIDTH) - 1

# NOTE: no GOLDEN and no build_golden() here -> golden-free assertion mode.

# DUT-observable outputs the generic driver samples each cycle (must match the
# keys of output_signal_map in dut.json).
OUTPUT_FIELDS = ["tx_serial", "fifo_full", "fifo_empty"]

# Values the stimulus MUST include (checked by the StimulusValidator): the
# data corners the coverage cares about entering the FIFO.
MANDATORY_VALUES = {"data_write": [0x00, 0xFF]}

# Stimulus schema: top-wrapper input ports (clk excluded, it is the clock).
SCHEMA = TransactionSchema([
    Field("rst", 0, 1, FieldKind.RESET, mutable=False),
    Field("write", 0, 1, FieldKind.CONTROL),
    Field("data_write", 0, _MASK, FieldKind.DATA,
          explicit_corners=(0x00, 0x01, 0x7F, 0x80, 0xFF, 0x55, 0xAA)),
])
