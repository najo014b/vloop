"""
The existing genetic algorithm, as a Strategy.

Imports ``crossover``, ``mutate`` and ``havoc_mutate`` from
``verif.core.ga`` rather than reimplementing them, so this arm is the
same operator set the production engine uses.

NOTE ON SELECTION: verif/core/ga.py exposes no selection function -
GenericEngine.breed_population picks parents inline with
``rng.sample`` over (seeds + archive elites). That inline policy cannot
be imported, so fitness-proportionate parent choice is implemented here
against the same ga operators. This is the one piece of the GA arm that
is not a direct import, and it is written to mirror the engine's
behaviour (two distinct parents, mutation applied to the child).
"""

from __future__ import annotations

from typing import Any, Dict, List, Sequence

from .. import ga
from ..ga import Stimulus

class GAStrategy:
    """Tournament selection + crossover + mutation, using core operators."""

    name = "ga"

    def __init__(
        self,
        schema: Any,
        n_transactions: int,
        population_size: int,
        mutation_rate: float = 0.08,
        tournament: int = 3,
        elitism: int = 1,
        **_: Any,
    ) -> None:
        self.schema = schema
        self.n = n_transactions
        self.population_size = population_size
        self.mutation_rate = mutation_rate
        self.tournament = tournament
        self.elitism = elitism
        self._gen = 0

    def _tournament_pick(
        self,
        population: Sequence[Stimulus],
        fitness: Sequence[float],
        rng: Any,
    ) -> Stimulus:
        """Best of ``tournament`` random draws."""

        indices = [
            rng.randrange(len(population))
            for _ in range(min(self.tournament, len(population)))
        ]

        best = max(indices, key=lambda i: fitness[i])

        return population[best]

    def propose(
        self,
        population: Sequence[Stimulus],
        fitness: Sequence[float],
        coverage: Dict[str, bool],
        rng: Any,
    ) -> List[Stimulus]:
        """Breed the next population from the evaluated one."""

        self._gen += 1

        if not population:
            return [
                ga.random_stimulus(
                    self.schema,
                    self.n,
                    f"gen{self._gen:03d}_{i:03d}",
                    rng,
                )
                for i in range(self.population_size)
            ]

        ranked = sorted(
            range(len(population)),
            key=lambda i: fitness[i],
            reverse=True,
        )

        children: List[Stimulus] = []

        # Elitism: carry the fittest through unchanged, re-identified so
        # every stimulus in a run still has a unique id.
        for i in ranked[: self.elitism]:
            elite = population[i]

            children.append(
                Stimulus(
                    f"gen{self._gen:03d}_{len(children):03d}",
                    [dict(t) for t in elite.transactions],
                    set(elite.target_bins),
                    dict(getattr(elite, "provenance", {}) or {}),
                )
            )

        while len(children) < self.population_size:
            sid = f"gen{self._gen:03d}_{len(children):03d}"

            parent_a = self._tournament_pick(population, fitness, rng)

            if len(population) >= 2:
                parent_b = self._tournament_pick(population, fitness, rng)

                child = ga.crossover(
                    self.schema,
                    parent_a,
                    parent_b,
                    sid,
                    rng,
                )
            else:
                child = ga.havoc_mutate(
                    self.schema,
                    parent_a,
                    self.mutation_rate,
                    rng,
                )
                child.stimulus_id = sid

            child = ga.mutate(
                self.schema,
                child,
                self.mutation_rate,
                rng,
            )

            child.stimulus_id = sid

            children.append(child)

        return children[: self.population_size]
