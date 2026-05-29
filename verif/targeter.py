from __future__ import annotations

import json
import os
import sys
from pathlib import Path
from typing import Any, Dict, List, Set

from pydantic import BaseModel, Field
from models import FIFOStimulus, FIFOTransaction

ROOT_DIR = Path(__file__).resolve().parents[1]
if str(ROOT_DIR / "rtl_dir") not in sys.path:
    sys.path.insert(0, str(ROOT_DIR / "rtl_dir"))

try:
    from coverplan import get_bin_descriptions, get_bin_bug_classes, DEPTH as _PLAN_DEPTH
    _BIN_DESCS: List[Dict[str, str]] = get_bin_descriptions()
    _BUG_CLASSES: Dict[str, str] = get_bin_bug_classes()
except Exception:
    _BIN_DESCS = []
    _BUG_CLASSES = {}
    _PLAN_DEPTH = 32


SYSTEM_PROMPT = f"""
You generate structured FIFO verification stimulus designed for AGGRESSIVE BUG DETECTION.

DUT interface (synchronous, all inputs registered on rising clock edge):
  syn_reset : 1 bit  — synchronous reset, clears FIFO to empty
  wr_en     : 1 bit  — write enable
  rd_en     : 1 bit  — read enable
  wr_data   : 16 bits — data to write
FIFO depth = {_PLAN_DEPTH}, width = 16 bits.

Return EXACTLY 50 transactions in the structured output schema.

Hard rules:
  - cycle runs 0 .. 49 with no gaps
  - cycle 0 must have syn_reset=1, wr_en=0, rd_en=0
  - wr_data corner values 0x0000 AND 0x00FF must appear in write transactions
  - do NOT invent fields outside the schema

Bug-detection strategy — your stimulus MUST include ALL of the following patterns:
  1. FILL sequence: consecutive wr_en=1 cycles from empty until full (depth={_PLAN_DEPTH})
  2. OVERFLOW probe: one extra wr_en=1 after FIFO is already full (count must stay at {_PLAN_DEPTH})
  3. DRAIN sequence: consecutive rd_en=1 cycles until FIFO is empty
  4. UNDERFLOW probe: one extra rd_en=1 after FIFO is already empty (count must stay at 0)
  5. SIMULTANEOUS read+write in the mid-fill zone (count stable)
  6. BOUNDARY transitions: write when count=={_PLAN_DEPTH - 1} (->full) and read when count==1 (->empty)
  7. RESET mid-burst: assert syn_reset in the middle of a write run, then verify reset took effect

Coverage bins to target:
""".strip()

for _b in _BIN_DESCS:
    SYSTEM_PROMPT += f"\n  {_b['id']}: {_b['description']}"
    _bc = _BUG_CLASSES.get(_b["id"], "")
    if _bc:
        SYSTEM_PROMPT += f"  [detects: {_bc}]"

SYSTEM_PROMPT += "\n\nReturn exactly 50 transactions and no explanatory prose."


class GeneratedFIFOStimulus(BaseModel):
    transactions: List[FIFOTransaction] = Field(min_length=50, max_length=50)


class PartialBinTargeter:
    def __init__(self, coverplan_json_path: str, model_name: str | None = None) -> None:
        self.coverplan_json_path = Path(coverplan_json_path)
        self.coverplan_data = self._load_coverplan_json()
        self.model_name = model_name or os.getenv("PYDANTIC_AI_MODEL", "openai:gpt-4.1")

        try:
            from pydantic_ai import Agent
        except ImportError as exc:
            raise RuntimeError(
                "pydantic-ai is required. Install requirements and configure provider API key."
            ) from exc

        try:
            self.agent = Agent(
                self.model_name,
                output_type=GeneratedFIFOStimulus,
                system_prompt=SYSTEM_PROMPT,
            )
        except Exception as exc:
            raise RuntimeError(
                f"Could not initialize pydantic_ai model {self.model_name!r}. "
                "Check provider package and API key."
            ) from exc

    def _load_coverplan_json(self) -> Dict[str, Any]:
        if self.coverplan_json_path.exists():
            return json.loads(self.coverplan_json_path.read_text(encoding="utf-8"))
        return {
            "dut": "fifo",
            "bins": [{"id": f"B{i}", "description": f"Coverage bin {i}"} for i in range(1, 13)],
        }

    def llm_prompt(self, focus_bins: Set[str] | None = None) -> str:
        bins = self.coverplan_data.get("bins", [])
        lines = ["Generate FIFO stimulus targeting these coverage bins:"]
        for b in bins:
            bin_id = b.get("id", "")
            marker = " [FOCUS — currently uncovered]" if focus_bins and bin_id in focus_bins else ""
            bug_class = _BUG_CLASSES.get(bin_id, "")
            bug_hint = f"  (detects: {bug_class})" if bug_class else ""
            lines.append(f"  {bin_id}: {b.get('description', '')}{marker}{bug_hint}")
        lines.append("")
        if focus_bins:
            lines.append(
                "PRIORITY — these bins are still uncovered, design your stimulus specifically to hit them: "
                + ", ".join(sorted(focus_bins))
            )
        lines.append("Return exactly 50 transactions and no explanatory prose.")
        return "\n".join(lines)

    def _validate_llm_transactions(self, transactions: List[FIFOTransaction]) -> None:
        cycles = [txn.cycle for txn in transactions]
        if cycles != list(range(50)):
            raise ValueError(f"Invalid cycles from LLM: expected 0..49, got {cycles}")

        if transactions[0].syn_reset != 1:
            raise ValueError("LLM stimulus: cycle 0 must assert syn_reset=1")

        wr_values = {txn.wr_data for txn in transactions if txn.wr_en == 1}
        missing = {0x0000, 0x00FF} - wr_values
        if missing:
            formatted = ", ".join(f"0x{v:04X}" for v in sorted(missing))
            raise ValueError(f"LLM stimulus missing required wr_data corners: {formatted}")

    def generate_targeted_stimulus(
        self,
        stimulus_id: str,
        focus_bins: Set[str] | None = None,
    ) -> FIFOStimulus:
        target_bins: Set[str] = {b["id"] for b in self.coverplan_data.get("bins", [])}

        result = self.agent.run_sync(self.llm_prompt(focus_bins=focus_bins))
        generated = result.output
        self._validate_llm_transactions(generated.transactions)

        return FIFOStimulus(
            stimulus_id=stimulus_id,
            target_bins=target_bins,
            transactions=generated.transactions,
        )
