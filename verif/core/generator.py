"""
LLM-driven, coverage-targeted stimulus generation - generic over any DUT.

Builds pydantic output models *from the TransactionSchema* (so the LLM is forced
into the DUT's exact field set and bit-width ranges), prompts a pydantic-ai agent
to target still-uncovered coverage bins, validates every returned stimulus, and
hands back core.ga.Stimulus objects the engine can evolve.

If pydantic-ai / an API key is unavailable, or generation fails, the caller's
local pattern fallback is used instead - the engine never hard-fails on the LLM.
"""
from __future__ import annotations

import os
import time
from typing import Any, Dict, List, Optional, Set, Tuple, Type

from pydantic import BaseModel, Field as PField, create_model

from . import ga
from .adapter import DUTAdapter
from .ga import Stimulus
from .schema import FieldKind, TransactionSchema


# --------------------------------------------------------------------------- #
# Structural validator
# --------------------------------------------------------------------------- #

class StimulusValidator:
    """
    Checks that a generated stimulus is structurally correct AND meets the DUT's
    stated requirements before it enters the population.

    Structural (always):
      - exactly num_transactions transactions
      - cycles are 0..n-1 in order
      - every schema field present and within its [low, high] range
      - reset convention satisfied at cycle 0
    Requirements (optional, from the DUT package):
      - mandatory_values: each listed value must appear in its field at least once
    """

    def __init__(self, schema: TransactionSchema, n: int,
                 mandatory_values: Optional[Dict[str, List[int]]] = None) -> None:
        self.schema = schema
        self.n = n
        self.mandatory_values = mandatory_values or {}

    def validate(self, transactions: List[Dict[str, int]]) -> Tuple[bool, List[str]]:
        errs: List[str] = []
        if len(transactions) != self.n:
            errs.append(f"expected {self.n} transactions, got {len(transactions)}")

        for i, txn in enumerate(transactions):
            if txn.get("cycle") != i:
                errs.append(f"cycle[{i}] = {txn.get('cycle')} (expected {i})")
            for f in self.schema.fields:
                if f.name not in txn:
                    errs.append(f"cycle {i}: missing field '{f.name}'")
                    continue
                v = txn[f.name]
                if not (f.low <= v <= f.high):
                    errs.append(f"cycle {i}: {f.name}={v} out of range [{f.low},{f.high}]")

        rf = self.schema.reset_field
        if rf is not None and transactions:
            if transactions[0].get(rf.name) != self.schema.reset_value_at_cycle0:
                errs.append(f"cycle 0 must assert {rf.name}={self.schema.reset_value_at_cycle0}")

        for field_name, values in self.mandatory_values.items():
            present = {t.get(field_name) for t in transactions}
            for want in values:
                if want not in present:
                    errs.append(f"required value {field_name}={want} never appears")

        return (not errs), errs


# --------------------------------------------------------------------------- #
# Dynamic pydantic output models (from the schema)
# --------------------------------------------------------------------------- #

def build_transaction_model(schema: TransactionSchema, name: str = "Txn") -> Type[BaseModel]:
    fields: Dict[str, Any] = {"cycle": (int, PField(ge=0))}
    for f in schema.fields:
        fields[f.name] = (int, PField(ge=f.low, le=f.high, description=f"{f.name} ({f.kind.value})"))
    return create_model(name, **fields)


def build_output_models(schema: TransactionSchema, n: int):
    txn_model = build_transaction_model(schema, "GTxn")
    one = create_model(
        "GeneratedStimulus",
        transactions=(List[txn_model], PField(min_length=n, max_length=n)),
    )
    batch = create_model(
        "GeneratedPopulation",
        stimuli=(List[one], PField(min_length=1)),
    )
    return one, batch


# --------------------------------------------------------------------------- #
# Retry with backoff (transient API errors)
# --------------------------------------------------------------------------- #

def _retry(func, *args, max_retries: int = 4, initial: float = 2.0, max_delay: float = 30.0, **kwargs):
    delay, last = initial, None
    for attempt in range(max_retries + 1):
        try:
            return func(*args, **kwargs)
        except Exception as e:  # noqa: BLE001
            last = e
            msg = str(e).lower()
            if any(s in msg for s in ("perday", "quota_exceeded", "billing", "daily", "monthly")):
                raise RuntimeError(f"API quota exhausted: {e}") from e
            transient = any(c in msg for c in ("503", "502", "500", "429", "unavailable",
                                               "overload", "rate limit", "resource_exhausted", "temporarily"))
            if transient and attempt < max_retries:
                time.sleep(delay)
                delay = min(delay * 1.5, max_delay)
            else:
                raise
    raise last  # pragma: no cover


# --------------------------------------------------------------------------- #
# Generator
# --------------------------------------------------------------------------- #

class LLMStimulusGenerator:
    """Implements the engine's StimulusGenerator protocol."""

    def __init__(self, adapter: DUTAdapter, tracker: Any = None,
                 model_name: Optional[str] = None, selector_batch_size: int = 4) -> None:
        self.adapter = adapter
        self.schema = adapter.schema
        self.n = adapter.num_transactions
        self.tracker = tracker
        self.model_name = model_name or os.getenv("PYDANTIC_AI_MODEL", "google:gemini-2.0-flash")
        self.validator = StimulusValidator(self.schema, self.n, adapter.mandatory_values)

        from bin_tracker import BinSelector  # shared infra
        self.selector = BinSelector(adapter.all_bins, batch_size=selector_batch_size)

        from pydantic_ai import Agent
        one_model, batch_model = build_output_models(self.schema, self.n)
        sysprompt = self._system_prompt()
        self.agent = Agent(self.model_name, output_type=one_model, system_prompt=sysprompt)
        self.batch_agent = Agent(self.model_name, output_type=batch_model, system_prompt=sysprompt)

    # -- prompts ---------------------------------------------------------------

    def _system_prompt(self) -> str:
        lines = [f"DUT: {self.adapter.name}", "", "Drivable input fields (set only these + 'cycle'):"]
        for f in self.schema.fields:
            lines.append(f"  - {f.name:18} : {f.kind.value:7} range 0x0..0x{f.high:X}")
        lines += ["", "Coverage bins (try to make conditions occur):"]
        for b in self.adapter.all_bins:
            desc = self.adapter.bin_descriptions.get(b, "")
            lines.append(f"  {b}: {desc}" if desc else f"  {b}")
        rf = self.schema.reset_field
        lines += [
            "",
            f"Return exactly {self.n} transactions with cycle 0..{self.n - 1}.",
            "Rules:",
            f"- cycle runs 0..{self.n - 1} in order",
        ]
        if rf is not None:
            lines.append(f"- {rf.name}={self.schema.reset_value_at_cycle0} at cycle 0 (mandatory)")
        for field_name, vals in self.adapter.mandatory_values.items():
            lines.append(f"- {field_name} must take each of these values at least once: "
                         + ", ".join(f"0x{v:X}" for v in vals))
        lines += [
            "- never exceed any field's stated range",
            "- include diverse activity (active, idle, back-to-back, boundary)",
            "- Return ONLY structured JSON, no prose",
        ]
        return "\n".join(lines)

    def _target_bins(self, focus_bins: Optional[Set[str]]) -> List[str]:
        if self.tracker is not None:
            active = self.tracker.active_bins(self.adapter.all_bins, threshold=0.6)
        else:
            active = list(self.adapter.all_bins)
        if focus_bins:
            active = [b for b in focus_bins if b not in active] + active
        focused = self.selector.select(active, focus_override=focus_bins or set())
        return focused or active or list(self.adapter.all_bins)

    def _user_prompt(self, count: int, focus_bins: Optional[Set[str]]) -> str:
        targets = ", ".join(self._target_bins(focus_bins)) or "all bins"
        verb = f"Generate {count} diverse stimuli" if count > 1 else "Generate a diverse stimulus"
        return f"{verb} ({self.n} transactions each) targeting these coverage bins: {targets}"

    # -- conversion ------------------------------------------------------------

    def _to_stimulus(self, gen_obj, sid: str, target_bins: Set[str]) -> Optional[Stimulus]:
        txns = [t.model_dump() if isinstance(t, BaseModel) else dict(t) for t in gen_obj.transactions]
        txns = ga.normalize(self.schema, txns)  # clamp + reindex cycles + reset convention
        ok, errs = self.validator.validate(txns)
        if not ok:
            print(f"  [validator] rejected {sid}: {errs[0]}" + (f" (+{len(errs)-1} more)" if len(errs) > 1 else ""))
            return None
        return Stimulus(sid, txns, set(target_bins))

    # -- public API (StimulusGenerator protocol) ------------------------------

    def generate_population(self, count: int, prefix: str,
                            focus_bins: Optional[Set[str]] = None) -> List[Stimulus]:
        results: List[Stimulus] = []
        target = set(self._target_bins(focus_bins))
        batch_size = max(1, min(10, count))

        for start in range(0, count, batch_size):
            n_this = min(batch_size, count - start)
            try:
                if n_this == 1:
                    out = _retry(self.agent.run_sync, self._user_prompt(1, focus_bins)).output
                    stims = [out]
                else:
                    out = _retry(self.batch_agent.run_sync, self._user_prompt(n_this, focus_bins)).output
                    stims = list(out.stimuli[:n_this])
            except Exception as e:  # noqa: BLE001
                print(f"  [LLM] batch @{start} failed: {e}")
                stims = []

            for i, gen_obj in enumerate(stims):
                sid = f"{prefix}_{start + i:03d}"
                stim = self._to_stimulus(gen_obj, sid, target)
                if stim is not None:
                    results.append(stim)

        # Backfill invalid/missing slots locally so the population is always full.
        rng = ga.random.Random(len(results) + count)
        while len(results) < count:
            idx = len(results)
            results.append(ga.pattern_stimulus(self.schema, self.n, f"{prefix}_{idx:03d}_local", idx, rng))
        return results[:count]
