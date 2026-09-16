"""
Tests for the LLM stimulus prompt in ``verif.core.generator``.

The prompt is derived from the DUT plugin rather than written out, so what
is asserted here is the derivation:

  1. Only the bins a request is aimed at are listed, and each arrives with
     its description - the model is never handed the full bin menu and a
     separate list of ids to filter it by.
  2. A targeted bin that sits at a counter threshold produces burst
     guidance in the DUT's own field names ("32 write cycles", not "some
     counter"), including when the bin is worded through the at-threshold
     flag ("read while full") and names no design parameter itself.
  3. A targeted bin that reads the same counter but names no threshold
     ("count == 1") produces no burst guidance - being handed DEPTH would
     bury the single write it needs under 32 of them.
  4. "Include active and idle behavior" is dropped exactly when burst
     guidance is present, since the two contradict.
  5. The batch-variety line appears only for multi-stimulus requests.
"""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]

# generator.py resolves its siblings as top-level modules (``from
# bin_tracker import ...``), the way run_generic.py sets things up.
sys.path.insert(0, str(ROOT / "verif"))

from core.adapter import load_adapter  # noqa: E402
from core.generator import (  # noqa: E402
    LLMStimulusGenerator,
    PromptContext,
)

FIFO_DIR = ROOT / "verif" / "duts" / "fifo"

BURST = "require driving"
VARIETY = "Vary the stimuli"
IDLE = "Include active and idle behavior"


@pytest.fixture(scope="module")
def generator() -> LLMStimulusGenerator:
    """A FIFO generator. No request is ever sent, so the key is a stub."""

    import os

    os.environ.setdefault("OPENAI_API_KEY", "test-key-unused")

    return LLMStimulusGenerator(load_adapter(FIFO_DIR))


def test_fifo_declares_its_counter(generator: LLMStimulusGenerator) -> None:
    """The burst guidance is only derivable from COUNTERS + DUT_CONSTANTS."""

    assert generator.adapter.counters["count"]["increment"] == "write"
    assert generator.adapter.counters["count"]["decrement"] == "read"
    assert generator.adapter.constants["DEPTH"] == 32


def test_lists_only_targeted_bins_with_descriptions(
    generator: LLMStimulusGenerator,
) -> None:
    prompt = generator._system_prompt(["B3", "B8"], 1)

    assert "B3: write when count == DEPTH-1" in prompt
    assert "B8: FIFO at full occupancy" in prompt

    # Bins this request is not aimed at are absent entirely.
    for untargeted in ("B1", "B5", "B11"):
        assert f"- {untargeted}:" not in prompt


def test_counter_bins_get_burst_guidance_in_field_names(
    generator: LLMStimulusGenerator,
) -> None:
    prompt = generator._system_prompt(["B3", "B8", "B9"], 5)

    assert "internal count up to DEPTH = 32" in prompt
    assert "contiguous run of at least 32 write cycles" in prompt
    assert "rather than alternating writes and reads" in prompt

    # The contradicting advice is gone.
    assert IDLE not in prompt


def test_flag_worded_bins_also_get_burst_guidance(
    generator: LLMStimulusGenerator,
) -> None:
    """B2/B6 read `full`, not `count`, and name no design parameter."""

    prompt = generator._system_prompt(["B2", "B6"], 5)

    assert "internal count up to DEPTH = 32" in prompt


def test_low_threshold_counter_bin_gets_no_burst_guidance(
    generator: LLMStimulusGenerator,
) -> None:
    """B10 is "count == 1": it reads the counter but needs no burst."""

    prompt = generator._system_prompt(["B10"], 5)

    assert BURST not in prompt
    assert VARIETY not in prompt
    assert IDLE in prompt


def test_non_counter_bins_keep_balanced_traffic_advice(
    generator: LLMStimulusGenerator,
) -> None:
    prompt = generator._system_prompt(["B5", "B11", "B12"], 5)

    assert BURST not in prompt
    assert IDLE in prompt


@pytest.mark.parametrize("length", [10, 20, 32])
def test_short_stimuli_are_told_the_bins_are_out_of_reach(
    length: int,
) -> None:
    """
    Below DEPTH+1 transactions the burst is impossible, not merely hard.

    Demanding it anyway ships a contradiction ("return exactly 10
    transactions" + "spend at least 32 write cycles"), and what comes back
    measures the contradiction rather than the stimulus length.
    """

    import os

    os.environ.setdefault("OPENAI_API_KEY", "test-key-unused")

    adapter = load_adapter(FIFO_DIR)
    adapter.num_transactions = length

    prompt = LLMStimulusGenerator(adapter)._system_prompt(
        ["B3", "B8", "B9"], 5,
    )

    assert "cannot be hit at this length" in prompt
    assert "at least 33 transactions" in prompt
    assert f"this stimulus has {length}" in prompt

    # The impossible instruction, and the variety line that presumes it,
    # are both gone.
    assert "contiguous run" not in prompt
    assert VARIETY not in prompt


def test_burst_guidance_returns_at_the_boundary() -> None:
    """DEPTH+1 = 33 transactions is exactly enough room for the burst."""

    import os

    os.environ.setdefault("OPENAI_API_KEY", "test-key-unused")

    adapter = load_adapter(FIFO_DIR)
    adapter.num_transactions = 33

    prompt = LLMStimulusGenerator(adapter)._system_prompt(
        ["B3", "B8", "B9"], 5,
    )

    assert "contiguous run of at least 32 write cycles" in prompt
    assert "cannot be hit" not in prompt


def test_variety_line_is_batch_only(
    generator: LLMStimulusGenerator,
) -> None:
    single = generator._system_prompt(["B3", "B8", "B9"], 1)
    batch = generator._system_prompt(["B3", "B8", "B9"], 5)

    assert VARIETY not in single
    assert "Vary the stimuli in their data_write values" in batch


def test_static_constraints_survive(
    generator: LLMStimulusGenerator,
) -> None:
    """The parts that never depended on the target set are unchanged."""

    prompt = generator._system_prompt(["B3"], 1)

    assert "DUT: fifo" in prompt
    assert "- data_write: data, range 0..65535" in prompt
    assert "- DEPTH = 32" in prompt
    assert "Return exactly 80 transactions." in prompt
    assert "Cycles must be 0..79." in prompt
    assert "- syn_reset=1 at cycle 0" in prompt
    assert "- data_write must include: 0, 255" in prompt


def test_prompt_renders_per_request_from_deps(
    generator: LLMStimulusGenerator,
) -> None:
    """
    The target bins reach the model through the run's deps.

    This is what lets one agent serve a different target set per chunk;
    a baked system_prompt could not.
    """

    from pydantic_ai.models.test import TestModel

    with generator.batch_agent.override(model=TestModel()):
        result = generator.batch_agent.run_sync(
            generator._user_prompt(3),
            deps=PromptContext(
                target_bins=("B8",),
                count=3,
            ),
        )

    instructions = result.all_messages()[0].instructions

    assert "B8: FIFO at full occupancy" in instructions
    assert "- B3:" not in instructions
    assert "internal count up to DEPTH = 32" in instructions
