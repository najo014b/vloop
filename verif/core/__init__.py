"""
Verification core, not tied to any one DUT.

A DUT plugs in as a folder with 4 things:
    1. rtl/           - .vhd/.v/.sv sources
    2. model.py        - defines GOLDEN (a GoldenModel)
    3. coverage.py      - defines BINS (+ optional POST_ASSERTIONS)
    4. testbench.py     - cocotb test for driving the DUT

Everything else (stimulus schema, GA/LLM generation, mutation, crossover,
scoreboarding, coverage tracking) lives in this package.

See adapter.py for the contract and verif/duts/fifo for an example.
"""
from .schema import Field, FieldKind, TransactionSchema, schema_from_ports
from .adapter import DUTAdapter, GoldenModel, load_adapter

__all__ = [
    "Field",
    "FieldKind",
    "TransactionSchema",
    "schema_from_ports",  
    "DUTAdapter",
    "GoldenModel",
    "load_adapter",
]
