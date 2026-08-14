"""
The main verification loop.

Each generation: generate -> evaluate against the golden model (+ coverage,
+ optional DUT run) -> tag bug signatures -> breed the next generation.

Breeding: whichever stimuli triggered a bug are the "fittest" and get
crossed over to build the next generation. If nothing new breaks for
``no_bug_patience`` generations in a row, we run one AFL-style generation
(stacked havoc mutation instead of crossover) to shake things up, then go
back to crossover breeding.

Doesn't import cocotb or any specific DUT - everything comes in through a
DUTAdapter, an optional stimulus generator, and an optional DUT runner
callback.
"""
from __future__ import annotations

import random
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, List, Optional, Protocol, Set

from . import ga
from .adapter import DUTAdapter, golden_run
from .archive import Archive
from .ga import Stimulus
from .qd import compute_fitness
from .scoreboard import (compare_responses, evaluate_assertions, evaluate_coverage,
                         evaluate_margins, fitness_score)

# A DUT runner takes (stimulus_dict, output_dir) and returns (mismatches, dut_responses).
DUTRunner = Callable[[Dict[str, Any], str], "tuple[List[Dict[str, Any]], List[Dict[str, int]]]"]


class StimulusGenerator(Protocol):
    """Optional LLM/other generator. Falls back to local generation if absent."""
    def generate_population(self, count: int, prefix: str,
                            focus_bins: Optional[Set[str]] = None) -> List[Stimulus]: ...


@dataclass
class EngineConfig:
    population_size: int = 50
    generations: int = 10000
    mutation_rate: float = 0.08
    diversity_threshold: float = 0.08
    seed: int = 1
    target_score: Optional[float] = None      # default: all bins
    run_dut: bool = False

    # bug-signature archive - just for bucketing, no fitness weights
    archive_max_niches: int = 50
    archive_visit_cap: int = 20
    archive_cycle_bucket: int = 8

    # combine / afl alternation
    no_bug_patience: int = 10   # generations with no new bug before one AFL gen fires
    afl_max_k: int = 4          # max stacked havoc operators during an AFL generation


@dataclass
class GenerationRecord:
    generation: int
    best_score: float
    best_fitness: float
    best_mismatches: int
    missed_bins: List[str]
    diversity: float
    mode: str            # "combine" (crossover of bug-triggering stimuli) or "afl"
    niche_count: int = 0


class GenericEngine:
    def __init__(
        self,
        adapter: DUTAdapter,
        config: EngineConfig,
        generator: Optional[StimulusGenerator] = None,
        dut_runner: Optional[DUTRunner] = None,
        tracker: Any = None,
    ) -> None:
        self.adapter = adapter
        self.cfg = config
        self.generator = generator
        self.dut_runner = dut_runner
        self.tracker = tracker
        self.rng = random.Random(config.seed)
        self.schema = adapter.schema
        self.n = adapter.num_transactions
        self.target_score = config.target_score if config.target_score is not None else float(len(adapter.all_bins))
        self.log: List[GenerationRecord] = []
        self.archive = Archive(max_niches=config.archive_max_niches,
                               visit_cap=config.archive_visit_cap,
                               cycle_bucket_size=config.archive_cycle_bucket)
        self.no_bug_streak = 0
        self.mode = "combine"

    # stimulus serialization

    def stim_to_dict(self, stim: Stimulus) -> Dict[str, Any]:

        return {
            "stimulus_id": stim.stimulus_id,
            "target_bins": sorted(stim.target_bins),
            "transactions": stim.transactions,
        }

    # population construction

    def initial_population(self) -> List[Stimulus]:
        size = self.cfg.population_size

        if self.generator is not None:
            try:
                pop = self.generator.generate_population(size, "gen000")
                if pop:
                    return pop[:size]
            except Exception as e:
                print(f"  [generator] failed ({e}); falling back to local patterns")
        return [ga.pattern_stimulus(self.schema, self.n, f"gen000_pat{i:03d}", i, self.rng)
                for i in range(size)]

    # evaluation

    def evaluate(self, stim: Stimulus, gen: int, output_root: Optional[str]) -> Dict[str, Any]:
        dut_responses: List[Dict[str, int]] = []

        if self.adapter.assertion_mode:
            # no golden model, so the DUT trace is what we score against -
            # bins + POST_ASSERTIONS are the only oracle, and it needs a real DUT run
            if not (self.cfg.run_dut and self.dut_runner is not None and output_root is not None):
                raise RuntimeError(
                    "golden-free (assertion) mode requires DUT execution "
                    "(dut-mode 'all'); there is no reference model to score against.")
            out_dir = f"{output_root}/gen{gen:03d}/{stim.stimulus_id}"
            _, dut_responses = self.dut_runner(self.stim_to_dict(stim), out_dir)
            hits, bin_violations = evaluate_coverage(self.adapter, stim.transactions, dut_responses)
            score = fitness_score(hits)
            mismatches = list(bin_violations)
            mismatches.extend(evaluate_assertions(self.adapter, stim.transactions, dut_responses))
            sw_responses = dut_responses  # no separate model run, just kept for logging
            margin_responses = dut_responses
        else:
            sw_responses = golden_run(self.adapter.golden, stim.transactions)
            hits, bin_violations = evaluate_coverage(self.adapter, stim.transactions, sw_responses)
            score = fitness_score(hits)
            mismatches = list(bin_violations)
            margin_responses = sw_responses

            if self.cfg.run_dut and self.dut_runner is not None and output_root is not None:
                out_dir = f"{output_root}/gen{gen:03d}/{stim.stimulus_id}"
                dut_mm, dut_responses = self.dut_runner(self.stim_to_dict(stim), out_dir)
                mismatches = dut_mm  # DUT result wins over the pure-model check
                mismatches.extend(
                    compare_responses(dut_responses, sw_responses, self.adapter.output_fields)
                )
                mismatches.extend(evaluate_assertions(self.adapter, stim.transactions, dut_responses))

        # logged even when there are no mismatches, in case it's useful later -
        # not used for fitness right now
        margins = evaluate_margins(self.adapter, stim.transactions, margin_responses)

        result = {"stimulus": stim, "score": score, "hits": hits, "mismatches": mismatches,
                  "margins": margins, "sw_responses": sw_responses, "dut_responses": dut_responses}

        info = self.archive.classify(result)
        result["fitness"] = compute_fitness(result, info)
        result["_archive_info"] = info

        if self.tracker is not None:
            self.tracker.record_evaluation(hits, mismatches)
        return result

    # evolution

    def _commit_generation(self, evaluated: List[Dict[str, Any]]) -> None:
        """Write this generation's results into the archive. Everyone was
        already classified in evaluate() against the same snapshot, so the
        order we commit them in only matters for same-niche ties."""
        elite_stimuli = [ni.elite["stimulus"] for ni in self.archive.niches.values() if ni.elite is not None]
        touched: Set[str] = set()
        for item in evaluated:
            info = item.pop("_archive_info")
            diversity = ga.diversity_score(self.schema, item["stimulus"], elite_stimuli) if elite_stimuli else 1.0
            touched |= self.archive.commit(item, info, diversity=diversity)
        self.archive.end_generation(touched)
        self.archive.cap_size()

    def next_population(self, evaluated: List[Dict[str, Any]], gen: int, mode: str) -> List[Stimulus]:
        """mode "combine": cross over pairs of bug-triggering stimuli (one per
        distinct bug signature) to build the whole next generation - no
        mutation, just crossover.

        mode "afl": one child per parent, run through stacked havoc mutation
        at afl_max_k instead of crossover. Fires once every no_bug_patience
        generations with nothing new found.

        If no bug has ever been found yet, both modes just breed off the
        current population instead."""
        size = self.cfg.population_size
        fit_pool = [ni.elite["stimulus"] for ni in self.archive.bug_niches if ni.elite is not None]
        if not fit_pool:
            fit_pool = [item["stimulus"] for item in evaluated]

        nextpop: List[Stimulus] = []

        if mode == "afl":
            i = 0
            while len(nextpop) < size:
                parent = self.rng.choice(fit_pool)
                child = ga.havoc_mutate(self.schema, parent, self.cfg.mutation_rate, self.rng,
                                        max_k=self.cfg.afl_max_k)
                child.stimulus_id = f"gen{gen:03d}_afl{i:03d}"
                nextpop.append(child)
                i += 1
            return nextpop[:size]

        # mode == "combine"
        i = 0
        while len(nextpop) < size:
            if len(fit_pool) >= 2:
                a, b = self.rng.sample(fit_pool, 2)
            else:
                a = b = fit_pool[0]
            child = ga.crossover(self.schema, a, b, f"gen{gen:03d}_x{i:03d}", self.rng)
            nextpop.append(child)
            i += 1
        return nextpop[:size]

    # main loop

    def run(self, output_root: Optional[str] = None) -> Dict[str, Any]:
        population = self.initial_population()
        best: Optional[Dict[str, Any]] = None
        best_gen = 0

        for gen in range(self.cfg.generations):
            evaluated = [self.evaluate(s, gen, output_root) for s in population]
            self._commit_generation(evaluated)

            bug_found = any(item["mismatches"] for item in evaluated)
            self.no_bug_streak = 0 if bug_found else self.no_bug_streak + 1

            # "best" = max coverage with zero mismatches, tracked separately
            # from the breeding fitness (which only cares if a bug was found)
            def _rank(it: Dict[str, Any]) -> tuple:
                return (0 if not it["mismatches"] else 1, -it["score"])
            candidate = min(evaluated, key=_rank)
            if best is None or _rank(candidate) < _rank(best):
                best, best_gen = candidate, gen

            missed = {b for b, hit in best["hits"].items() if not hit}
            diversity = ga.population_avg_diversity(self.schema, population)
            n_niches = len(self.archive.bug_niches)

            print(f" gen {gen:03d} [{self.mode}]: best={candidate['score']:.0f}/{len(self.adapter.all_bins)} "
                  f"mm={len(candidate['mismatches'])} niches={n_niches} "
                  f"missed={sorted(missed)} div={diversity:.3f} no_bug_streak={self.no_bug_streak}")

            self.log.append(GenerationRecord(
                gen, best["score"], best["fitness"], len(best["mismatches"]),
                sorted(missed), diversity, self.mode, n_niches))

            # termination: all bins hit, zero mismatches
            if best["score"] >= self.target_score and len(best["mismatches"]) == 0:
                print(f"\n TERMINATION: {int(best['score'])}/{len(self.adapter.all_bins)} bins, "
                      f"0 mismatches (gen {gen})")
                break

            if self.mode == "afl":
                # One AFL generation just ran; restart the combine-mode window
                # regardless of whether it found anything.
                self.no_bug_streak = 0
            next_mode = "afl" if self.no_bug_streak >= self.cfg.no_bug_patience else "combine"
            if next_mode == "afl":
                print(f"  [AFL] {self.cfg.no_bug_patience} generations without a new bug -> "
                      f"one havoc-mutation-only generation")

            population = self.next_population(evaluated, gen + 1, next_mode)
            self.mode = next_mode
        else:
            print(f"\n GENERATION LIMIT reached. best={best['score']:.0f}/"
                  f"{len(self.adapter.all_bins)}, {len(best['mismatches'])} mismatches, "
                  f"{len(self.archive.bug_niches)} bug niches found")

        return {"best": best, "best_generation": best_gen, "log": self.log, "archive": self.archive}
