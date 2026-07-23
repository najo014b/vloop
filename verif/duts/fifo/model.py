"""
FIFO reference DUT package - input #2 (golden model) + the stimulus schema.

This re-expresses the original FIFOSoftwareModel against the generic GoldenModel
contract: fields are named after the RTL ports (syn_reset/write/read/data_write)
and the response carries the DUT-observable outputs (empty/full/data_read) plus
the internal `count` the coverage predicates need.
"""
from __future__ import annotations

import sys
from collections import deque
from pathlib import Path
from typing import Dict, List

# Make the generic core importable regardless of how this package is loaded.
_VERIF = Path(__file__).resolve().parents[2]
if str(_VERIF) not in sys.path:
    sys.path.insert(0, str(_VERIF))

from core.schema import Field, FieldKind, TransactionSchema  # noqa: E402

DEPTH = 32
WIDTH = 16
_MASK = (1 << WIDTH) - 1


class FifoGolden:
    # DUT-observable outputs (what the scoreboard compares against the RTL).
    output_fields: List[str] = ["empty", "full", "data_read"]

    def __init__(self, depth: int = DEPTH) -> None:
        self.depth = depth
        self.reset()

    def reset(self) -> None:
        self.mem: deque = deque([], maxlen=self.depth)
        self.last_read = 0

    def initial_response(self) -> Dict[str, int]:
        return {"count": 0, "empty": 1, "full": 0, "data_read": 0}

    def step(self, txn: Dict[str, int]) -> Dict[str, int]:
        if txn.get("syn_reset", 0) == 1:
            self.reset()
            return {"count": 0, "empty": 1, "full": 0, "data_read": 0}

        do_write = txn.get("write", 0) == 1 and len(self.mem) < self.depth
        do_read = txn.get("read", 0) == 1 and len(self.mem) > 0
        if do_read:
            self.last_read = self.mem.popleft()
        if do_write:
            self.mem.append(txn.get("data_write", 0) & _MASK)

        count = len(self.mem)
        return {
            "count": count,
            "empty": 1 if count == 0 else 0,
            "full": 1 if count == self.depth else 0,
            "data_read": self.last_read,
        }


GOLDEN = FifoGolden()

# Values the LLM-generated stimulus MUST include (checked by StimulusValidator),
# mirroring the original FIFO requirement that data corners 0x0000 and 0x00FF
# both appear (bins B11/B12).
MANDATORY_VALUES = {"data_write": [0x0000, 0x00FF]}

# Stimulus schema: RTL port names, with the spec-relevant data corners hinted so
# bins B11 (0x0000) and B12 (0x00FF) are reachable.
SCHEMA = TransactionSchema([
    Field("syn_reset", 0, 1, FieldKind.RESET, mutable=False),
    Field("write", 0, 1, FieldKind.CONTROL),
    Field("read", 0, 1, FieldKind.CONTROL),
    Field("data_write", 0, _MASK, FieldKind.DATA,
          explicit_corners=(0x0000, 0x00FF, 0xFF00, 0xFFFF, 0x5555, 0xAAAA)),
])
