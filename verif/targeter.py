from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any, Dict, List, Set

from pydantic import BaseModel, Field
from models import FIFOStimulus, FIFOTransaction


SYSTEM_PROMPT = """
You generate structured FIFO verification stimulus.

Inputs:
- syn_reset : 1 bit
- wr_en     : 1 bit
- rd_en     : 1 bit
- wr_data   : 16 bits

Return exactly 50 transactions in the structured output schema.
Rules:
- cycle from 0 to 49
- syn_reset=1 at cycle 0
- include writes, reads, simultaneous read/write, and idle cycles
- include wr_data corner values 0x0000 and 0x00FF
- try to hit requested coverage bins
- do not invent fields outside the schema
""".strip()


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
                "pydantic-ai is required for stimulus generation. "
                "Install requirements and configure the provider API key."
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
                "Check that the matching provider package and API key are configured."
            ) from exc

    def _load_coverplan_json(self) -> Dict[str, Any]:
        if self.coverplan_json_path.exists():
            return json.loads(self.coverplan_json_path.read_text())
        return {
            "dut": "fifo",
            "bins": [{"id": f"B{i}", "description": f"Coverage bin {i}"} for i in range(1, 13)],
        }

    def llm_prompt(self, focus_bins: Set[str] | None = None) -> str:
        bins = self.coverplan_data.get("bins", [])
        lines = ["Generate FIFO stimulus for these target bins:"]
        for b in bins:
            bin_id = b.get("id")
            marker = " [FOCUS]" if focus_bins and bin_id in focus_bins else ""
            lines.append(f"- {bin_id}: {b.get('description', '')}{marker}")
        lines.append("")
        if focus_bins:
            lines.append(
                "Prioritize these uncovered or hard-to-hit bins: "
                + ", ".join(sorted(focus_bins))
                + "."
            )
        lines.append("Return exactly 50 transactions and no explanatory prose.")
        return "\n".join(lines)

    def _validate_llm_transactions(self, transactions: List[FIFOTransaction]) -> None:
        cycles = [txn.cycle for txn in transactions]
        if cycles != list(range(50)):
            raise ValueError(f"LLM generated invalid cycles: expected 0..49, got {cycles}")

        if transactions[0].syn_reset != 1:
            raise ValueError("LLM generated invalid stimulus: cycle 0 must assert syn_reset=1")

        wr_values = {txn.wr_data for txn in transactions if txn.wr_en == 1}
        missing_corners = {0x0000, 0x00FF} - wr_values
        if missing_corners:
            formatted = ", ".join(f"0x{value:04X}" for value in sorted(missing_corners))
            raise ValueError(f"LLM generated stimulus missing required write data corners: {formatted}")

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
