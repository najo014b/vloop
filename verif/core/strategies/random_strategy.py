"""
Unguided random baseline (CRT-style).

Calls ``verif.core.ga.random_stimulus`` once per population slot and
ignores fitness and coverage entirely - the control arm that shows what a
given stimulus budget buys with no search pressure at all.
"""

from __future__ import annotations

from typing import Any, Dict, List, Sequence

from .. import ga
from ..ga import Stimulus

class RandomStrategy:
    """Draw an entirely fresh random population every generation."""

    name = "random"

    def __init__(
        self,
        schema: Any,
        n_transactions: int,
        population_size: int,
        **_: Any,
    ) -> None:
        self.schema = schema
        self.n = n_transactions
        self.population_size = population_size
        self._gen = 0

    def propose(
        self,
        population: Sequence[Stimulus],
        fitness: Sequence[float],
        coverage: Dict[str, bool],
        rng: Any,
    ) -> List[Stimulus]:
        """Fresh draws; ``population``, ``fitness`` and ``coverage`` unused."""

        self._gen += 1

        return [
            ga.random_stimulus(
                self.schema,
                self.n,
                f"gen{self._gen:03d}_{i:03d}",
                rng,
            )
            for i in range(self.population_size)
        ]
