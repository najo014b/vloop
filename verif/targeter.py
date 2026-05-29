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

# Per-bin formal specs: id -> {description, pre_cond, operation, bug_class}
_BIN_SPECS: Dict[str, Dict[str, str]] = {
    b["id"]: {
        "description": b.get("description", ""),
        "pre_cond":    b.get("pre_cond", ""),
        "operation":   b.get("operation", ""),
        "bug_class":   b.get("bug_class", ""),
    }
    for b in _PLAN.get("bins", [])
}

# ─── Static system prompt (DUT interface + output format rules) ─────────────

_SYSTEM_PROMPT = f"""
You are a hardware verification engineer.  Your job is to generate FIFO stimulus
designed for aggressive DUT bug detection.

=== DUT INTERFACE ===
Entity : fifo   (synchronous — all inputs sampled on rising clock edge)

  Inputs:
    syn_reset  [1-bit]   Synchronous clear (active-high).  Resets FIFO to empty.
    write      [1-bit]   Write enable.  Stimulus field: wr_en
    read       [1-bit]   Read  enable.  Stimulus field: rd_en
    data_write [{_WIDTH}-bit] Write data.  Stimulus field: wr_data  (integer 0–{(1 << _WIDTH) - 1})

  Outputs monitored:
    data_read  [{_WIDTH}-bit]  Data output of most recent read
    empty      [1-bit]   1 when FIFO contains 0 entries
    full       [1-bit]   1 when FIFO contains {_DEPTH} entries

  Parameters: depth = {_DEPTH} words, data width = {_WIDTH} bits

=== REQUIRED OUTPUT FORMAT ===
Return ONLY this JSON object — no markdown fences, no commentary, nothing else:

{{
  "transactions": [
    {{"cycle": 0, "syn_reset": 1, "wr_en": 0, "rd_en": 0, "wr_data": 0}},
    {{"cycle": 1, "syn_reset": 0, "wr_en": 1, "rd_en": 0, "wr_data": 0}},
    {{"cycle": 2, "syn_reset": 0, "wr_en": 0, "rd_en": 1, "wr_data": 0}},
    ...
    {{"cycle": 49, "syn_reset": 0, "wr_en": 0, "rd_en": 0, "wr_data": 0}}
  ]
}}

Hard constraints (violation = rejected output):
  1. Exactly 50 transactions, cycles 0 through 49, no gaps, in ascending order.
  2. cycle 0 must have syn_reset=1, wr_en=0, rd_en=0.
  3. wr_data corner value   0  (=0x0000) must appear in at least one write cycle.
  4. wr_data corner value 255  (=0x00FF) must appear in at least one write cycle.
  5. All values are plain integers; wr_data range 0–{(1 << _WIDTH) - 1}.
""".strip()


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
        """
        Build the per-call user prompt.

        active_bins  — bins still below 60 % clean-hit rate (shown in prompt).
        focus_bins   — subset to mark [FOCUS] (selected by round-robin + override).
        """
        lines: List[str] = []

        lines.append("=== ACTIVE COVERAGE BINS FOR THIS STIMULUS ===")
        if not active_bins:
            lines.append(
                "All bins have reached the 60 % clean-hit threshold. "
                "Generate a broad stress stimulus covering all FIFO corner cases."
            )
        else:
            lines.append(
                f"({len(active_bins)} of {len(self.all_bins)} bins still below "
                "60 % clean-hit rate — excluded bins are already well-exercised.)"
            )
            lines.append("")
            lines.append(f"  {'ID':<5} {'Description':<55} {'Pre-condition':<20} {'Operation':<25} Notes")
            lines.append("  " + "-" * 125)
            for b in active_bins:
                spec = _BIN_SPECS.get(b, {})
                focus  = " [FOCUS]" if b in focus_bins else ""
                pre    = spec.get("pre_cond",  "—")
                op     = spec.get("operation", "—")
                desc   = spec.get("description", "")[:54]
                bug    = spec.get("bug_class", "")
                bug_s  = f"detects:{bug}" if bug else ""
                lines.append(f"  {b:<5}{focus:<9} {desc:<55} {pre:<20} {op:<25} {bug_s}")

        lines.append("")
        focused_active = focus_bins & set(active_bins)
        if focused_active:
            lines.append(
                "PRIORITY — design burst/boundary sequences specifically to trigger: "
                + ", ".join(sorted(focused_active))
            )
        lines.append(
            "Generate exactly 50 transactions as defined in the system prompt."
        )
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
