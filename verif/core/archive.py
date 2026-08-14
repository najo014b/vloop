"""
Bug-signature archive (one elite stimulus per distinct bug type).

A "niche" is one distinct bug: roughly, which check failed, what kind of
checker it was, and where in the trace. Keeping one elite per niche means an
easy-to-trigger bug can't crowd out rarer ones. There's also a reserved
BASELINE niche for stimuli that didn't trigger anything.

classify() is read-only - it just tells you whether a result is a new
signature or beats the current elite. commit() does the actual write, once
fitness has already been computed from classify()'s answer.
"""
from __future__ import annotations

import hashlib
import random
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Set, Tuple

BASELINE_NICHE = "__baseline__"
MISC_NICHE = "__misc__"


# bug signatures

def cycle_bucket(cycle: Any, bucket_size: int = 8) -> int:
    """Coarsen a cycle index so near-identical-cycle failures share a niche."""
    try:
        return int(cycle) // max(1, bucket_size)
    except (TypeError, ValueError):
        return 0


def bug_signature(violation: Dict[str, Any], bucket_size: int = 8) -> str:
    """Hash of (which check failed, what kind of violation, cycle bucket).
    The "which check" id is whatever the violation has: assertion, bin, or field."""
    failing_id = violation.get("assertion") or violation.get("bin") or violation.get("field") or "unknown"
    checker_name = violation.get("type", "unknown")
    bucket = cycle_bucket(violation.get("cycle"), bucket_size)
    raw = f"{failing_id}|{checker_name}|{bucket}"
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:16]


def signatures_for(violations: List[Dict[str, Any]], bucket_size: int = 8) -> Set[str]:
    return {bug_signature(v, bucket_size) for v in violations}


# niche / archive

@dataclass
class Niche:
    signature: str
    elite: Optional[Dict[str, Any]] = None      # evaluate() result dict
    elite_fitness: float = float("-inf")
    elite_diversity: float = float("-inf")       # diversity the elite was accepted with
    visits: int = 0
    gens_since_improvement: int = 0

    def bump_visit(self, cap: int) -> None:
        if self.visits < cap:
            self.visits += 1


@dataclass
class ArchiveInfo:
    """Read-only classification of one individual against the current archive state."""
    is_baseline: bool
    signatures: Set[str]
    new_signature: bool           # True if any triggered signature has no niche yet
    beats_elite_on_score: bool    # True if it out-covers the current elite of >=1 of its niches


class Archive:
    def __init__(self, max_niches: int = 50, visit_cap: int = 20, cycle_bucket_size: int = 8) -> None:
        self.max_niches = max_niches
        self.visit_cap = visit_cap
        self.cycle_bucket_size = cycle_bucket_size
        self.niches: Dict[str, Niche] = {BASELINE_NICHE: Niche(BASELINE_NICHE)}

    # read side

    @property
    def bug_niches(self) -> List[Niche]:
        return [n for sig, n in self.niches.items() if sig not in (BASELINE_NICHE, MISC_NICHE)]

    def classify(self, eval_result: Dict[str, Any]) -> ArchiveInfo:
        mismatches = eval_result.get("mismatches", [])
        if not mismatches:
            # beats_elite_on_score doesn't really mean anything here since the
            # baseline branch doesn't use it - commit() decides replacement
            return ArchiveInfo(is_baseline=True, signatures={BASELINE_NICHE},
                                new_signature=False, beats_elite_on_score=True)

        sigs = signatures_for(mismatches, self.cycle_bucket_size)
        new_signature = any(sig not in self.niches for sig in sigs)
        score = eval_result.get("score", 0.0)
        beats = False
        for sig in sigs:
            niche = self.niches.get(sig)
            if niche is None or niche.elite is None or score > niche.elite.get("score", float("-inf")):
                beats = True
                break
        return ArchiveInfo(is_baseline=False, signatures=sigs,
                            new_signature=new_signature, beats_elite_on_score=beats)

    # write side

    def _get_or_create(self, sig: str) -> Niche:
        if sig not in self.niches:
            self.niches[sig] = Niche(sig)
        return self.niches[sig]

    def commit(self, eval_result: Dict[str, Any], info: ArchiveInfo, diversity: float = 0.0) -> Set[str]:
        """Replace a niche's elite if this individual's fitness beats it.
        Ties are broken by diversity. Visits get bumped either way. Returns
        the signatures that actually got replaced."""
        replaced: Set[str] = set()
        fitness = eval_result["fitness"]
        for sig in info.signatures:
            niche = self._get_or_create(sig)
            niche.bump_visit(self.visit_cap)
            is_new = niche.elite is None
            better = is_new or fitness > niche.elite_fitness
            tie = (not better) and not is_new and fitness == niche.elite_fitness and diversity > niche.elite_diversity
            if better or tie:
                niche.elite = eval_result
                niche.elite_fitness = fitness
                niche.elite_diversity = diversity
                niche.gens_since_improvement = 0
                replaced.add(sig)
        return replaced

    def end_generation(self, touched: Set[str]) -> None:
        """Increment gens_since_improvement for every niche not touched this generation."""
        for sig, niche in self.niches.items():
            if sig not in touched:
                niche.gens_since_improvement += 1

    def cap_size(self) -> None:
        """Once there are more niches than max_niches, dump the least-recently-
        improved ones into a shared MISC niche (keeping the best elite of the bunch)."""
        bug = self.bug_niches
        if len(bug) <= self.max_niches:
            return
        bug_sorted = sorted(bug, key=lambda n: (-n.gens_since_improvement, n.visits))
        overflow = bug_sorted[: len(bug) - self.max_niches]
        misc = self._get_or_create(MISC_NICHE)
        for niche in overflow:
            if niche.elite is not None and (misc.elite is None or niche.elite_fitness > misc.elite_fitness):
                misc.elite = niche.elite
                misc.elite_fitness = niche.elite_fitness
            misc.visits += niche.visits
            misc.gens_since_improvement = min(misc.gens_since_improvement, niche.gens_since_improvement)
            del self.niches[niche.signature]

    # parent sampling

    def sample_parents(
        self, n: int, rng: random.Random, baseline_quota: float = 0.2,
    ) -> List[Tuple[str, Any]]:
        """Draw up to n (signature, Stimulus) pairs from the niche elites,
        weighted so rarely-visited niches get picked more often. A minimum
        baseline_quota fraction always comes from the baseline niche so it
        doesn't get starved once bugs start showing up."""
        elites = [(sig, ni) for sig, ni in self.niches.items() if ni.elite is not None]
        if not elites or n <= 0:
            return []

        picks: List[Tuple[str, Any]] = []
        baseline = self.niches.get(BASELINE_NICHE)
        if baseline is not None and baseline.elite is not None:
            baseline_n = max(1, round(n * baseline_quota))
            for _ in range(min(baseline_n, n)):
                picks.append((BASELINE_NICHE, baseline.elite["stimulus"]))

        remaining = n - len(picks)
        weights = [1.0 / (min(ni.visits, self.visit_cap) + 1) for _, ni in elites]
        for _ in range(max(0, remaining)):
            sig, niche = rng.choices(elites, weights=weights, k=1)[0]
            picks.append((sig, niche.elite["stimulus"]))
        return picks
