"""
Search-strategy interface for the controlled strategy comparison.

Only the *search step* varies between experiment arms. The coverage plan,
LLM seeding at gen000, dual-model execution, fitness, BinSuccessTracker,
the AFL-havoc escalation switch and termination all come from
``verif/core`` unchanged; a Strategy supplies nothing but the next
population.

This module is additive - nothing in verif/core imports it, so the
existing CLI and engine behave exactly as before.
"""

from __future__ import annotations

from typing import Any, Dict, List, Protocol, Sequence

from .ga import Stimulus

class Strategy(Protocol):
    """One stimulus-search strategy.

    ``propose`` is called once per generation and returns the next
    population. Implementations may ignore any argument they do not need
    (``random`` ignores fitness and coverage entirely), but must always
    return exactly ``population_size`` stimuli so every arm executes the
    same budget - see the assertion in ``scripts/run_strategy.py``.
    """

    name: str

    def propose(
        self,
        population: Sequence[Stimulus],
        fitness: Sequence[float],
        coverage: Dict[str, bool],
        rng: Any,
    ) -> List[Stimulus]:
        """Return the next population.

        Args:
            population: the generation just evaluated, in evaluation order.
            fitness:    fitness of each member, same order and length.
            coverage:   cumulative {bin_id: hit} across the run so far.
            rng:        the run's seeded ``random.Random``.
        """
        ...
