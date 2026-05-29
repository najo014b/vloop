from __future__ import annotations

import json
import os
import sys
from pathlib import Path
from typing import Any, Dict, List, Set

from pydantic import BaseModel, Field
from models import FIFOStimulus, FIFOTransaction

ROOT_DIR = Path(__file__).resolve().parents[1]
for _p in (ROOT_DIR / "rtl_dir", ROOT_DIR / "verif"):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

_PLAN_FILE = ROOT_DIR / "output" / "fifo_coverplan.json"


def _load_plan() -> Dict[str, Any]:
    if _PLAN_FILE.exists():
        return json.loads(_PLAN_FILE.read_text(encoding="utf-8"))
    return {"dut": "fifo", "depth": 32, "width": 16, "bins": []}


_PLAN = _load_plan()
_DEPTH: int = _PLAN.get("depth", 32)
_WIDTH: int = _PLAN.get("width", 16)


def _build_system_prompt() -> str:
    depth = _DEPTH
    width = _WIDTH
    # Build one compact "B1: operation" line per bin
    bin_lines: List[str] = []
    for b in _PLAN.get("bins", []):
        bid = b["id"]
        pre = b.get("pre_cond", "").replace("DEPTH-1", str(depth - 1)).replace("DEPTH", str(depth))
        op  = b.get("operation", "")
        if pre and op:
            entry = f"{op} when {pre}"
        elif op:
            entry = op
        elif pre:
            entry = f"state {pre}"
        else:
            entry = b.get("description", "")
        bin_lines.append(f"  {bid}: {entry}")

    return "\n".join([
        f"DUT Entity: fifo  (depth={depth}, width={width})",
        "",
        "Coverage Bins:",
        *bin_lines,
        "",
        "Inputs:",
        "- syn_reset : 1 bit",
        "- wr_en     : 1 bit",
        "- rd_en     : 1 bit",
        f"- wr_data   : {width} bits",
        "",
        "Return exactly 50 transactions in the structured output schema.",
        "",
        "Rules:",
        "- cycle from 0 to 49",
        "- syn_reset=1 at cycle 0",
        "- include writes, reads, simultaneous read/write, and idle cycles",
        "- include wr_data corner values 0x0000 and 0x00FF",
        "- try to hit requested coverage bins",
        "- do not invent fields outside the schema",
    ])


_SYSTEM_PROMPT = _build_system_prompt()


class GeneratedFIFOStimulus(BaseModel):
    transactions: List[FIFOTransaction] = Field(min_length=50, max_length=50)


class PartialBinTargeter:
    """
    LLM-driven stimulus generator.

    Internally owns a BinSuccessTracker (persisted to disk) and a BinSelector
    (round-robin, in-memory per run).  Each call to generate_targeted_stimulus()
    computes which bins are still below the 60 % clean-hit threshold (active bins),
    selects a focused batch via round-robin, and builds a tight structured prompt
    containing only the DUT interface, the active bins with their formal pre/op
    specs, and the exact JSON format.
    """

    def __init__(
        self,
        coverplan_json_path: str,
        model_name: str | None = None,
        tracker_path: Path | None = None,
        selector_batch_size: int = 4,
    ) -> None:
        from bin_tracker import BinSuccessTracker, BinSelector

        self.coverplan_json_path = Path(coverplan_json_path)
        self.coverplan_data = self._load_coverplan_json()
        self.model_name = model_name or os.getenv("PYDANTIC_AI_MODEL", "openai:gpt-4.1")
        self.all_bins: List[str] = [b["id"] for b in self.coverplan_data.get("bins", [])]

        _tracker_file = tracker_path or (ROOT_DIR / "output" / "bin_success_rates.json")
        self.tracker = BinSuccessTracker(_tracker_file)
        self.selector = BinSelector(self.all_bins, batch_size=selector_batch_size)

        try:
            from pydantic_ai import Agent
        except ImportError as exc:
            raise RuntimeError("pydantic-ai is required.") from exc

        try:
            self.agent = Agent(
                self.model_name,
                output_type=GeneratedFIFOStimulus,
                system_prompt=_SYSTEM_PROMPT,
            )
        except Exception as exc:
            raise RuntimeError(
                f"Could not initialise pydantic_ai model {self.model_name!r}: {exc}"
            ) from exc

    # ── data loading ──────────────────────────────────────────────────────────

    def _load_coverplan_json(self) -> Dict[str, Any]:
        if self.coverplan_json_path.exists():
            return json.loads(self.coverplan_json_path.read_text(encoding="utf-8"))
        return {
            "dut": "fifo",
            "bins": [{"id": f"B{i}", "description": f"Coverage bin {i}"} for i in range(1, 13)],
        }

    # ── prompt builder ────────────────────────────────────────────────────────

    def llm_prompt(
        self,
        active_bins: List[str],
        focus_bins: Set[str],
    ) -> str:
        if not active_bins:
            return "Generate a broad stress stimulus covering all coverage bins."

        lines = [
            f"Target bins ({len(active_bins)} of {len(self.all_bins)} still below 60% hit rate):"
        ]
        for b in active_bins:
            marker = " [FOCUS]" if b in focus_bins else ""
            lines.append(f"  {b}{marker}")

        focused_active = focus_bins & set(active_bins)
        if focused_active:
            lines.append(f"\nPriority: {', '.join(sorted(focused_active))}")

        return "\n".join(lines)

    # ── tracker interface ─────────────────────────────────────────────────────

    def record_evaluation(
        self,
        hits: Dict[str, bool],
        mismatches: List[Any],
    ) -> None:
        """Call once per evaluated stimulus to update success-rate statistics."""
        self.tracker.record_evaluation(hits, mismatches)

    def save_tracker(self) -> None:
        """Persist success-rate statistics to disk."""
        self.tracker.save()

    # ── validation ────────────────────────────────────────────────────────────

    def _validate_llm_transactions(self, transactions: List[FIFOTransaction]) -> None:
        cycles = [txn.cycle for txn in transactions]
        if cycles != list(range(50)):
            raise ValueError(f"Invalid cycle sequence: expected 0..49, got {cycles}")
        if transactions[0].syn_reset != 1:
            raise ValueError("cycle 0 must assert syn_reset=1")
        wr_vals = {txn.wr_data for txn in transactions if txn.wr_en == 1}
        missing = {0x0000, 0x00FF} - wr_vals
        if missing:
            raise ValueError(
                "Missing required wr_data corners: "
                + ", ".join(f"0x{v:04X}" for v in sorted(missing))
            )

    # ── generation ────────────────────────────────────────────────────────────

    def generate_targeted_stimulus(
        self,
        stimulus_id: str,
        focus_bins: Set[str] | None = None,
    ) -> FIFOStimulus:
        """
        Generate one stimulus.

        active_bins  = all bins below 60 % success rate (from tracker)
        focused_bins = round-robin batch, with caller focus_bins always pinned first
        """
        active = self.tracker.active_bins(self.all_bins, threshold=0.6)

        # Caller-forced bins always shown, even if they somehow hit the threshold
        if focus_bins:
            forced_extra = [b for b in focus_bins if b not in set(active)]
            active = forced_extra + active

        focused = set(self.selector.select(active, focus_override=focus_bins or set()))

        prompt = self.llm_prompt(active_bins=active, focus_bins=focused)
        result = self.agent.run_sync(prompt)
        generated = result.output
        self._validate_llm_transactions(generated.transactions)

        return FIFOStimulus(
            stimulus_id=stimulus_id,
            target_bins={b["id"] for b in self.coverplan_data.get("bins", [])},
            transactions=generated.transactions,
        )
