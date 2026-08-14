"""
A golden model backed by a second RTL design instead of Python/C/C++/SystemC -
e.g. a VHDL reference implementation, checked against the DUT under test via
the same cocotb/GHDL path used to drive the DUT itself.

Assumes the reference RTL exposes the same field names as the DUT's schema
for inputs, and the same output field names as the declared golden output
fields - i.e. it's a second implementation of the same interface, not a
different protocol.
"""
from __future__ import annotations

from pathlib import Path
from typing import Any, Dict, List, Optional

from .rtl_runner import run_rtl_stimulus


class RTLGoldenModel:
    """GoldenModel backed by RTL (VHDL/Verilog/SystemVerilog), simulated via cocotb."""

    def __init__(
        self,
        root_dir: Path,
        rtl_sources: List[str],
        toplevel: str,
        clock_signal: str,
        input_signal_map: Dict[str, str],
        output_signal_map: Dict[str, str],
        output_fields: List[str],
        simulator: str = "ghdl",
        cocotb_module: str = "generic_cocotb",
        build_dir: Optional[str] = None,
        work_dir: Optional[Path] = None,
        initial_response: Optional[Dict[str, int]] = None,
    ) -> None:
        self.root_dir = Path(root_dir)
        self.rtl_sources = rtl_sources
        self.toplevel = toplevel
        self.clock_signal = clock_signal
        self.input_signal_map = input_signal_map
        self.output_signal_map = output_signal_map
        self.output_fields = list(output_fields)
        self.simulator = simulator
        self.cocotb_module = cocotb_module
        self.build_dir = build_dir
        self.work_dir = Path(work_dir) if work_dir else self.root_dir / "output" / "golden_rtl"
        self._initial = initial_response
        self._run_count = 0

    def reset(self) -> None:
        pass  # each run() spawns a fresh simulator process, so there's no state to clear

    def initial_response(self) -> Dict[str, int]:
        if self._initial is not None:
            return dict(self._initial)
        return {f: 0 for f in self.output_fields}

    def run(self, transactions: List[Dict[str, int]]) -> List[Dict[str, int]]:
        self._run_count += 1
        out_dir = self.work_dir / f"run{self._run_count:04d}"
        stimulus: Dict[str, Any] = {"stimulus_id": f"golden_{self._run_count:04d}",
                                    "transactions": transactions}
        responses = run_rtl_stimulus(
            root_dir=self.root_dir,
            stimulus=stimulus,
            output_dir=str(out_dir),
            clock_signal=self.clock_signal,
            input_signal_map=self.input_signal_map,
            output_signal_map=self.output_signal_map,
            rtl_sources=self.rtl_sources,
            toplevel=self.toplevel,
            cocotb_module=self.cocotb_module,
            simulator=self.simulator,
            build_dir=self.build_dir,
        )
        for r in responses:
            r.setdefault("source", "golden_rtl")
        return responses
