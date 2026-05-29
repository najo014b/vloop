import os

from .stimulus_schema import FIFOStimulus


SYSTEM_PROMPT = """
You generate structured FIFO verification stimulus for a DUT.

The DUT has these meaningful non-clock inputs:
- syn_reset : 1 bit
- wr_en     : 1 bit
- rd_en     : 1 bit
- wr_data   : 16 bits

Generate exactly 50 transactions.

Rules:
1. cycle must go from 0 to 49.
2. Use syn_reset=1 at least in cycle 0.
3. Include a mix of:
   - write-only cycles
   - read-only cycles
   - simultaneous read/write cycles
   - idle cycles
4. Include wr_data corner values 0x00 and 0xFF.
5. Try to help hit FIFO situations such as:
   - empty reads
   - full writes
   - near-full states
   - single-entry state
   - full state
6. Return only structured output matching the schema.
""".strip()


class PydanticAIStimulusGenerator:
    def __init__(self, model_name: str | None = None) -> None:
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
                output_type=FIFOStimulus,
                system_prompt=SYSTEM_PROMPT,
            )
        except Exception as exc:
            raise RuntimeError(
                f"Could not initialize pydantic_ai model {self.model_name!r}. "
                "Check that the matching provider package and API key are configured."
            ) from exc

    def _validate_llm_stimulus(self, stimulus: FIFOStimulus) -> None:
        cycles = [txn.cycle for txn in stimulus.transactions]
        if cycles != list(range(50)):
            raise ValueError(f"LLM generated invalid cycles: expected 0..49, got {cycles}")

        if stimulus.transactions[0].syn_reset != 1:
            raise ValueError("LLM generated invalid stimulus: cycle 0 must assert syn_reset=1")

        wr_values = {txn.wr_data for txn in stimulus.transactions if txn.wr_en == 1}
        missing_corners = {0x0000, 0x00FF} - wr_values
        if missing_corners:
            formatted = ", ".join(f"0x{value:04X}" for value in sorted(missing_corners))
            raise ValueError(f"LLM generated stimulus missing required write data corners: {formatted}")

    def generate_50_stimuli(self) -> FIFOStimulus:
        prompt = "Generate exactly 50 FIFO transactions for coverage-oriented verification."
        result = self.agent.run_sync(prompt)
        stimulus = result.output
        self._validate_llm_stimulus(stimulus)
        return stimulus
