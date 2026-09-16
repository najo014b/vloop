"""
Request-level instrumentation for the LLM stimulus generator.

Wraps a live ``LLMStimulusGenerator`` instance so the model comparison can
report what it actually costs to use a model, rather than how many times
the engine decided to ask.

WHY THIS EXISTS
---------------
``GenericEngine.llm_calls`` counts *generations that reached the
generator*. That is not the number of API requests:

  * ``generate_population`` loops over bin-selector chunks and, inside
    each chunk, over ``llm_batch_size`` - one call can issue many
    ``run_sync`` requests;
  * ``core.generator._retry`` makes up to 4 attempts per request on
    transient failure.

So a single "LLM call" can be a dozen HTTP round trips. Counting has to
happen at the ``run_sync`` boundary, which is what this module patches.

It also captures token usage, which the generator otherwise discards -
pydantic-ai returns it on the result object and nothing reads it.

Nothing under verif/core is modified: the agents are patched on the
instance, at runtime, and ``restore()`` puts them back.
"""

from __future__ import annotations

import json
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional

@dataclass
class RequestRecord:
    """One ``run_sync`` attempt against the model."""

    agent: str                      # "single" or "batch"
    ok: bool
    seconds: float
    error: Optional[str] = None
    prompt_tokens: Optional[int] = None
    completion_tokens: Optional[int] = None
    total_tokens: Optional[int] = None

@dataclass
class LLMStats:
    """Aggregate LLM usage for one run."""

    model: Optional[str] = None
    requests: int = 0               # every run_sync attempt, retries included
    failures: int = 0               # attempts that raised
    seconds: float = 0.0
    prompt_tokens: Optional[int] = None
    completion_tokens: Optional[int] = None
    total_tokens: Optional[int] = None
    records: List[RequestRecord] = field(default_factory=list)

    @property
    def successes(self) -> int:
        return self.requests - self.failures

    def as_dict(self) -> Dict[str, Any]:
        """Summary suitable for metrics.json.

        Token fields stay None when the provider reports no usage - an
        unknown token count must never be rendered as 0, which would read
        as "this model is free".
        """

        return {
            "model": self.model,
            "requests": self.requests,
            "successful_requests": self.successes,
            "failed_requests": self.failures,
            "retry_rate": (
                round(self.failures / self.requests, 4)
                if self.requests else None
            ),
            "seconds": round(self.seconds, 3),
            "prompt_tokens": self.prompt_tokens,
            "completion_tokens": self.completion_tokens,
            "total_tokens": self.total_tokens,
        }

def _extract_usage(result: Any) -> Dict[str, Optional[int]]:
    """Pull token counts off a pydantic-ai result, if the provider sent any.

    The shape has moved between pydantic-ai versions and not every
    provider populates it, so every access is defensive and a miss yields
    None rather than 0.
    """

    usage = None

    getter = getattr(result, "usage", None)

    if callable(getter):
        try:
            usage = getter()
        except Exception:
            usage = None
    elif getter is not None:
        usage = getter

    if usage is None:
        return {"prompt_tokens": None,
                "completion_tokens": None,
                "total_tokens": None}

    def pick(*names: str) -> Optional[int]:
        for name in names:
            value = getattr(usage, name, None)
            if value is None and isinstance(usage, dict):
                value = usage.get(name)
            if isinstance(value, int):
                return value
        return None

    return {
        "prompt_tokens": pick(
            "request_tokens", "prompt_tokens", "input_tokens"),
        "completion_tokens": pick(
            "response_tokens", "completion_tokens", "output_tokens"),
        "total_tokens": pick("total_tokens"),
    }

class InstrumentedGenerator:
    """Patch a generator's agents to count requests and tokens."""

    def __init__(self, generator: Any) -> None:
        self.generator = generator
        self.stats = LLMStats(
            model=getattr(generator, "model_name", None))
        self._originals: Dict[str, Any] = {}

        for attr, label in (("agent", "single"), ("batch_agent", "batch")):
            agent = getattr(generator, attr, None)

            if agent is None or not hasattr(agent, "run_sync"):
                continue

            self._originals[attr] = agent.run_sync
            setattr(agent, "run_sync", self._wrap(agent.run_sync, label))

    def _wrap(self, original: Any, label: str):
        stats = self.stats

        def wrapped(*args: Any, **kwargs: Any) -> Any:
            started = time.time()

            try:
                result = original(*args, **kwargs)
            except Exception as exc:
                elapsed = time.time() - started
                stats.requests += 1
                stats.failures += 1
                stats.seconds += elapsed
                stats.records.append(RequestRecord(
                    agent=label, ok=False, seconds=round(elapsed, 3),
                    error=str(exc)[:200]))
                raise

            elapsed = time.time() - started
            usage = _extract_usage(result)

            stats.requests += 1
            stats.seconds += elapsed

            for key in ("prompt_tokens", "completion_tokens", "total_tokens"):
                value = usage[key]
                if value is not None:
                    current = getattr(stats, key)
                    setattr(stats, key,
                            value if current is None else current + value)

            stats.records.append(RequestRecord(
                agent=label, ok=True, seconds=round(elapsed, 3), **usage))

            return result

        return wrapped

    def restore(self) -> None:
        """Put the original ``run_sync`` methods back."""

        for attr, original in self._originals.items():
            agent = getattr(self.generator, attr, None)
            if agent is not None:
                setattr(agent, "run_sync", original)

        self._originals.clear()

    def write(self, path: Path) -> None:
        """Dump the per-request detail beside the run's other artefacts."""

        Path(path).write_text(json.dumps({
            "summary": self.stats.as_dict(),
            "requests": [asdict(r) for r in self.stats.records],
        }, indent=2), encoding="utf-8")

def instrument(generator: Any) -> Optional[InstrumentedGenerator]:
    """Instrument a generator, or return None when there is nothing to wrap."""

    if generator is None:
        return None

    return InstrumentedGenerator(generator)
