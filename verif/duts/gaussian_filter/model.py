"""
Gaussian filter reference DUT package - input #2 (golden model) + schema.

Cycle-accurate model of the 3x3 Gaussian filter in
``rtl_dir/gaussian_filter.vhd`` (entity ``g_filter_cgat``). Fields are named
after the RTL ports (rst/pixel_in/valid_in); the response carries the
DUT-observable outputs (pixel_out/valid_out) plus a few internal signals
(col_count/row_count/accepted) the coverage predicates use.

The RTL is a streaming line-buffered pipeline:

    kernel = 1 2 1 / 2 4 2 / 1 2 1  (sum 16), output = (window . kernel) >> 4

Timing: the driver applies inputs, waits for the rising edge (which clocks the
line buffers, the 3x3 window, and the three valid/mult/acc pipeline stages) and
then samples the outputs. ``step`` reproduces the RTL's non-blocking semantics
exactly - every next-state value is computed from the pre-edge state and only
committed at the end - so it is cycle-accurate against the RTL.

Reachability note: ``valid_out`` only rises once two full image rows have been
buffered (``row_count >= 2``). With the RTL's default ``IMAGE_WIDTH = 640`` that
needs ~2*640 valid input cycles, so a 50-transaction run exercises the input /
line-buffer / priming behaviour (what the coverage bins below target) rather
than steady-state filtered output. Raise ``num_transactions`` (and keep the RTL
generic in sync) to reach ``valid_out``.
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

DATA_WIDTH = 8
IMAGE_WIDTH = 640  # matches the RTL generic default
_MASK = (1 << DATA_WIDTH) - 1
_MULT_MASK = (1 << (DATA_WIDTH + 4)) - 1
_ACC_MASK = (1 << (DATA_WIDTH + 8)) - 1

# Gaussian kernel coefficients (sum = 16), row-major over the 3x3 window.
_KERNEL = (1, 2, 1,
           2, 4, 2,
           1, 2, 1)
_WIN_KEYS = ("00", "01", "02", "10", "11", "12", "20", "21", "22")


class GaussianGolden:
    # DUT-observable outputs (what the scoreboard compares against the RTL).
    output_fields: List[str] = ["pixel_out", "valid_out"]

    def __init__(self, image_width: int = IMAGE_WIDTH) -> None:
        self.image_width = image_width
        self.reset()

    def reset(self) -> None:
        self.lb0 = [0] * self.image_width
        self.lb1 = [0] * self.image_width
        self.col = 0
        self.row = 0
        self.win = {k: 0 for k in _WIN_KEYS}
        self.mult = {k: 0 for k in _WIN_KEYS}
        self.acc = 0
        self.final = 0
        self.valid1 = 0
        self.valid2 = 0
        self.valid3 = 0

    def initial_response(self) -> Dict[str, int]:
        return {"pixel_out": 0, "valid_out": 0, "col_count": 0, "row_count": 0, "accepted": 0}

    def _response(self, accepted: int) -> Dict[str, int]:
        return {
            "pixel_out": self.final,
            "valid_out": self.valid3,
            "col_count": self.col,
            "row_count": self.row,
            "accepted": accepted,
        }

    def step(self, txn: Dict[str, int]) -> Dict[str, int]:
        if txn.get("rst", 0) == 1:
            self.reset()
            return self._response(accepted=0)

        pixel_in = txn.get("pixel_in", 0) & _MASK
        valid_in = 1 if txn.get("valid_in", 0) == 1 else 0

        # --- compute next-state values from the pre-edge state (non-blocking) ---
        new_valid1 = 0
        new_win = dict(self.win)       # window holds unless a new pixel arrives
        new_lb0 = self.lb0             # updated in place below only on valid_in
        new_lb1 = self.lb1
        new_col, new_row = self.col, self.row

        if valid_in == 1:
            new_win["00"] = self.win["01"]
            new_win["01"] = self.win["02"]
            new_win["02"] = pixel_in
            new_win["10"] = self.win["11"]
            new_win["11"] = self.win["12"]
            new_win["12"] = self.lb0[self.col]
            new_win["20"] = self.win["21"]
            new_win["21"] = self.win["22"]
            new_win["22"] = self.lb1[self.col]

            # line buffers shift down a row (RHS uses pre-edge lb0 value).
            prev_lb0 = self.lb0[self.col]
            new_lb0 = list(self.lb0)
            new_lb1 = list(self.lb1)
            new_lb0[self.col] = pixel_in
            new_lb1[self.col] = prev_lb0

            if self.col == self.image_width - 1:
                new_col, new_row = 0, self.row + 1
            else:
                new_col = self.col + 1

            if self.row >= 2 and self.col >= 2:
                new_valid1 = 1

        # pipeline stage 1: multiply the (pre-edge) window by the kernel.
        new_mult = dict(self.mult)
        if self.valid1 == 1:
            for coef, key in zip(_KERNEL, _WIN_KEYS):
                new_mult[key] = (self.win[key] * coef) & _MULT_MASK
        new_valid2 = self.valid1

        # pipeline stage 2: accumulate the (pre-edge) products.
        new_acc = self.acc
        if self.valid2 == 1:
            new_acc = sum(self.mult.values()) & _ACC_MASK
        new_valid3 = self.valid2

        # pipeline stage 3: normalise (divide by 16 == right shift 4).
        new_final = self.final
        if self.valid3 == 1:
            new_final = (self.acc >> 4) & _MASK

        # --- commit ---
        self.win = new_win
        self.lb0, self.lb1 = new_lb0, new_lb1
        self.col, self.row = new_col, new_row
        self.mult = new_mult
        self.acc, self.final = new_acc, new_final
        self.valid1, self.valid2, self.valid3 = new_valid1, new_valid2, new_valid3

        return self._response(accepted=valid_in)


GOLDEN = GaussianGolden()

# Values the LLM-generated stimulus MUST include (checked by StimulusValidator):
# the black / white pixel corners.
MANDATORY_VALUES = {"pixel_in": [0x00, 0xFF]}

# Stimulus schema: RTL port names. ``rst`` is driven by the reset convention,
# ``valid_in`` gates the stream, ``pixel_in`` is the 8-bit pixel with the
# spec-relevant intensity corners hinted.
SCHEMA = TransactionSchema([
    Field("rst", 0, 1, FieldKind.RESET, mutable=False),
    Field("valid_in", 0, 1, FieldKind.CONTROL),
    Field("pixel_in", 0, _MASK, FieldKind.DATA,
          explicit_corners=(0x00, 0x01, 0x7F, 0x80, 0xFF, 0x55, 0xAA)),
])
