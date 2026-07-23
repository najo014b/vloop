"""
Generic, DUT-agnostic verification core.

The engine here knows nothing about any specific DUT. A DUT is supplied as a
*plugin package* (a directory) providing exactly four things:

    1. RTL            - rtl/ folder with .vhd/.v/.sv sources
    2. Golden model   - model.py defining GOLDEN (a GoldenModel)
    3. Coverage bins  - coverage.py defining BINS (+ optional POST_ASSERTIONS)
    4. Testbench/BFM  - testbench.py (a cocotb test) for DUT execution

Everything else - stimulus schema, LLM/GA stimulus generation, mutation,
crossover, corner injection, stagnation detection + escalation, scoreboarding,
coverage tracking - is provided generically by this package.

See verif/core/adapter.py for the precise contract and verif/duts/fifo for a
worked reference implementation.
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
