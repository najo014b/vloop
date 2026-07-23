"""
Generic GA verification engine.

DUT-agnostic loop:  generate -> evaluate (golden + coverage + optional DUT) ->
score -> evolve -> detect stagnation -> escalate with targeted corner injection.

The engine depends only on a DUTAdapter and (optionally) a stimulus generator
and a DUT runner callback; it never imports a specific DUT or cocotb directly.
"""
from __future__ import annotations

import random
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, List, Optional, Protocol, Set

from . import ga
from .adapter import DUTAdapter, golden_run
from .ga import Stimulus
from .scoreboard import compare_responses, evaluate_assertions, evaluate_coverage, fitness_score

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
    stagnation_patience: int = 5              # generations w/o best improvement -> escalate
    escalation_slots: int = 0                 # 0 -> population_size // 3
    run_dut: bool = False


@dataclass
class GenerationRecord:
    generation: int
    best_score: float
    best_fitness: float
    best_mismatches: int
    missed_bins: List[str]
    diversity: float
    escalated: bool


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

    # -- stimulus serialization -----------------------------------------------

    def stim_to_dict(self, stim: Stimulus) -> Dict[str, Any]:
        
        return {
            "stimulus_id": stim.stimulus_id,
            "target_bins": sorted(stim.target_bins),
            "transactions": stim.transactions,
        }

    # -- population construction ----------------------------------------------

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

    # -- evaluation ------------------------------------------------------------

    def evaluate(self, stim: Stimulus, gen: int, output_root: Optional[str]) -> Dict[str, Any]:
        dut_responses: List[Dict[str, int]] = []

        if self.adapter.assertion_mode:
            # Golden-free: the DUT trace IS the observed behaviour. Coverage bins
            # and POST_ASSERTIONS (evaluated over that trace) are the only oracle,
            # so the DUT must actually be run.
            if not (self.cfg.run_dut and self.dut_runner is not None and output_root is not None):
                raise RuntimeError(
                    "golden-free (assertion) mode requires DUT execution "
                    "(dut-mode 'all'); there is no reference model to score against.")
            out_dir = f"{output_root}/gen{gen:03d}/{stim.stimulus_id}"
            _, dut_responses = self.dut_runner(self.stim_to_dict(stim), out_dir)
            hits, bin_violations = evaluate_coverage(self.adapter, stim.transactions, dut_responses)
            score = fitness_score(hits)
            # Trace-wide invariants are the oracle here (checked every cycle).
            mismatches = list(bin_violations)
            mismatches.extend(evaluate_assertions(self.adapter, stim.transactions, dut_responses))
            sw_responses = dut_responses  # recorded for provenance; no separate model run
        else:
            sw_responses = golden_run(self.adapter.golden, stim.transactions)
            hits, bin_violations = evaluate_coverage(self.adapter, stim.transactions, sw_responses)
            score = fitness_score(hits)
            mismatches = list(bin_violations)

            if self.cfg.run_dut and self.dut_runner is not None and output_root is not None:
                out_dir = f"{output_root}/gen{gen:03d}/{stim.stimulus_id}"
                dut_mm, dut_responses = self.dut_runner(self.stim_to_dict(stim), out_dir)
                mismatches = dut_mm  # DUT result supersedes pure-model checks when available
                mismatches.extend(
                    compare_responses(dut_responses, sw_responses, self.adapter.output_fields)
                )
                # Trace-wide invariants also apply when a golden is present.
                mismatches.extend(evaluate_assertions(self.adapter, stim.transactions, dut_responses))

        fitness = score - min(len(mismatches), len(self.adapter.all_bins)) * 0.25
        if self.tracker is not None:
            self.tracker.record_evaluation(hits, mismatches)
        return {"stimulus": stim, "score": score, "fitness": fitness,
                "hits": hits, "mismatches": mismatches, "sw_responses": sw_responses,
                "dut_responses": dut_responses}

    # -- evolution -------------------------------------------------------------

    def next_population(self, ranked: List[Dict[str, Any]], gen: int) -> List[Stimulus]:
        size = self.cfg.population_size
        elite_count = max(1, size // 4)
        elites = [item["stimulus"].clone(f"gen{gen:03d}_elite{i:03d}")
                  for i, item in enumerate(ranked[:elite_count])]
        nextpop = elites[:]

        candidates = ranked[: max(2, size // 2)]

        def aug(item):
            return item["fitness"] + 0.5 * ga.diversity_score(self.schema, item["stimulus"], elites)

        pool = [it["stimulus"] for it in sorted(candidates, key=aug, reverse=True)]
        if len(pool) < 2:
            pool = pool * 2

        max_attempts = size * 5
        attempts = ga_count = pat_count = 0
        while len(nextpop) < size:
            if attempts > max_attempts // 2:
                sid = f"gen{gen:03d}_pat{pat_count:02d}"
                nextpop.append(ga.pattern_stimulus(self.schema, self.n, sid, gen + pat_count, self.rng))
                pat_count += 1
                attempts = 0
                continue
            a, b = self.rng.sample(pool, 2)
            child = ga.mutate(self.schema,
                              ga.crossover(self.schema, a, b, f"gen{gen:03d}_ga{ga_count:03d}", self.rng),
                              self.cfg.mutation_rate, self.rng)
            mind = min(ga.hamming(self.schema, child, e) for e in nextpop)
            if mind >= 0.05 or attempts >= max_attempts:
                nextpop.append(child)
                ga_count += 1
                attempts = 0
            else:
                attempts += 1
        return nextpop[:size]

    def escalate(self, population: List[Stimulus], missed_bins: Set[str], gen: int) -> List[Stimulus]:
        """
        Stagnation escalation: replace the weakest slots with handcrafted corner
        stimuli aimed at the still-missed bins. Uses the LLM generator if present
        (bin-targeted), otherwise the local corner pattern library.
        """
        slots = self.cfg.escalation_slots or max(1, self.cfg.population_size // 3)
        injected: List[Stimulus] = []
        if self.generator is not None and missed_bins:
            try:
                injected = self.generator.generate_population(
                    slots, f"gen{gen:03d}_escal", focus_bins=missed_bins)
            except Exception as e:
                print(f"  [escalation] generator failed ({e}); using local corners")
        if not injected:
            injected = [ga.pattern_stimulus(self.schema, self.n, f"gen{gen:03d}_escal{i:02d}",
                                            gen + i, self.rng) for i in range(slots)]
        for i, stim in enumerate(injected[:slots]):
            population[-(i + 1)] = stim
        return population

    # -- main loop -------------------------------------------------------------

    def run(self, output_root: Optional[str] = None) -> Dict[str, Any]:
        population = self.initial_population()
        best: Optional[Dict[str, Any]] = None
        best_gen = 0

        for gen in range(self.cfg.generations):
            evaluated = [self.evaluate(s, gen, output_root) for s in population]
            ranked = sorted(evaluated, key=lambda it: it["fitness"], reverse=True)
            current = ranked[0]
            improved = best is None or current["fitness"] > best["fitness"]
            if improved:
                best, best_gen = current, gen

            missed = {b for b, hit in best["hits"].items() if not hit}
            diversity = ga.population_avg_diversity(self.schema, population)
            stagnant = (gen - best_gen) >= self.cfg.stagnation_patience

            print(f" gen {gen:03d}: best={current['score']:.0f}/{len(self.adapter.all_bins)} "
                  f"mm={len(current['mismatches'])} overall={best['score']:.0f} "
                  f"missed={sorted(missed)} div={diversity:.3f}"
                  f"{' STAGNANT' if stagnant else ''}")

            self.log.append(GenerationRecord(
                gen, best["score"], best["fitness"], len(best["mismatches"]),
                sorted(missed), diversity, stagnant))

            # termination: all bins hit, zero mismatches
            if best["score"] >= self.target_score and len(best["mismatches"]) == 0:
                print(f"\n TERMINATION: {int(best['score'])}/{len(self.adapter.all_bins)} bins, "
                      f"0 mismatches (gen {gen})")
                break

            population = self.next_population(ranked, gen + 1)

            # stagnation escalation (the targeted corner-injection mechanism)
            if stagnant and missed:
                print(f"  [ESCALATE] {gen - best_gen} gens without improvement -> "
                      f"inject corners for {sorted(missed)}")
                population = self.escalate(population, missed, gen + 1)
                best_gen = gen  # reset patience so we don't escalate every gen
        else:
            print(f"\n GENERATION LIMIT reached. best={best['score']:.0f}/"
                  f"{len(self.adapter.all_bins)}, {len(best['mismatches'])} mismatches")

        return {"best": best, "best_generation": best_gen, "log": self.log}
