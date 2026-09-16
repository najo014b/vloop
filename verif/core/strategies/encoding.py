"""
Flat vector encoding of a Stimulus, shared by PSO and the tests.

STIMULUS SCHEMA (fifo, as declared in verif/duts/fifo/model.py)
--------------------------------------------------------------
A stimulus is ``num_transactions`` transactions; each transaction has
four fields:

    field        kind     range        mutable  notes
    syn_reset    reset    0..1         False    forced to 1 at cycle 0
    write        control  0..1         True     binary flag
    read         control  0..1         True     binary flag
    data_write   data     0..65535     True     corners 0x0000 0x00FF
                                                0xFF00 0xFFFF 0x5555 0xAAAA

With num_transactions = 80 the full genome is 80 x 4 = 320 values.

ENCODING DECISIONS
------------------
* Every 0..1 field forms the BINARY block -> pyswarms BinaryPSO.
  For the fifo that is syn_reset, write and read: 80 x 3 = 240 dimensions.
* Wide integer fields (``data_write``) form the CONTINUOUS block ->
  pyswarms GlobalBestPSO, then round + clip back into range.
  80 x 1 = 80 dimensions.

``syn_reset`` IS encoded, despite being declared ``mutable=False``. That
flag only stops the GA's mutation operators from touching it; the field
still varies across cycles in real stimuli - ``ga.random_stimulus``
emits mid-stream resets, and reset-mid-transaction is itself one of the
corner-case behaviours under test. Reconstructing it from the schema
instead of encoding it loses that information and breaks the
``decode(encode(s)) == s`` round trip.

What the schema *does* own is the cycle-0 reset value, which ``decode``
re-pins after the fact so a search can never emit a stimulus the
validator would reject.

The binary/continuous split is computed from the schema at runtime, not
hardcoded, so this works for any DUT package.
"""

from __future__ import annotations

from typing import Any, Dict, List, Sequence, Tuple

from ..ga import Stimulus

#: A field is treated as a binary flag when its whole range is {0, 1}.
def is_binary(field: Any) -> bool:
    """True when the field is a 0..1 flag (BinaryPSO block)."""
    return field.low == 0 and field.high == 1

def optimisable_fields(schema: Any) -> Tuple[List[Any], List[Any]]:
    """Split the schema into (binary, continuous) blocks.

    Every field is encoded, including ones marked ``mutable=False``: that
    flag governs the GA's mutation operators, not whether the value
    carries information. See the module docstring.
    """

    binary = [f for f in schema.fields if is_binary(f)]
    continuous = [f for f in schema.fields if not is_binary(f)]

    return binary, continuous

def encode(schema: Any, stim: Stimulus) -> Tuple[List[int], List[int]]:
    """Stimulus -> (binary vector, continuous vector).

    Both vectors are laid out transaction-major: for transaction t the
    binary slice is ``[t * n_binary : (t + 1) * n_binary]``.
    """

    binary_fields, continuous_fields = optimisable_fields(schema)

    bits: List[int] = []
    values: List[int] = []

    for txn in stim.transactions:
        for f in binary_fields:
            bits.append(int(txn.get(f.name, 0)))
        for f in continuous_fields:
            values.append(int(txn.get(f.name, 0)))

    return bits, values

def decode(
    schema: Any,
    bits: Sequence[float],
    values: Sequence[float],
    n_transactions: int,
    sid: str,
) -> Stimulus:
    """(binary vector, continuous vector) -> Stimulus.

    Continuous values are rounded and clipped into each field's declared
    range; binary values are thresholded at 0.5. The reset field is then
    re-pinned at cycle 0 to the schema's declared value, so a search that
    flips that bit cannot produce a stimulus the validator rejects - the
    one place decode overrides what it was handed.
    """

    binary_fields, continuous_fields = optimisable_fields(schema)
    reset_field = getattr(schema, "reset_field", None)

    n_bin = len(binary_fields)
    n_con = len(continuous_fields)

    transactions: List[Dict[str, int]] = []

    for t in range(n_transactions):
        txn: Dict[str, int] = {"cycle": t}

        for i, f in enumerate(binary_fields):
            raw = bits[t * n_bin + i] if n_bin else 0
            txn[f.name] = 1 if float(raw) >= 0.5 else 0

        for i, f in enumerate(continuous_fields):
            raw = values[t * n_con + i] if n_con else 0
            txn[f.name] = int(
                min(f.high, max(f.low, round(float(raw))))
            )

        if t == 0 and reset_field is not None:
            txn[reset_field.name] = schema.reset_value_at_cycle0

        transactions.append(txn)

    return Stimulus(sid, transactions)

def dimensions(schema: Any, n_transactions: int) -> Tuple[int, int]:
    """(binary dims, continuous dims) for a whole stimulus."""

    binary_fields, continuous_fields = optimisable_fields(schema)

    return (
        n_transactions * len(binary_fields),
        n_transactions * len(continuous_fields),
    )

def bounds(schema: Any, n_transactions: int):
    """Per-dimension (low, high) arrays for the continuous block."""

    _, continuous_fields = optimisable_fields(schema)

    lows = [f.low for f in continuous_fields] * n_transactions
    highs = [f.high for f in continuous_fields] * n_transactions

    return lows, highs
