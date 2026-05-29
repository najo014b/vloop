from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Dict, List, Set

_DEFAULT_PATH = Path("output") / "bin_success_rates.json"


class BinSuccessTracker:
    """
    Persists per-bin hit statistics across GA generations and runs.

    A "clean hit" = bin fired AND the stimulus produced zero violations
    (no DUT-vs-SW mismatches, no invariant failures, no bin-assertion failures).

    A bin whose clean-hit rate >= threshold is considered well-exercised and
    is excluded from subsequent LLM prompts so the LLM focuses on problem bins.
    """

    def __init__(self, path: Path = _DEFAULT_PATH) -> None:
        self.path = Path(path)
        self._data: Dict[str, Dict[str, int]] = self._load()

    def _load(self) -> Dict[str, Dict[str, int]]:
        if self.path.exists():
            raw = json.loads(self.path.read_text(encoding="utf-8"))
            # Accept both flat {"B1": {...}} and legacy {"stats": {"B1": {...}}}
            return raw.get("stats", raw) if isinstance(raw, dict) else {}
        return {}

    def record_evaluation(
        self,
        hits: Dict[str, bool],
        mismatches: List[Any],
    ) -> None:
        """Record one stimulus evaluation  - call once per evaluated stimulus."""
        clean = len(mismatches) == 0
        for bin_id, hit in hits.items():
            if bin_id not in self._data:
                self._data[bin_id] = {"total_hits": 0, "clean_hits": 0}
            if hit:
                self._data[bin_id]["total_hits"] += 1
                if clean:
                    self._data[bin_id]["clean_hits"] += 1

    def success_rate(self, bin_id: str) -> float:
        s = self._data.get(bin_id, {})
        total = s.get("total_hits", 0)
        return s.get("clean_hits", 0) / total if total > 0 else 0.0

    def active_bins(self, all_bins: List[str], threshold: float = 0.6) -> List[str]:
        """Return bins that have NOT yet reached the success-rate threshold."""
        return [b for b in all_bins if self.success_rate(b) < threshold]

    def is_fully_covered(self, bin_id: str, min_hits: int = 3) -> bool:
        """
        A bin is 100% covered when:
          - hit at least min_hits times  (proves it is robustly reachable)
          - every hit was clean          (DUT always correct when condition fires)
        One hit could be a fluke; min_hits=3 gives confidence.
        """
        s = self._data.get(bin_id, {})
        total = s.get("total_hits", 0)
        clean = s.get("clean_hits", 0)
        return total >= min_hits and clean == total

    def fully_covered_bins(self, all_bins: List[str], min_hits: int = 3) -> List[str]:
        """Return bins that have reached 100% functional coverage."""
        return [b for b in all_bins if self.is_fully_covered(b, min_hits)]

    def coverage_summary(self, all_bins: List[str], min_hits: int = 3) -> Dict[str, Any]:
        """High-level coverage report: fully covered / partially hit / never hit."""
        fully  = [b for b in all_bins if self.is_fully_covered(b, min_hits)]
        never  = [b for b in all_bins if self._data.get(b, {}).get("total_hits", 0) == 0]
        partly = [b for b in all_bins if b not in set(fully) and b not in set(never)]
        return {
            "total_bins":     len(all_bins),
            "fully_covered":  len(fully),
            "partially_hit":  len(partly),
            "never_hit":      len(never),
            "coverage_pct":   round(len(fully) / len(all_bins) * 100, 1) if all_bins else 0.0,
            "fully_covered_bins":  fully,
            "partially_hit_bins":  partly,
            "never_hit_bins":      never,
        }

    def get_stats(self) -> Dict[str, Any]:
        return {
            bin_id: {
                "total_hits": s.get("total_hits", 0),
                "clean_hits": s.get("clean_hits", 0),
                "success_rate": round(self.success_rate(bin_id), 3),
            }
            for bin_id, s in self._data.items()
        }

    def save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.write_text(
            json.dumps(self.get_stats(), indent=2),
            encoding="utf-8",
        )


class BinSelector:
    """
    Round-robin selector that ensures every active bin gets equal LLM prompt exposure.

    Internally tracks how many times each bin has been selected.  Each call to
    ``select()`` picks the ``batch_size`` active bins with the lowest exposure
    count (ties broken by canonical bin order), advances their counters, and
    returns them.  Caller-forced ``focus_override`` bins are always included
    first and count toward the batch budget.
    """

    def __init__(self, all_bins: List[str], batch_size: int = 4) -> None:
        self.all_bins = list(all_bins)
        self.batch_size = batch_size
        self._exposure: Dict[str, int] = {b: 0 for b in all_bins}

    def select(
        self,
        active_bins: List[str],
        focus_override: Set[str] | None = None,
    ) -> List[str]:
        """
        Return up to ``batch_size`` bins to highlight in the LLM prompt.

        focus_override bins are always included (pinned), using up slots.
        Remaining slots filled via lowest-exposure round-robin.
        """
        if not active_bins:
            return []

        active_set = set(active_bins)
        pinned = [b for b in (focus_override or []) if b in active_set]

        remaining = [
            b for b in self.all_bins
            if b in active_set and b not in set(pinned)
        ]
        remaining.sort(key=lambda b: (self._exposure.get(b, 0), self.all_bins.index(b)))

        slots_left = max(0, self.batch_size - len(pinned))
        selected = pinned + remaining[:slots_left]

        for b in selected:
            self._exposure[b] = self._exposure.get(b, 0) + 1

        return selected

    def exposure_counts(self) -> Dict[str, int]:
        return dict(self._exposure)
