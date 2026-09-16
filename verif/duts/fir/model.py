"""
FIR filter reference DUT package - golden model + stimulus schema.

Cycle-accurate model of ``verif/duts/fir/fir_golden/fir_golden.vhd``
(entity ``FIR_Filter``): a 32-tap symmetric FIR over signed 16-bit samples
with signed 11-bit coefficients, accumulating into a signed 32-bit result.

The RTL is two registered stages, both clocked off the same edge and both
reading the PRE-EDGE delay line:

    stage 1  delay_line shifts, delay_line(0) <= signed(data_in)
    stage 2  final_sum  <= sum(delay_line(i) * coeffs(i))   -- pre-edge taps
    output   data_out   <= final_sum                        -- concurrent

So the sample presented on cycle n first influences ``data_out`` on cycle
n+2: one edge to enter the delay line, one more for the MAC to register.
``step`` reproduces that by computing the accumulator from the current tap
state BEFORE shifting the new sample in.

ENCODING
--------
The RTL reinterprets its ports with ``signed()``, and the cocotb driver
samples ``std_logic_vector`` as an unsigned integer. So the stimulus and
the response are both raw bit patterns:

    data_in   0..65535         two's-complement 16-bit on the wire
    data_out  0..2**32-1       two's-complement 32-bit on the wire

The model converts to signed internally and masks back to the unsigned
representation on the way out, so its numbers line up with what the
scoreboard actually reads off the DUT.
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

DATA_WIDTH = 16
ACC_WIDTH = 32
TAPS = 32

_IN_MASK = (1 << DATA_WIDTH) - 1
_ACC_MASK = (1 << ACC_WIDTH) - 1

#: Coefficients, in the order the RTL declares them (coeffs(0) multiplies
#: the newest sample, delay_line(0)).
COEFFS = (
    -17, -20, -26, -31, -29, -15, 20, 82,
    174, 294, 437, 591, 741, 873, 971, 1023,
    1023, 971, 873, 741, 591, 437, 294, 174,
    82, 20, -15, -29, -31, -26, -20, -17,
)

def to_signed(value: int, width: int) -> int:
    """Interpret a raw ``width``-bit pattern as two's complement."""
    value &= (1 << width) - 1
    return value - (1 << width) if value >> (width - 1) else value

class FirGolden:
    """Reference (spec-correct) behavioural model of the 32-tap FIR.

    Implements the ``GoldenModel`` protocol from ``core.adapter`` via
    ``step``. Holds the delay line and the registered accumulator,
    matching the RTL's two processes one for one.
    """

    # DUT-observable outputs (what the scoreboard compares against the RTL).
    # data_out is the only port the design drives.
    output_fields: List[str] = ["data_out"]

    def __init__(self, taps: int = TAPS) -> None:
        """Create a FIR golden model with the given tap count."""
        self.taps = taps
        self.reset()

    def reset(self) -> None:
        """Clear the delay line and the registered sum."""
        self.delay: List[int] = [0] * self.taps
        self.final_sum = 0
        # Samples ingested since the last reset, saturating at ``taps``.
        # Not an RTL port - exposed only for the coverage report, never
        # compared by the scoreboard.
        self.fill = 0

    def initial_response(self) -> Dict[str, int]:
        """Response state before cycle zero."""
        return {"data_out": 0, "fill": 0, "acc": 0}

    def step(self, txn: Dict[str, int]) -> Dict[str, int]:
        """Advance one cycle and return the resulting outputs.

        ``reset`` takes priority and clears both stages, matching the RTL
        where each process tests ``reset`` independently. Otherwise the
        accumulator is computed over the PRE-EDGE delay line and the new
        sample is shifted in afterwards - the order that makes this model
        agree with the RTL's non-blocking semantics.
        """

        if txn.get("reset", 0) == 1:
            self.reset()
            return {"data_out": 0, "fill": 0, "acc": 0}

        # Stage 2 reads the taps as they are BEFORE this edge.
        acc = sum(
            self.delay[i] * COEFFS[i]
            for i in range(self.taps)
        )

        # Stage 1 shifts the new sample in.
        sample = to_signed(txn.get("data_in", 0), DATA_WIDTH)
        self.delay = [sample] + self.delay[:-1]

        if self.fill < self.taps:
            self.fill += 1

        self.final_sum = acc

        return {
            # Unsigned wire representation, matching what cocotb samples.
            "data_out": self.final_sum & _ACC_MASK,
            "fill": self.fill,
            "acc": self.final_sum,
        }

GOLDEN = FirGolden()

# Values the LLM-generated stimulus MUST include (checked by
# StimulusValidator): the zero sample and the two extremes of the signed
# 16-bit range, which bins F3/F4/F5 are defined in terms of.
MANDATORY_VALUES = {"data_in": [0x0000, 0x7FFF, 0x8000]}

# Stimulus schema: RTL port names. ``reset`` follows the reset convention;
# ``data_in`` is the raw 16-bit pattern the RTL reinterprets as signed, so
# the corners are given as bit patterns (0x8000 is the most negative value,
# 0xFFFF is -1).
SCHEMA = TransactionSchema([
    Field("reset", 0, 1, FieldKind.RESET, mutable=False),
    Field("data_in", 0, _IN_MASK, FieldKind.DATA,
          explicit_corners=(0x0000, 0x0001, 0x7FFF, 0x8000,
                            0xFFFF, 0x5555, 0xAAAA)),
])
