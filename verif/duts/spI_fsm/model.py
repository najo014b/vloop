"""
SPC_FSM reference DUT package - input #2 (golden model) + the stimulus schema.

Models the simple request/acknowledge handshake FSM in
``rtl_dir/SPC_FSM.vhd`` (entity ``SPC_FSM_stuck``). Fields are named after the
RTL ports (rst/req/ready/data_in) and the response carries the DUT-observable
outputs (ack/busy/done/data_out) plus the internal ``state`` the coverage
predicates need.

Timing note: the generic cocotb driver applies the transaction inputs, waits
for the rising edge (which registers ``present_state <= next_state``) and then
samples the combinational outputs. ``step`` therefore advances the state first
and then computes the outputs from the *new* state, exactly matching that
sample point.

This is the *golden* (spec-correct) behaviour: on ``COMPLETE`` the handshake
returns to ``IDLE`` after pulsing ``done`` for one cycle. The RTL entity is the
buggy ``_stuck`` variant that stays in ``COMPLETE`` forever, so the scoreboard
will flag the divergence when run in DUT mode.
"""
from __future__ import annotations

import sys
from pathlib import Path
from typing import Dict, List

# Make the generic core importable regardless of how this package is loaded.
_VERIF = Path(__file__).resolve().parents[2]
if str(_VERIF) not in sys.path:
    sys.path.insert(0, str(_VERIF))

from core.schema import Field, FieldKind, TransactionSchema  # noqa: E402

WIDTH = 8
_MASK = (1 << WIDTH) - 1

# FSM states (exported so coverage.py can reference them symbolically).
IDLE, SEND_ACK, TRANSFER, COMPLETE = 0, 1, 2, 3

class SpcFsmGolden:
    """Reference (spec-correct) behavioral model of the request/acknowledge
    handshake FSM.

    Four states: IDLE -> SEND_ACK -> TRANSFER -> COMPLETE -> IDLE. Unlike the
    buggy RTL (``SPC_FSM_stuck``), this golden model returns to IDLE after
    COMPLETE, i.e. ``done`` is a one-cycle pulse rather than a terminal state.
    Implements the ``GoldenModel`` protocol from ``core.adapter`` via ``step``.
    """

    # DUT-observable outputs (what the scoreboard compares against the RTL).
    output_fields: List[str] = ["ack", "busy", "done", "data_out"]

    def __init__(self) -> None:
        """Create the FSM golden model, starting in IDLE."""
        self.reset()

    def reset(self) -> None:
        """Return the FSM to IDLE."""
        self.state = IDLE

    @staticmethod
    def _next_state(state: int, req: int, ready: int) -> int:
        """Compute the next FSM state (combinational next-state logic).

        IDLE waits for ``req``; SEND_ACK always advances to TRANSFER;
        TRANSFER waits for ``ready`` before advancing to COMPLETE; COMPLETE
        returns to IDLE (spec behavior - the RTL under test instead sticks
        in COMPLETE, which is the bug this model is designed to expose).
        """
        if state == IDLE:
            return SEND_ACK if req == 1 else IDLE
        if state == SEND_ACK:
            return TRANSFER
        if state == TRANSFER:
            return COMPLETE if ready == 1 else TRANSFER
        if state == COMPLETE:
            return IDLE  # golden: complete pulse, then back to idle (RTL is stuck here)
        return IDLE

    @staticmethod
    def _outputs(state: int, data_in: int) -> Dict[str, int]:
        """Combinational output decode for the given state.

        ack/busy pulse during SEND_ACK, busy stays asserted through TRANSFER
        while data_in is passed through to data_out, and done pulses during
        COMPLETE. IDLE drives all outputs low.
        """
        ack = busy = done = 0
        data_out = 0
        if state == SEND_ACK:
            ack, busy = 1, 1
        elif state == TRANSFER:
            busy, data_out = 1, data_in
        elif state == COMPLETE:
            done = 1
        return {"state": state, "ack": ack, "busy": busy, "done": done, "data_out": data_out}

    def initial_response(self) -> Dict[str, int]:
        """Response for cycle 0, before any transaction is applied: IDLE outputs."""
        return self._outputs(IDLE, 0)

    def step(self, txn: Dict[str, int]) -> Dict[str, int]:
        """Advance the FSM by one clock edge and return the sampled outputs.

        Matches the cocotb driver's timing: inputs are applied, the state
        register updates on the rising edge (``rst`` takes priority over the
        next-state logic), and outputs are then decoded combinationally from
        the *new* state - so this returns the same values the RTL would
        present after that same edge.
        """
        if txn.get("rst", 0) == 1:
            self.state = IDLE
        else:
            self.state = self._next_state(
                self.state, txn.get("req", 0), txn.get("ready", 0)
            )
        return self._outputs(self.state, txn.get("data_in", 0) & _MASK)

GOLDEN = SpcFsmGolden()

# Values the LLM-generated stimulus MUST include (checked by StimulusValidator):
# the data-path corners that should pass through in the TRANSFER state.
MANDATORY_VALUES = {"data_in": [0x00, 0xFF]}

# Stimulus schema: RTL port names. ``rst`` is driven by the reset convention
# (asserted at cycle 0), req/ready are the handshake controls, data_in is the
# 8-bit payload with the spec-relevant corners hinted.
SCHEMA = TransactionSchema([
    Field("rst", 0, 1, FieldKind.RESET, mutable=False),
    Field("req", 0, 1, FieldKind.CONTROL),
    Field("ready", 0, 1, FieldKind.CONTROL),
    Field("data_in", 0, _MASK, FieldKind.DATA,
          explicit_corners=(0x00, 0x01, 0x7F, 0x80, 0xFF, 0x55, 0xAA)),
])
