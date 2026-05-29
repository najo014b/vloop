from __future__ import annotations

import json
import os
import sys
import time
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


def _build_system_prompt(batch: bool = False) -> str:
    depth = _DEPTH
    width = _WIDTH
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

    return_line = (
        "Return a list of diverse stimuli in the structured output schema.\n"
        "Each stimulus must contain exactly 50 transactions.\n"
        "Make each stimulus structurally different (varied burst patterns and read/write ratios)."
        if batch else
        "Return exactly 50 transactions in the structured output schema."
    )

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
        return_line,
        "",
        "Rules:",
        "- cycle from 0 to 49",
        "- syn_reset=1 at cycle 0 (mandatory)",
        "- include writes, reads, simultaneous read/write, and idle cycles",
        "- MANDATORY: At least one transaction must have wr_data=0x0000 (with wr_en=1)",
        "- MANDATORY: At least one transaction must have wr_data=0x00FF (with wr_en=1)",
        "- try to hit requested coverage bins",
        "- do not invent fields outside the schema",
        "- Return ONLY JSON, no explanatory text",
    ])


_SYSTEM_PROMPT       = _build_system_prompt(batch=False)
_BATCH_SYSTEM_PROMPT = _build_system_prompt(batch=True)


def _retry_with_exponential_backoff(
    func,
    *args,
    max_retries: int = 5,
    initial_delay: float = 2.0,
    max_delay: float = 60.0,
    **kwargs,
):
    """
    Retry a function with exponential backoff.
    Handles temporary API unavailability (503 errors).
    
    Args:
        func: Function to call
        *args: Positional arguments to pass to func
        max_retries: Maximum number of retry attempts
        initial_delay: Initial delay in seconds (will double each retry)
        max_delay: Maximum delay between retries
        **kwargs: Keyword arguments to pass to func
        
    Returns:
        Result of func call
        
    Raises:
        Last exception if all retries exhausted
    """
    delay = initial_delay
    last_error = None
    
    for attempt in range(max_retries + 1):
        try:
            return func(*args, **kwargs)
        except Exception as e:
            last_error = e
            error_msg = str(e).lower()
            
            # Quota exhausted (daily/monthly hard limit)  - retrying will never help
            if any(s in error_msg for s in ["perday", "per_day", "free_tier", "quota_exceeded",
                                             "daily", "monthly", "billing"]):
                raise RuntimeError(
                    "API quota exhausted (daily/monthly limit reached). "
                    "Enable billing or wait for the quota window to reset. "
                    f"Original error: {e}"
                ) from e

            # Temporary errors  - retryable with exponential backoff
            if any(code in error_msg for code in ["503", "502", "500", "429",
                                                    "unavailable", "overload",
                                                    "high demand", "temporarily",
                                                    "rate limit", "resource_exhausted"]):
                if attempt < max_retries:
                    print(
                        f"[Retry {attempt + 1}/{max_retries}] "
                        f"API temporary error ({type(e).__name__}). "
                        f"Waiting {delay:.1f}s before retry..."
                    )
                    time.sleep(delay)
                    delay = min(delay * 1.5, max_delay)
                else:
                    print(f"[Retry Failed] Exhausted {max_retries} retries.")
                    break
            else:
                # Non-retryable error (auth, bad request, etc.)  - raise immediately
                raise
    
    # All retries exhausted
    raise last_error



class GeneratedFIFOStimulus(BaseModel):
    transactions: List[FIFOTransaction] = Field(min_length=50, max_length=50)


class GeneratedFIFOPopulation(BaseModel):
    """Returned by one batch LLM call  - N stimuli in a single round-trip."""
    stimuli: List[GeneratedFIFOStimulus]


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
        self.model_name = model_name or os.getenv("PYDANTIC_AI_MODEL", "google:gemini-2.5-flash")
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
            self.batch_agent = Agent(
                self.model_name,
                output_type=GeneratedFIFOPopulation,
                system_prompt=_BATCH_SYSTEM_PROMPT,
            )
        except Exception as exc:
            raise RuntimeError(
                f"Could not initialise pydantic_ai model {self.model_name!r}: {exc}"
            ) from exc

    # -- data loading ----------------------------------------------------------

    def _load_coverplan_json(self) -> Dict[str, Any]:
        if self.coverplan_json_path.exists():
            return json.loads(self.coverplan_json_path.read_text(encoding="utf-8"))
        return {
            "dut": "fifo",
            "bins": [{"id": f"B{i}", "description": f"Coverage bin {i}"} for i in range(1, 13)],
        }

    # -- prompt builder --------------------------------------------------------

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

    # -- tracker interface -----------------------------------------------------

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

    # -- validation ------------------------------------------------------------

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

    # -- generation ------------------------------------------------------------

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
        # Use retry logic for API calls (handles 503 UNAVAILABLE errors)
        result = _retry_with_exponential_backoff(
            self.agent.run_sync,
            prompt,
            max_retries=5,
            initial_delay=2.0,
        )
        generated = result.output
        self._validate_llm_transactions(generated.transactions)

        return FIFOStimulus(
            stimulus_id=stimulus_id,
            target_bins={b["id"] for b in self.coverplan_data.get("bins", [])},
            transactions=generated.transactions,
        )

    def generate_population(
        self,
        count: int,
        stimulus_id_prefix: str,
        focus_bins: Set[str] | None = None,
        batch_size: int = 10,
    ) -> List[FIFOStimulus]:
        """
        Generate `count` stimuli using ceil(count / batch_size) LLM calls.

        e.g. count=50, batch_size=10 -> 5 API calls of 10 stimuli each.
        Smaller calls are more reliable against token-output and quota limits.
        Invalid stimuli are skipped and backfilled via single-call fallback.
        """
        target_bins = {b["id"] for b in self.coverplan_data.get("bins", [])}
        results: List[FIFOStimulus] = []

        for batch_start in range(0, count, batch_size):
            n_this = min(batch_size, count - batch_start)

            active = self.tracker.active_bins(self.all_bins, threshold=0.6)
            if focus_bins:
                forced = [b for b in focus_bins if b not in set(active)]
                active = forced + active
            focused = set(self.selector.select(active, focus_override=focus_bins or set()))

            prompt = f"Generate {n_this} stimuli.\n" + self.llm_prompt(active_bins=active, focus_bins=focused)

            result = _retry_with_exponential_backoff(
                self.batch_agent.run_sync,
                prompt,
                max_retries=5,
                initial_delay=2.0,
            )
            population = result.output

            for i, gen_stim in enumerate(population.stimuli[:n_this]):
                sid = f"{stimulus_id_prefix}_{batch_start + i:03d}"
                try:
                    self._validate_llm_transactions(gen_stim.transactions)
                    results.append(FIFOStimulus(
                        stimulus_id=sid,
                        target_bins=target_bins,
                        transactions=gen_stim.transactions,
                    ))
                except ValueError as e:
                    print(f"  [Batch] Skipping invalid stimulus {sid}: {e}")

            print(f"  [Batch {batch_start // batch_size + 1}/{-(-count // batch_size)}] "
                  f"{len(population.stimuli[:n_this])} generated, {len(results)} valid total")

        # Backfill any invalid slots with targeted single calls
        while len(results) < count:
            idx = len(results)
            sid = f"{stimulus_id_prefix}_{idx:03d}_retry"
            print(f"  [Fallback] Generating missing slot {idx}")
            try:
                results.append(self.generate_targeted_stimulus(sid, focus_bins=focus_bins))
            except Exception as e:
                print(f"  [Fallback] Failed: {e}")
                break

        return results[:count]
