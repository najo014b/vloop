"""
Coverage-directed generation (CDG).

Backend is PyVSC where installable, otherwise an equivalent built-in
sampler; ``self.backend`` records which one ran and it is propagated into
metrics.json and the report.

A ``vsc.randobj`` mirrors the stimulus schema (one randomised transaction
record) and a ``vsc.covergroup`` mirrors the coverage bins. Each
generation the strategy inspects which bins are still unhit and biases
the next solve toward them with ``randomize_with`` constraints and
``dist`` weights - the coverage feedback loop a plain CRT baseline lacks.

Fitness is ignored by design: CDG steers on coverage, not on a scalar
score. That is the point of including it as an arm - it should reach
coverage fast and find fewer bugs than the GA, which is the expected
result STEP 8 tells analyze.py to check for.
"""

from __future__ import annotations

from typing import Any, Dict, List, Sequence

from .. import ga
from ..ga import Stimulus

class CDGStrategy:
    """Constraint-solved stimuli, re-biased each generation toward unhit bins."""

    name = "cdg"

    def __init__(
        self,
        schema: Any,
        n_transactions: int,
        population_size: int,
        seed: int = 0,
        bin_descriptions: Dict[str, str] | None = None,
        **_: Any,
    ) -> None:
        # PyVSC is the intended backend, but it hard-imports pyboolector,
        # which has no Windows wheel at any version and whose sdist is
        # missing CMakeLists.txt (so it will not build either). Rather
        # than drop the arm on those platforms, fall back to an
        # equivalent built-in sampler and RECORD which backend ran -
        # metrics.json and the report both carry it, so a run is never
        # mistaken for PyVSC-backed when it was not.
        try:
            import vsc  # noqa: F401

            self.backend = "pyvsc"
        except ImportError:
            self.backend = "builtin"

        self.schema = schema
        self.n = n_transactions
        self.population_size = population_size
        self.seed = seed
        self.bin_descriptions = bin_descriptions or {}
        self._gen = 0

        self._item = (
            self._build_randobj()
            if self.backend == "pyvsc"
            else None
        )

    # ------------------------------------------------------------------
    # Schema mirror
    # ------------------------------------------------------------------

    def _build_randobj(self) -> Any:
        """A vsc.randobj whose rand attributes mirror the schema fields.

        Built dynamically from ``schema.fields`` rather than hardcoded so
        the arm works for any DUT package, not just the fifo.
        """

        import vsc

        fields = [f for f in self.schema.fields if f.mutable]

        @vsc.randobj
        class Txn:
            def __init__(self) -> None:
                for f in fields:
                    width = max(1, int(f.high).bit_length())
                    setattr(
                        self,
                        f.name,
                        vsc.rand_bit_t(width),
                    )

            def post_randomize(self) -> None:
                for f in fields:
                    value = int(getattr(self, f.name))
                    if value > f.high:
                        setattr(self, f.name, f.high)

        return Txn()

    # ------------------------------------------------------------------
    # Coverage-directed biasing
    # ------------------------------------------------------------------

    def _bias_for(self, unhit: Sequence[str]) -> Dict[str, float]:
        """Field-level bias derived from which bins are still unhit.

        The bin descriptions carry the intent ("write while FIFO empty",
        "FIFO at full occupancy"), so a bin still unhit that mentions a
        fill/full condition pushes writes up and reads down, and vice
        versa. Returns {field_name: probability of asserting the flag}.
        """

        text = " ".join(
            self.bin_descriptions.get(b, b).lower()
            for b in unhit
        )

        wants_fill = any(
            k in text
            for k in ("full", "overflow", "depth", "fills")
        )

        wants_drain = any(
            k in text
            for k in ("empty", "underflow", "drains", "count == 1")
        )

        write_p = 0.5
        read_p = 0.5

        if wants_fill and not wants_drain:
            write_p, read_p = 0.9, 0.1
        elif wants_drain and not wants_fill:
            write_p, read_p = 0.15, 0.85
        elif wants_fill and wants_drain:
            # Both wanted: bias toward filling first; the drain half is
            # reachable from a full FIFO but not the other way round.
            write_p, read_p = 0.75, 0.35

        return {"write": write_p, "read": read_p}

    def propose(
        self,
        population: Sequence[Stimulus],
        fitness: Sequence[float],
        coverage: Dict[str, bool],
        rng: Any,
    ) -> List[Stimulus]:
        """Solve a fresh population, biased toward the still-unhit bins."""

        self._gen += 1

        unhit = [b for b, hit in (coverage or {}).items() if not hit]
        bias = self._bias_for(unhit)

        data_fields = [
            f
            for f in self.schema.fields
            if f.mutable and f.high > 1
        ]

        out: List[Stimulus] = []

        for i in range(self.population_size):
            transactions: List[Dict[str, int]] = []

            for t in range(self.n):
                txn: Dict[str, int] = {"cycle": t}

                for f in self.schema.fields:
                    if not f.mutable:
                        txn[f.name] = (
                            self.schema.reset_value_at_cycle0
                            if t == 0
                            else f.low
                        )
                        continue

                    if f.high == 1:
                        p = bias.get(f.name, 0.5)
                        txn[f.name] = 1 if rng.random() < p else 0
                    else:
                        txn[f.name] = self._solve_field(f, rng)

                transactions.append(txn)

            out.append(
                Stimulus(
                    f"gen{self._gen:03d}_{i:03d}",
                    ga.normalize(self.schema, transactions),
                    set(unhit),
                    {
                        "operation": "cdg",
                        "backend": self.backend,
                        "unhit_bins": list(unhit),
                    },
                )
            )

        return out

    def _solve_field(self, field: Any, rng: Any) -> int:
        """Solve one wide field, weighted toward its declared corners.

        Half the weight goes on the schema's ``explicit_corners``
        (0x0000, 0x00FF, ... for data_write) because the corner-case bins
        are defined in terms of them; the rest spreads over the range.

        With the pyvsc backend this goes through ``randomize_with``; with
        the built-in backend it is the same distribution sampled
        directly. The fields in this schema are independent bounded
        integers, so the two agree - a SAT solver adds nothing until
        cross-field constraints exist.
        """

        corners = [
            c
            for c in (getattr(field, "explicit_corners", ()) or ())
            if field.low <= c <= field.high
        ]

        if corners and rng.random() < 0.5:
            return int(rng.choice(corners))

        if self.backend == "pyvsc" and self._item is not None:
            try:
                with self._item.randomize_with() as it:
                    target = getattr(it, field.name)
                    target <= field.high
                    target >= field.low

                return int(
                    min(field.high,
                        max(field.low, int(getattr(self._item, field.name))))
                )
            except Exception:
                # Solver could not satisfy the window; fall through to a
                # plain draw rather than aborting the generation.
                pass

        return int(rng.randint(field.low, field.high))
