"""
Fitness used for archive selection: a stimulus is "fit" if it found a bug,
period. Only fit stimuli get crossed over to build the next generation (see
engine.py's "combine" mode) - a stimulus that hits every coverage bin but
never trips an assertion doesn't count, no matter how thorough it is.

``score`` (coverage bins hit) still gets computed and reported the normal
way via scoreboard.fitness_score() - this only changes which fitness is
used to pick each niche's elite.
"""
from __future__ import annotations

from typing import Any, Dict

from .archive import ArchiveInfo


def compute_fitness(eval_result: Dict[str, Any], info: ArchiveInfo) -> float:
    """1.0 if the stimulus triggered at least one mismatch, else 0.0.

    Everyone in a bug niche ends up with the same fitness, so ties get
    broken by diversity in archive.commit() instead - whichever variant
    looks most different from the other niches' elites wins, not whichever
    one covered more bins."""
    return 1.0 if eval_result.get("mismatches") else 0.0
