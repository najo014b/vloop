"""
Particle-swarm search over the stimulus genome (pyswarms).

ENCODING (see encoding.py for the full schema dump)
---------------------------------------------------
Per transaction the fifo schema declares:

    syn_reset   0..1   NOT mutable  -> excluded, rebuilt by decode()
    write       0..1   binary flag  -> BinaryPSO block
    read        0..1   binary flag  -> BinaryPSO block
    data_write  0..65535 integer    -> GlobalBestPSO block, round + clip

With num_transactions = 80 that is 160 binary dimensions and 80
continuous dimensions per particle. Two swarms are run in lockstep over
the same particle index, and the two halves of particle i are decoded
together into stimulus i - so a "particle" is one whole stimulus.

Cost is ``-fitness`` because pyswarms minimises.

One pyswarms iteration is run per generation (``n_particles =
population_size``), which keeps the stimulus budget identical to every
other arm: exactly population_size x generations evaluations.
"""

from __future__ import annotations

from typing import Any, Dict, List, Sequence

import numpy as np

from ..ga import Stimulus
from . import encoding

class PSOStrategy:
    """Hybrid binary + continuous PSO over the encoded stimulus."""

    name = "pso"

    def __init__(
        self,
        schema: Any,
        n_transactions: int,
        population_size: int,
        seed: int = 0,
        options: Dict[str, float] | None = None,
        **_: Any,
    ) -> None:
        try:
            import pyswarms  # noqa: F401
        except ImportError as exc:  # pragma: no cover - env dependent
            raise ImportError(
                "pso strategy needs pyswarms: "
                "pip install -r requirements-experiment.txt"
            ) from exc

        self.schema = schema
        self.n = n_transactions
        self.population_size = population_size
        self.seed = seed
        self._gen = 0

        self.n_bin, self.n_con = encoding.dimensions(
            schema,
            n_transactions,
        )

        lows, highs = encoding.bounds(schema, n_transactions)
        self._bounds = (
            np.array(lows, dtype=float),
            np.array(highs, dtype=float),
        )

        self.options = options or {
            "c1": 1.5,
            "c2": 1.5,
            "w": 0.7,
            "k": max(1, population_size // 2),
            "p": 2,
        }

        self._rs = np.random.RandomState(seed)

        # Swarm state, carried across generations so velocity and the
        # personal/global bests actually accumulate. Initialised lazily
        # from generation 0's population so PSO starts from the same LLM
        # seeds every other arm starts from.
        self._bin_swarm = None
        self._con_swarm = None

    # ------------------------------------------------------------------
    # Swarm construction
    # ------------------------------------------------------------------

    def _init_swarms(self, population: Sequence[Stimulus]) -> None:
        from pyswarms.discrete import BinaryPSO
        from pyswarms.single import GlobalBestPSO

        bin_init = np.zeros(
            (self.population_size, self.n_bin),
            dtype=int,
        )

        con_init = np.zeros(
            (self.population_size, self.n_con),
            dtype=float,
        )

        for i in range(self.population_size):
            source = population[i % len(population)]
            bits, values = encoding.encode(self.schema, source)

            bin_init[i, : len(bits)] = bits[: self.n_bin]
            con_init[i, : len(values)] = values[: self.n_con]

        binary_options = {
            k: v
            for k, v in self.options.items()
            if k in ("c1", "c2", "w", "k", "p")
        }

        self._bin_swarm = BinaryPSO(
            n_particles=self.population_size,
            dimensions=self.n_bin,
            options=binary_options,
            init_pos=bin_init,
        )

        self._con_swarm = GlobalBestPSO(
            n_particles=self.population_size,
            dimensions=self.n_con,
            options={
                k: self.options[k]
                for k in ("c1", "c2", "w")
            },
            bounds=self._bounds,
            init_pos=con_init,
        )

    # ------------------------------------------------------------------
    # Strategy protocol
    # ------------------------------------------------------------------

    def _positions(self) -> List[Stimulus]:
        """Decode the current swarm positions into stimuli."""

        bin_pos = self._bin_swarm.swarm.position
        con_pos = self._con_swarm.swarm.position

        return [
            encoding.decode(
                self.schema,
                bin_pos[i],
                con_pos[i],
                self.n,
                f"gen{self._gen:03d}_{i:03d}",
            )
            for i in range(self.population_size)
        ]

    def propose(
        self,
        population: Sequence[Stimulus],
        fitness: Sequence[float],
        coverage: Dict[str, bool],
        rng: Any,
    ) -> List[Stimulus]:
        """Advance both swarms one iteration and decode the new positions."""

        self._gen += 1

        if self._bin_swarm is None:
            self._init_swarms(population)

        # pyswarms minimises, so cost is negated fitness.
        cost = np.array(
            [-float(f) for f in fitness],
            dtype=float,
        )

        self._step(self._bin_swarm, cost, binary=True)
        self._step(self._con_swarm, cost, binary=False)

        return self._positions()

    def _step(self, swarm_obj: Any, cost: np.ndarray, binary: bool) -> None:
        """One manual pyswarms iteration driven by externally computed cost.

        pyswarms' own ``optimize()`` wants to call the objective itself,
        but our objective is "run the stimulus through the golden model
        and the DUT" - it cannot be evaluated inside the optimiser without
        breaking the shared budget. So the update rule is driven directly:
        record the cost we measured, refresh the bests, then advance
        velocity and position with pyswarms' own operators.
        """

        from pyswarms.backend import operators as ops
        from pyswarms.backend.topology import Ring, Star

        swarm = swarm_obj.swarm

        swarm.current_cost = cost

        if swarm.pbest_cost is None or not len(swarm.pbest_cost):
            swarm.pbest_cost = cost.copy()
            swarm.pbest_pos = swarm.position.copy()
        else:
            improved = cost < swarm.pbest_cost
            swarm.pbest_cost = np.where(
                improved,
                cost,
                swarm.pbest_cost,
            )
            swarm.pbest_pos[improved] = swarm.position[improved]

        topology = getattr(swarm_obj, "top", None) or Star()

        # BinaryPSO uses a Ring topology, whose compute_gbest needs the
        # neighbourhood size k and the Minkowski p-norm; GlobalBestPSO
        # uses Star, which takes neither.
        if isinstance(topology, Ring):
            swarm.best_pos, swarm.best_cost = topology.compute_gbest(
                swarm,
                p=self.options.get("p", 2),
                k=min(
                    int(self.options.get("k", 2)),
                    self.population_size,
                ),
            )
        else:
            swarm.best_pos, swarm.best_cost = topology.compute_gbest(swarm)

        swarm.velocity = ops.compute_velocity(
            swarm,
            swarm_obj.velocity_clamp,
            getattr(swarm_obj, "vh", None),
            self._bounds if not binary else None,
        )

        if binary:
            # BinaryPSO maps velocity through a sigmoid to flip bits.
            probability = 1.0 / (1.0 + np.exp(-swarm.velocity))
            swarm.position = (
                self._rs.random_sample(swarm.position.shape) < probability
            ).astype(int)
        else:
            swarm.position = ops.compute_position(
                swarm,
                self._bounds,
                getattr(swarm_obj, "bh", None),
            )
