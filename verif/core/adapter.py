"""
The 4-input plugin contract.

A DUT is a directory (the "DUT package") discovered by convention:

    <dut_dir>/
        rtl/                 # (1) RTL sources  (.vhd/.vhdl/.v/.sv)
        model.py             # (2) defines GOLDEN: GoldenModel   (or build_golden())
        coverage.py          # (3) defines BINS: dict[str, predicate]
                             #     optional POST_ASSERTIONS: dict[str, assertion]
        testbench.py         # (4) cocotb test module (DUT execution / BFM)
        dut.toml | dut.json  # optional manifest: overrides + signal map

Anything the manifest omits is auto-derived:
    - transaction schema      -> from RTL input ports
    - toplevel / dut name     -> from the RTL entity/module
    - clock / reset ports     -> from name heuristics in rtl_parser
    - signal map (field->pin) -> identity (field name == RTL port name)

The engine then does the rest: stimulus generation (LLM/GA), mutation, corner
injection, stagnation/escalation, DUT execution, scoreboarding, coverage.
"""
from __future__ import annotations

import importlib.util
import json
import sys
import types
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Protocol, runtime_checkable

from .schema import TransactionSchema, schema_from_ports

# Predicate over (transaction_dict, previous_response_dict) -> bool
BinPredicate = Callable[[Dict[str, int], Dict[str, int]], bool]
# Assertion over (transaction_dict, pre_response, post_response) -> violation dict | None
PostAssertion = Callable[[Dict[str, int], Dict[str, int], Dict[str, int]], Optional[Dict[str, Any]]]


@runtime_checkable
class GoldenModel(Protocol):
    """
    Reference behavioural model (input #2). The oracle for correctness.

    A model implements EITHER ``step`` (per-transaction, easiest in Python) OR
    ``run`` (whole-stimulus batch, used by non-Python backends like
    SubprocessGoldenModel for C/C++/SystemC executables). ``run`` takes priority.

      - output_fields: the response keys this model emits (must match the DUT's
        sampled output port names so the generic scoreboard can compare them).
      - reset(): clear internal state.
      - step(txn): consume one transaction dict, return {output_field: value}.
      - run(transactions): consume the whole stimulus, return one response dict
        per transaction. The engine fills in any missing "cycle"/"source".
    """

    output_fields: List[str]

    def reset(self) -> None: ...

    def step(self, txn: Dict[str, int]) -> Dict[str, int]: ...


def golden_run(model: GoldenModel, transactions: List[Dict[str, int]]) -> List[Dict[str, int]]:
    """Run a GoldenModel over a transaction list -> list of response dicts (with cycle)."""
    batch = getattr(model, "run", None)
    if callable(batch):
        responses = []
        for i, out in enumerate(batch(transactions)):
            out = dict(out)
            out.setdefault("cycle", transactions[i].get("cycle", i) if i < len(transactions) else i)
            out.setdefault("source", "model")
            responses.append(out)
        return responses

    model.reset()
    responses = []
    for txn in transactions:
        out = dict(model.step(txn))
        out.setdefault("cycle", txn.get("cycle", len(responses)))
        out.setdefault("source", "model")
        responses.append(out)
    return responses


@dataclass
class DUTAdapter:
    """Everything the generic engine needs to verify one DUT."""

    name: str
    rtl_dir: Path
    schema: TransactionSchema
    golden: Optional[GoldenModel]   # None -> golden-free "assertion mode"
    bins: Dict[str, BinPredicate]
    post_assertions: Dict[str, PostAssertion] = field(default_factory=dict)
    # Trace-wide invariants, checked on EVERY cycle (the golden-free oracle).
    assertions: Dict[str, PostAssertion] = field(default_factory=dict)
    num_transactions: int = 50
    # Optional metadata used by the LLM generator / validator.
    bin_descriptions: Dict[str, str] = field(default_factory=dict)
    mandatory_values: Dict[str, List[int]] = field(default_factory=dict)
    # Output field names to use when there is no golden (derived from the RTL
    # output ports / output_signal_map). Ignored when a golden is present.
    declared_output_fields: List[str] = field(default_factory=list)

    # cocotb / DUT-execution configuration
    toplevel: str = ""
    rtl_sources: List[str] = field(default_factory=list)
    cocotb_module: str = ""
    simulator: str = "ghdl"
    # field name -> DUT input signal, output field -> DUT output signal
    input_signal_map: Dict[str, str] = field(default_factory=dict)
    output_signal_map: Dict[str, str] = field(default_factory=dict)
    clock_signal: str = ""

    @property
    def all_bins(self) -> List[str]:
        return list(self.bins.keys())

    @property
    def output_fields(self) -> List[str]:
        if self.golden is not None:
            return list(self.golden.output_fields)
        return list(self.declared_output_fields)

    @property
    def assertion_mode(self) -> bool:
        """True when there is no golden model; the DUT trace is the observed
        behaviour and coverage bins + POST_ASSERTIONS are the only oracle."""
        return self.golden is None


# --------------------------------------------------------------------------- #
# Loading a DUT package from disk
# --------------------------------------------------------------------------- #

def _make_loader(dut_dir: Path):
    """
    Load a DUT package's modules under a synthetic parent package so that
    intra-package relative imports (e.g. ``from .model import DEPTH``) work even
    when the package lives outside sys.path.
    """
    pkg_name = f"_dutpkg_{dut_dir.name}"
    if pkg_name not in sys.modules:
        pkg = types.ModuleType(pkg_name)
        pkg.__path__ = [str(dut_dir)]  # mark as a package
        sys.modules[pkg_name] = pkg

    def load(sub: str):
        full = f"{pkg_name}.{sub}"
        py_file = dut_dir / f"{sub}.py"
        spec = importlib.util.spec_from_file_location(full, py_file)
        if spec is None or spec.loader is None:
            raise ImportError(f"cannot import {py_file}")
        module = importlib.util.module_from_spec(spec)
        module.__package__ = pkg_name
        sys.modules[full] = module
        spec.loader.exec_module(module)
        return module

    return load


def _read_manifest(dut_dir: Path) -> Dict[str, Any]:
    for fname in ("dut.json",):
        p = dut_dir / fname
        if p.exists():
            return json.loads(p.read_text(encoding="utf-8"))
    toml_path = dut_dir / "dut.toml"
    if toml_path.exists():
        try:
            import tomllib  # py3.11+
            return tomllib.loads(toml_path.read_text(encoding="utf-8"))
        except Exception:
            pass
    return {}


def load_adapter(dut_dir: Path) -> DUTAdapter:
    """
    Build a DUTAdapter from a DUT package directory by convention.

    The package may also expose a build_adapter(rtl_dir, manifest) function in
    model.py for full control; otherwise the four files are wired automatically.
    """
    from rtl_parser import extract_dut_ports, parse_rtl_dir  # local import: path set by caller

    dut_dir = Path(dut_dir).resolve()
    if not dut_dir.is_dir():
        raise NotADirectoryError(f"DUT package not found: {dut_dir}")

    manifest = _read_manifest(dut_dir)
    rtl_dir = (dut_dir / manifest.get("rtl_dir", "rtl")).resolve()
    if not rtl_dir.is_dir():
        # fall back to the package dir itself holding RTL
        rtl_dir = dut_dir

    load = _make_loader(dut_dir)
    model_mod = load("model")

    # Escape hatch: a package can fully construct its own adapter.
    if hasattr(model_mod, "build_adapter"):
        return model_mod.build_adapter(rtl_dir=rtl_dir, manifest=manifest)

    cov_mod = load("coverage")

    # (2) golden model - OPTIONAL. A package may omit it entirely (no GOLDEN /
    # build_golden) to run golden-free "assertion mode": the DUT trace is the
    # observed behaviour and coverage bins + POST_ASSERTIONS are the oracle.
    if hasattr(model_mod, "GOLDEN"):
        golden = model_mod.GOLDEN
    elif hasattr(model_mod, "build_golden"):
        golden = model_mod.build_golden()
    else:
        golden = None

    # (3) coverage bins
    bins = getattr(cov_mod, "BINS", {})
    if not bins:
        raise AttributeError(f"{dut_dir/'coverage.py'} must define a non-empty BINS dict")
    post_assertions = getattr(cov_mod, "POST_ASSERTIONS", {})
    assertions = getattr(cov_mod, "ASSERTIONS", {})

    # schema: adapter-declared or auto from RTL ports
    if hasattr(model_mod, "SCHEMA"):
        schema: TransactionSchema = model_mod.SCHEMA
        input_ports = {}
    else:
        input_ports = extract_dut_ports(rtl_dir)
        schema = schema_from_ports(input_ports)

    dut_name, all_ports = parse_rtl_dir(rtl_dir)
    output_ports = {n: p for n, p in all_ports.items() if getattr(p, "direction", "") == "out"}
    clock = next((n for n, p in all_ports.items() if getattr(p, "is_clock", False)), "")

    rtl_sources = manifest.get(
        "rtl_sources",
        [str(p) for ext in ("*.vhd", "*.vhdl", "*.v", "*.sv") for p in sorted(rtl_dir.glob(ext))],
    )

    output_signal_map = manifest.get("output_signal_map", {n: n for n in output_ports})

    # Output field names when there is no golden: an explicit model OUTPUT_FIELDS,
    # else the sampled DUT output ports (the keys of the output signal map).
    declared_output_fields = getattr(model_mod, "OUTPUT_FIELDS", list(output_signal_map))

    return DUTAdapter(
        name=manifest.get("name", dut_name),
        rtl_dir=rtl_dir,
        schema=schema,
        golden=golden,
        bins=bins,
        post_assertions=post_assertions,
        assertions=assertions,
        num_transactions=manifest.get("num_transactions", 50),
        bin_descriptions=getattr(cov_mod, "BIN_DESCRIPTIONS", {}),
        mandatory_values=getattr(model_mod, "MANDATORY_VALUES",
                                 getattr(cov_mod, "MANDATORY_VALUES", {})),
        declared_output_fields=list(declared_output_fields),
        toplevel=manifest.get("toplevel", dut_name),
        rtl_sources=rtl_sources,
        cocotb_module=manifest.get("cocotb_module", "testbench"),
        simulator=manifest.get("simulator", "ghdl"),
        input_signal_map=manifest.get("input_signal_map", {n: n for n in schema.names}),
        output_signal_map=output_signal_map,
        clock_signal=manifest.get("clock_signal", clock),
    )
