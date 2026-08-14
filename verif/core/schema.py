"""
Stimulus schema shared by the GA, the LLM generator and the cocotb driver.

A stimulus is just a list of transactions, and a transaction is a dict of
field name -> int plus a "cycle" number. The schema lists which fields exist
and their ranges, so none of the driving code needs to know port names.

Most DUTs get their schema auto-built from the RTL ports (schema_from_ports).
A DUT with its own transaction-level BFM can hand-write a schema instead
(byte, baud_div, inject_error, ...) as long as the golden model and testbench
use the same field names.
"""
from __future__ import annotations

from dataclasses import dataclass
from enum import Enum
from typing import Dict, List


class FieldKind(str, Enum):
    RESET = "reset"      # asserted at cycle 0 by convention; rarely mutated
    CONTROL = "control"  # 1-bit-ish enable / mode line
    DATA = "data"        # multi-bit payload


@dataclass(frozen=True)
class Field:
    """One drivable stimulus field."""
    name: str
    low: int
    high: int
    kind: FieldKind
    mutable: bool = True
    # extra values worth forcing (protocol magic bytes etc), added into corners()
    explicit_corners: tuple = ()

    def clamp(self, value: int) -> int:
        return max(self.low, min(self.high, int(value)))

    def corners(self) -> List[int]:
        """Boundary values worth forcing for this field."""
        hinted = [v for v in self.explicit_corners if self.low <= v <= self.high]
        if self.high <= self.low:
            return sorted({self.low, *hinted})
        if self.kind is FieldKind.DATA and self.high > 1:
            mid = (self.low + self.high) // 2
            walking = [v for v in (1, self.high >> 1, self.high ^ (self.high >> 1)) if self.low <= v <= self.high]
            alt = [v for v in (self._alt_pattern(0x5), self._alt_pattern(0xA)) if self.low <= v <= self.high]
            return sorted({self.low, self.high, mid, *walking, *alt, *hinted})
        return sorted({self.low, self.high, *hinted})

    def _alt_pattern(self, nibble: int) -> int:
        out = 0
        bits = max(1, self.high.bit_length())
        for shift in range(0, bits, 4):
            out |= (nibble << shift)
        return out & self.high


class TransactionSchema:
    """List of drivable fields plus the reset convention."""

    def __init__(self, fields: List[Field], reset_value_at_cycle0: int = 1) -> None:
        if not fields:
            raise ValueError("TransactionSchema requires at least one field")
        self.fields = list(fields)
        self._by_name = {f.name: f for f in self.fields}
        self.reset_value_at_cycle0 = reset_value_at_cycle0

    # accessors

    @property
    def names(self) -> List[str]:
        return [f.name for f in self.fields]

    @property
    def mutable_fields(self) -> List[Field]:
        return [f for f in self.fields if f.mutable]

    @property
    def reset_field(self) -> Field | None:
        for f in self.fields:
            if f.kind is FieldKind.RESET:
                return f
        return None

    @property
    def control_fields(self) -> List[Field]:
        return [f for f in self.fields if f.kind is FieldKind.CONTROL]

    @property
    def data_fields(self) -> List[Field]:
        return [f for f in self.fields if f.kind is FieldKind.DATA]

    def get(self, name: str) -> Field:
        return self._by_name[name]

    # helpers

    def idle_values(self) -> Dict[str, int]:
        """A do-nothing transaction: every field at its low value."""
        return {f.name: f.low for f in self.fields}

    def apply_reset_convention(self, txn: Dict[str, int], cycle: int) -> Dict[str, int]:
        """Force the reset field on at cycle 0."""
        rf = self.reset_field
        if rf is not None and cycle == 0:
            txn[rf.name] = self.reset_value_at_cycle0
        return txn


def _classify_port(name: str, width: int, reset_hint: bool) -> FieldKind:
    if reset_hint:
        return FieldKind.RESET
    return FieldKind.CONTROL if width == 1 else FieldKind.DATA


def schema_from_ports(input_ports: Dict[str, "object"]) -> TransactionSchema:
    """Build a schema from RTL input ports (rtl_parser.RTLPort objects). Caller should
    have already dropped the clock port."""
    fields: List[Field] = []
    for name in sorted(input_ports):
        port = input_ports[name]
        width = getattr(port, "bit_width", 1)
        is_reset = bool(getattr(port, "is_reset", False))
        high = (1 << width) - 1
        kind = _classify_port(name, width, is_reset)
        # Reset lines are driven by convention, not freely mutated.
        fields.append(Field(name=name, low=0, high=high, kind=kind, mutable=not is_reset))
    return TransactionSchema(fields)
