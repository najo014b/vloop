"""
Single-arm runner for the strategy comparison experiment.

Reproduces the core generation loop but replaces ONLY the search step
with ``strategy.propose()``. Everything else is reused from
``verif/core`` unchanged, by driving GenericEngine as an evaluation
service:

    engine.seed_population(0, eligible)   LLM seeding at gen000
    engine.evaluate(stim, gen, out)       golden model + optional DUT,
                                          coverage, scoreboard, fitness,
                                          archive, BinSuccessTracker
    engine._commit_generation(evaluated)  archive/elite bookkeeping

No file under verif/core is modified; this script imports only.

The production CLI (verif/run_generic.py) is untouched and still runs the
engine's own loop.

ESCALATION SEMANTICS
--------------------
There is no force-debug mechanism in verif/core (grep for
force|debug|escalat finds only schema.py's reset pinning). What core
*does* have is the ``no_bug_patience`` switch from crossover breeding to
AFL havoc-mutation generations. This runner records that switch as the
escalation signal:

    escalated                 stimulus was produced during an AFL-havoc
                              generation (patience exhausted)
    detected_naturally        found a mismatch while NOT escalated
    detected_after_escalation found a mismatch while escalated

Reported under that name so no reader mistakes it for a force/debug mode
the codebase does not have.
"""

from __future__ import annotations

import argparse
import json
import os
import random
import sys
import time
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List

ROOT_DIR = Path(__file__).resolve().parents[1]
for _p in (ROOT_DIR / "verif", ROOT_DIR / "rtl_dir",
           ROOT_DIR / "software_model", ROOT_DIR / "testbench"):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

from core import load_adapter                        # noqa: E402
from core.adapter import DUTAdapter                  # noqa: E402
from core.archive import bug_signature               # noqa: E402
from core.engine import EngineConfig, GenericEngine  # noqa: E402
from core.ga import population_avg_diversity         # noqa: E402
from core.strategies import build as build_strategy  # noqa: E402
from bin_tracker import BinSuccessTracker            # noqa: E402

sys.path.insert(0, str(Path(__file__).resolve().parent))
from llm_instrument import instrument                # noqa: E402

CATEGORIES_PATH = (
    ROOT_DIR / "verif" / "core" / "strategies" / "bin_categories.json"
)

def load_bin_categories(all_bins: List[str]) -> Dict[str, str]:
    """{bin_id: basic|state_aware|corner_case} from bin_categories.json.

    Bins absent from the file (a different DUT) fall back to "basic"
    rather than raising, so the runner stays DUT-agnostic; analyze.py
    reports the fallback count so it is never silent.
    """

    try:
        raw = json.loads(CATEGORIES_PATH.read_text(encoding="utf-8"))
        table = raw.get("categories", {})
    except (OSError, ValueError):
        table = {}

    return {
        b: table.get(b, {}).get("category", "basic")
        for b in all_bins
    }

class Tee:
    """Mirror stdout into run.log (STEP 9 wants both)."""

    def __init__(self, path: Path) -> None:
        self.stream = open(path, "w", encoding="utf-8")
        self.stdout = sys.stdout

    def write(self, text: str) -> int:
        self.stdout.write(text)
        self.stream.write(text)
        self.stream.flush()
        return len(text)

    def flush(self) -> None:
        self.stdout.flush()
        self.stream.flush()

    def close(self) -> None:
        self.stream.close()

def seed_everything(seed: int) -> random.Random:
    """Seed python, numpy and (when present) pyswarms/pyvsc."""

    random.seed(seed)
    os.environ["PYTHONHASHSEED"] = str(seed)

    try:
        import numpy as np

        np.random.seed(seed)
    except ImportError:
        pass

    try:
        import vsc

        vsc.set_seed(seed)
    except Exception:
        pass

    return random.Random(seed)

#: Simulators that fold VHDL identifiers to lower case before elaboration.
_VHDL_SIMULATORS = {"ghdl", "nvc"}

def _vhdl_toplevel(name: str, simulator: str) -> str:
    """Lower-case a VHDL toplevel so cocotb can find its root handle.

    ghdl elaborates `entity SPC_FSM` as "spc_fsm", but cocotb looks the
    root handle up by the literal name and fails with "Can not find root
    handle". Mirrors run_generic.py; Verilog names are case-sensitive and
    are left alone.
    """

    return name.lower() if simulator in _VHDL_SIMULATORS else name

def wire_vhdl_golden(adapter: DUTAdapter, args, ap) -> None:
    """Swap the adapter's golden for the reference RTL.

    Mirrors run_generic.py's vhdl branch, including the two fixes that
    branch carries and baseline_common.py does not:

      * pick the golden top by DUT-interface match, not by file size - a
        multi-file golden dir would otherwise elaborate a leaf component
        (fifo_uart_golden/UART_TX.vhd) as if it were the top;
      * sample coverage-only fields the golden RTL exposes as ports but
        the DUT has no pin for (the fifo's `count`). Without this,
        B3/B4/B8/B9/B10 read None and can never fire - they would report
        as a search failure when they are structurally dead.

    Written here rather than imported because run_generic.py's copy is
    inline in main(); verif/core is not modified.
    """

    from core.adapter import referenced_response_fields
    from core.rtl_golden import RTLGoldenModel
    from rtl_parser import VHDLParser, VerilogParser, parse_rtl_dir

    golden_dir = Path(args.golden_rtl_dir).resolve()

    if not golden_dir.is_dir():
        ap.error(f"--golden-rtl-dir not found: {golden_dir}")

    wanted = set(adapter.schema.names) | set(adapter.output_fields)
    candidates = []

    for f in sorted(golden_dir.iterdir()):
        try:
            text = f.read_text(encoding="utf-8", errors="replace")
            if f.suffix.lower() in (".vhd", ".vhdl"):
                candidates.append(VHDLParser.parse_text(text))
            elif f.suffix.lower() in (".v", ".sv", ".svh"):
                candidates.append(VerilogParser.parse_text(text))
        except Exception:
            continue

    candidates = [c for c in candidates if c[1]]

    if not candidates:
        golden_name, golden_ports = parse_rtl_dir(
            golden_dir, prefer=args.golden_toplevel)
    elif args.golden_toplevel:
        match = [c for c in candidates
                 if c[0].lower() == args.golden_toplevel.lower()]
        golden_name, golden_ports = (
            match[0] if match
            else max(candidates, key=lambda c: len(wanted & set(c[1]))))
    else:
        golden_name, golden_ports = max(
            candidates, key=lambda c: len(wanted & set(c[1])))

    clock = args.golden_clock or next(
        (n for n, p in golden_ports.items() if p.is_clock), "")

    if not clock:
        ap.error(f"no clock signal found in {golden_dir}; pass --golden-clock")

    py_golden = adapter.golden
    initial = (py_golden.initial_response()
               if py_golden is not None
               and hasattr(py_golden, "initial_response") else None)

    output_fields = (list(py_golden.output_fields)
                     if py_golden is not None else list(adapter.output_fields))

    # The scoreboard may only compare the DUT's own pins.
    adapter._scoreboard_fields = list(output_fields)

    extras = sorted(
        {f for fields in referenced_response_fields(adapter).values()
         for f in fields}
        - set(output_fields) - {"cycle", "source"})

    for extra in extras:
        if extra in golden_ports and extra not in output_fields:
            output_fields.append(extra)
            print(f" [coverage] sampling golden-only field '{extra}' "
                  f"(no DUT pin; read by coverage bins)")

    sources = [str(p) for ext in ("*.vhd", "*.vhdl", "*.v", "*.sv")
               for p in sorted(golden_dir.glob(ext))]

    adapter.golden = RTLGoldenModel(
        root_dir=ROOT_DIR,
        rtl_sources=sources,
        toplevel=_vhdl_toplevel(
            args.golden_toplevel or golden_name, args.golden_simulator,
        ),
        clock_signal=clock,
        input_signal_map={n: n for n in adapter.schema.names},
        output_signal_map={n: n for n in output_fields},
        output_fields=output_fields,
        simulator=args.golden_simulator,
        initial_response=initial,
    )

    print(f" golden        : vhdl {golden_dir.name} "
          f"(top={args.golden_toplevel or golden_name})")

def make_dut_runner(adapter: DUTAdapter):
    """Thin adapter around the core cocotb runner (core left unchanged)."""

    from core.rtl_runner import run_rtl_stimulus

    def run_dut(stimulus: Dict[str, Any], output_dir: str):
        responses = run_rtl_stimulus(
            root_dir=ROOT_DIR,
            stimulus=stimulus,
            output_dir=output_dir,
            clock_signal=adapter.clock_signal,
            input_signal_map=adapter.input_signal_map,
            output_signal_map=adapter.output_signal_map,
            rtl_sources=adapter.rtl_sources,
            toplevel=_vhdl_toplevel(adapter.toplevel, adapter.simulator),
            cocotb_module=adapter.cocotb_module,
            simulator=adapter.simulator,
        )
        return [], responses

    return run_dut

def main() -> None:
    ap = argparse.ArgumentParser(
        description="Run one search strategy against the core evaluation loop.")
    ap.add_argument("--strategy", required=True,
                    choices=("random", "ga", "pso", "cdg"))
    ap.add_argument("--seed", type=int, default=0)
    # SEMANTICS MATCH verif/run_generic.py, deliberately. These two names
    # used to mean the opposite here (individuals per generation, and
    # number of generations), which meant the same command described two
    # different loops depending on which entry point you ran. They now
    # mean what the production CLI says they mean. The unambiguous
    # --cycles / --stimuli-per-cycle aliases below are preferred for new
    # scripts.
    ap.add_argument("--population-size", "--cycles", dest="population_size",
                    type=int, default=5,
                    help="Number of genXXX cycles the run executes, and the "
                         "number of LLM seed stimuli requested per cycle. "
                         "--population-size 6 gives gen000..gen005. How "
                         "many stimuli are EVALUATED per cycle comes from "
                         "--generations; how many bins one LLM call targets "
                         "is capped by --max-target-bins. Same meaning as "
                         "verif/run_generic.py. Alias: --cycles.")
    ap.add_argument("--generations", "--stimuli-per-cycle",
                    dest="generations", type=int, default=10,
                    help="Stimuli evaluated per cycle, named "
                         "gen<g>_000..gen<g>_<n-1>. --generations 8 "
                         "evaluates 8 stimuli in every cycle. The NUMBER of "
                         "cycles comes from --population-size. Same meaning "
                         "as verif/run_generic.py. Alias: "
                         "--stimuli-per-cycle.")
    ap.add_argument("--max-target-bins", type=int, default=4,
                    help="Hard cap on how many coverage bins a single LLM "
                         "call is pointed at, independent of the cycle "
                         "count. A prompt asked to chase a dozen bins at "
                         "once splits its attention and hits none of them "
                         "well. Matches run_generic.py's default of 4.")
    ap.add_argument("--completion-threshold", type=float, default=0.6,
                    help="Per-cycle REACHABILITY rate (hits / stimuli "
                         "evaluated this cycle) a targeted bin must EXCEED "
                         "to be retired and never targeted again, freeing "
                         "its slot for a fresh bin. A run ends early once "
                         "every bin has been retired. Default 0.6 - the "
                         "engine's own default, which is what every run "
                         "completed before this flag existed used.")
    ap.add_argument("--out", default=None,
                    help="Run directory. Default: output/experiments/adhoc/"
                         "<strategy>/seed_<k>/")
    ap.add_argument("--dut", default="duts/fifo")
    ap.add_argument("--dut-mode", choices=("off", "all"), default="off")
    ap.add_argument("--num-transactions", type=int, default=None,
                    help="Override the DUT's stimulus length (dut.json's "
                         "num_transactions) for this run. Sweeping it from "
                         "the command line keeps the runs reproducible and "
                         "concurrent-safe; editing dut.json between runs "
                         "does neither. NOTE: this changes the UNIT of the "
                         "budget - N stimuli of 100 transactions is 10x the "
                         "DUT time of N stimuli of 10 - so runs at different "
                         "lengths are only comparable per transaction "
                         "simulated, not per stimulus. It also changes which "
                         "bins are reachable AT ALL: a bin at 'count == "
                         "DEPTH' needs at least DEPTH+1 transactions, so too "
                         "short a stimulus caps coverage no matter how long "
                         "the search runs. Recorded in metrics.json as "
                         "num_transactions.")
    ap.add_argument("--use-llm", action="store_true",
                    help="LLM-seed generation 0 (core generator). Without it "
                         "gen000 comes from core's local pattern seeds.")
    ap.add_argument("--model", default=None)
    ap.add_argument("--mutation-rate", type=float, default=0.08)
    ap.add_argument("--no-bug-patience", type=int, default=5)
    ap.add_argument("--seed-mode", choices=("pattern", "random"),
                    default="pattern",
                    help="How generation 0 is seeded when there is no LLM. "
                         "'pattern' (default) uses core's deterministic "
                         "ga.pattern_stimulus, whose five structural modes "
                         "are keyed off CONTROL fields - a DUT with none "
                         "(e.g. fir) therefore gets population_size copies "
                         "of one stimulus, identical across seeds. 'random' "
                         "uses ga.random_stimulus instead: rng-driven, so "
                         "gen 0 is diverse and genuinely varies per --seed, "
                         "at the cost of the bin-targeting metadata "
                         "seed_population attaches.")
    ap.add_argument("--llm-every-gen", action="store_true",
                    help="Re-seed EVERY generation from the LLM, targeted at "
                         "the bins still uncovered, instead of seeding only "
                         "generation 0. This is what makes 'requests to "
                         "complete the coverage plan' a measurable quantity; "
                         "without it a run makes exactly one LLM call "
                         "whatever the budget.")
    ap.add_argument("--stop-on-full-coverage", action="store_true",
                    help="Stop as soon as every coverage bin has been hit. "
                         "NOTE: this breaks the equal-budget guarantee the "
                         "strategy comparison relies on, so arms become "
                         "comparable on 'stimuli to full coverage' but NOT "
                         "on anything measured per fixed budget. Recorded in "
                         "metrics.json as stopped_early.")
    ap.add_argument("--golden-format",
                    choices=("python", "vhdl"), default="python",
                    help="Oracle. 'python' uses the DUT package's in-process "
                         "GOLDEN; 'vhdl' simulates the reference RTL in "
                         "--golden-rtl-dir. These are NOT equivalent oracles "
                         "- see docs/strategy_comparison.md.")
    ap.add_argument("--golden-rtl-dir", default=None,
                    help="Golden reference RTL dir (required for vhdl).")
    ap.add_argument("--golden-toplevel", default=None)
    ap.add_argument("--golden-clock", default=None)
    ap.add_argument("--golden-simulator", default="ghdl")
    args = ap.parse_args()

    if args.golden_format == "vhdl" and not args.golden_rtl_dir:
        ap.error("--golden-format vhdl requires --golden-rtl-dir")

    # Credentials come from the environment, exactly as run_generic.py
    # sources them. Without this an --use-llm run silently falls back to
    # local pattern seeds and every model produces identical results.
    try:
        from dotenv import load_dotenv

        load_dotenv(ROOT_DIR / ".env")
    except ImportError:
        pass

    # ------------------------------------------------------------------
    # Loop shape, resolved once, in run_generic.py's vocabulary.
    #
    # Everything below reads `cycles` and `per_cycle`, never the raw
    # args, so the CLI naming and the loop can never drift apart again.
    # The metrics file still records these under the conventional names
    # (population_size = stimuli per generation, generations = number of
    # generations) so scripts/analyze.py and every completed run stay
    # comparable - the re-map is a CLI-boundary change only.
    # ------------------------------------------------------------------

    cycles = max(1, args.population_size)
    per_cycle = max(1, args.generations)

    rng = seed_everything(args.seed)

    adapter = load_adapter(str(ROOT_DIR / "verif" / args.dut)
                           if not Path(args.dut).is_dir() else args.dut)

    # Applied before anything reads it: the LLM generator bakes the count
    # into its prompt and output model, and build_strategy sizes its
    # genomes from it, both below.
    if args.num_transactions is not None:
        if args.num_transactions < 1:
            ap.error("--num-transactions must be >= 1")

        adapter.num_transactions = args.num_transactions

    if args.golden_format == "vhdl":
        wire_vhdl_golden(adapter, args, ap)

    run_dir = Path(args.out) if args.out else (
        ROOT_DIR / "output" / "experiments" / "adhoc"
        / args.strategy / f"seed_{args.seed}")
    run_dir.mkdir(parents=True, exist_ok=True)

    tee = Tee(run_dir / "run.log")
    sys.stdout = tee

    tracker = BinSuccessTracker(run_dir / "bin_success_rates.json")

    generator = None
    if args.use_llm:
        try:
            from core.generator import LLMStimulusGenerator

            generator = LLMStimulusGenerator(
                adapter, tracker=tracker, model_name=args.model,
                selector_batch_size=max(1, args.max_target_bins))
        except Exception as exc:
            print(f" [!] LLM generator unavailable ({exc}); local seeds.")

    llm_meter = instrument(generator)

    cfg = EngineConfig(
        # EngineConfig.population_size is the engine's own meaning - bins
        # targeted per cycle, hence LLM seeds requested - which is what
        # run_generic.py passes here too. Not the count of stimuli bred.
        population_size=args.population_size,
        generations=cycles,
        offspring_per_generation=per_cycle,
        mutation_rate=args.mutation_rate,
        seed=args.seed,
        run_dut=(args.dut_mode == "all"),
        no_bug_patience=args.no_bug_patience,
        live_log_path=str(run_dir / "live_events.jsonl"),
        # Both were previously left at their dataclass defaults, so
        # --max-target-bins was accepted on the command line and then
        # silently ignored. select_targets() and _settle_targets() read
        # them, so they have to arrive here to have any effect.
        max_target_bins=args.max_target_bins,
        completion_threshold=args.completion_threshold,
    )

    engine = GenericEngine(
        adapter, cfg,
        generator=generator,
        dut_runner=make_dut_runner(adapter) if args.dut_mode == "all" else None,
        tracker=tracker,
    )

    strategy = build_strategy(
        args.strategy,
        schema=adapter.schema,
        n_transactions=adapter.num_transactions,
        # The strategy proposes one cycle's worth of stimuli, so its
        # population is what a cycle evaluates - not the cycle count.
        population_size=per_cycle,
        mutation_rate=args.mutation_rate,
        seed=args.seed,
        bin_descriptions=adapter.bin_descriptions,
    )

    print(f" strategy      : {strategy.name}")
    print(f" dut           : {adapter.name}  bins={len(adapter.all_bins)}")
    # Same shape line run_generic.py prints, so neither entry point has
    # to be read through its flag names to know what it is about to do.
    print(f" loop shape    : {cycles} cycles x {per_cycle} evaluated "
          f"stimuli = {cycles * per_cycle} total, "
          f"{cycles if args.llm_every_gen else 1} LLM call rounds "
          f"(<={args.max_target_bins} bins targeted per call)")
    print(f" budget        : {cycles * per_cycle} stimuli"
          f" x {adapter.num_transactions} txns = "
          f"{cycles * per_cycle * adapter.num_transactions}"
          f" DUT cycles")
    print(f" run dir       : {run_dir.resolve()}")

    # ------------------------------------------------------------------
    # Generation loop
    # ------------------------------------------------------------------

    output_root = str(run_dir / "dut")
    all_bins = adapter.all_bins

    bin_category = load_bin_categories(all_bins)

    coverage: Dict[str, bool] = {b: False for b in all_bins}
    first_hit: Dict[str, Any] = {b: None for b in all_bins}

    coverage_curve: List[List[int]] = []
    per_stimulus: List[Dict[str, Any]] = []
    wall_clock: List[float] = []
    diversity: List[float] = []

    distinct_signatures: Dict[str, int] = {}

    # Cycle-INDEPENDENT defect classes: (failing_id, checker_type).
    #
    # core.archive.bug_signature buckets by cycle as well, so the same
    # defect seen at cycle 3 and cycle 40 counts twice and the signature
    # count saturates at the stimulus budget - every arm scored ~25/25 on
    # a 25-stimulus run, which cannot rank anything. Dropping the cycle
    # term collapses those to the handful of genuine defect classes
    # (6 for the fifo DUT), which does separate the arms.
    defect_classes: Dict[str, int] = {}
    mismatch_records = 0
    simulation_failures = 0

    executed = 0
    bugs_found = 0
    first_bug_at = None

    no_bug_streak = 0
    mode = "combine"

    from core import ga as _ga

    def seed_generation(gen: int, eligible: List[str]) -> List[Any]:
        """LLM seeds for one generation, padded to population_size.

        ``eligible`` is the engine's live target set - the bins that have
        not yet cleared ``completion_threshold`` - so a re-seed chases what
        is still outstanding rather than re-requesting the whole plan.
        """

        uncovered = (list(eligible)
                     or [b for b in all_bins if not coverage[b]]
                     or list(all_bins))

        # --seed-mode random bypasses seed_population entirely. Only the
        # local path is affected: with a generator the LLM still owns
        # seeding, so an LLM run is unchanged by this flag.
        if args.seed_mode == "random" and generator is None:
            return [
                _ga.random_stimulus(
                    adapter.schema, adapter.num_transactions,
                    f"gen{gen:03d}_{i:03d}_rnd", rng)
                for i in range(per_cycle)
            ]

        seeds = engine.seed_population(gen, uncovered)
        seeds = seeds[: per_cycle]

        while len(seeds) < per_cycle:
            seeds.append(_ga.random_stimulus(
                adapter.schema, adapter.num_transactions,
                f"gen{gen:03d}_{len(seeds):03d}", rng))

        return seeds

    population: List[Any] = []

    stopped_early = False
    stop_reason = "generation_limit"

    for gen in range(cycles):
        started = time.time()
        escalated = (mode == "afl")

        # 1. Target selection. select_targets() tops the set back up from
        #    (plan - completed - already targeted); bins that cleared
        #    completion_threshold were retired by _settle_targets below and
        #    are never targeted again. Empty means every bin completed.
        targets = engine.select_targets()

        if not targets:
            stopped_early = True
            stop_reason = "all_bins_completed"
            print(f" all {len(all_bins)} bins completed after {executed} "
                  f"stimuli; stopping early")
            break

        # 2. Seed generation 0 - and every generation under
        #    --llm-every-gen - against the live target set.
        if gen == 0 or args.llm_every_gen:
            population = seed_generation(gen, targets)

        # 3. Stamp this cycle's targets onto the population. evaluate()
        #    never reads target_bins, so this changes the record and the
        #    LLM prompt, never the fitness or the hits.
        for stim in population:
            stim.target_bins = set(targets)

        # 4. Evaluate the generation and retire every target that cleared
        #    the bar. run_cycle() is the engine's own per-cycle sequence -
        #    the same one verif/run_generic.py executes - so evaluation,
        #    commit and target settlement cannot drift between the two.
        evaluated, cycle_status = engine.run_cycle(
            gen, population, output_root)

        for item in evaluated:
            executed += 1
            mismatches = item["mismatches"]
            found = bool(mismatches)

            if found:
                bugs_found += 1
                if first_bug_at is None:
                    first_bug_at = executed

                for m in mismatches:
                    sig = bug_signature(m) if isinstance(m, dict) else str(m)
                    distinct_signatures.setdefault(sig, executed)

                    mismatch_records += 1

                    if isinstance(m, dict):
                        kind = m.get("type", "unknown")
                        # A simulator abort carries no field/bin, but it is
                        # a real finding: GHDL raises a bound-check failure
                        # when the injected fault drives a signal out of its
                        # declared range. Name it rather than bucketing it
                        # under "unknown", and count it separately so the
                        # analysis can report it apart from cycle-level
                        # output mismatches (an abort yields no responses,
                        # so that stimulus produces no mismatch records).
                        if kind == "dut_simulation_failure":
                            failing = "simulation_abort"
                            simulation_failures += 1
                        else:
                            failing = (m.get("assertion") or m.get("bin")
                                       or m.get("field") or "unknown")
                        cls = f"{failing}|{kind}"
                    else:
                        cls = str(m)

                    defect_classes.setdefault(cls, executed)

            for b, hit in item["hits"].items():
                if hit and not coverage.get(b):
                    coverage[b] = True
                    first_hit[b] = executed

            per_stimulus.append({
                "n": executed,
                "generation": gen,
                "stimulus_id": item["stimulus"].stimulus_id,
                "score": item["score"],
                "fitness": item["fitness"],
                "mismatches": len(mismatches),
                "escalated": escalated,
                "detected_naturally": found and not escalated,
                "detected_after_escalation": found and escalated,
            })

            coverage_curve.append([executed, sum(coverage.values())])

        bug_found_this_gen = any(item["mismatches"] for item in evaluated)
        no_bug_streak = 0 if bug_found_this_gen else no_bug_streak + 1

        if mode == "afl":
            no_bug_streak = 0

        mode = ("afl" if no_bug_streak >= cfg.no_bug_patience else "combine")

        wall_clock.append(time.time() - started)
        diversity.append(population_avg_diversity(adapter.schema, population))

        print(f" gen {gen:03d} [{'afl' if escalated else 'combine'}] "
              f"covered {sum(coverage.values())}/{len(all_bins)}  "
              f"bugs {bugs_found}  classes {len(defect_classes)}  "
              f"div {diversity[-1]:.3f}")

        # _settle_targets has already written its own genXXX_status.json to
        # this very path - the engine's status_dir is live_log_path.parent,
        # which is run_dir. Merge both payloads and write once, otherwise
        # this write silently destroys the targeting fields.
        status_record = dict(cycle_status)
        status_record.update({
            "generation": gen,
            "strategy": strategy.name,
            "mode": "afl" if escalated else "combine",
            "escalated": escalated,
            "stimuli_evaluated": len(evaluated),
            "stimuli_executed_total": executed,
            "covered_bins": sorted(b for b in all_bins if coverage[b]),
            "uncovered_bins": sorted(b for b in all_bins if not coverage[b]),
            "coverage_count": sum(coverage.values()),
            "bugs_found_total": bugs_found,
            "distinct_signatures_total": len(distinct_signatures),
            "diversity": diversity[-1],
            "wall_clock_s": wall_clock[-1],
        })

        (run_dir / f"gen{gen:03d}_status.json").write_text(
            json.dumps(status_record, indent=2), encoding="utf-8")

        if args.stop_on_full_coverage and all(coverage.values()):
            stopped_early = True
            stop_reason = "all_bins_covered"
            print(f" all {len(all_bins)} bins covered after {executed} "
                  f"stimuli; stopping early")
            break

        if gen + 1 >= cycles:
            break

        # Under --llm-every-gen the next cycle re-seeds at the top of the
        # loop instead, against that cycle's freshly selected targets.
        if not args.llm_every_gen:
            population = strategy.propose(
                population,
                [item["fitness"] for item in evaluated],
                dict(coverage),
                rng,
            )

        assert len(population) == per_cycle, (
            f"{strategy.name} returned {len(population)} stimuli; "
            f"every arm must propose exactly population_size="
            f"{per_cycle} so budgets stay equal")

    # Equal budget across arms - unless an early stop was explicitly
    # requested, in which case the run is deliberately shorter and the
    # invariant does not apply.
    expected = cycles * per_cycle

    if not stopped_early:
        assert executed == expected, (
            f"budget mismatch: executed {executed}, expected {expected}")

    # Count what the generator actually produced, from its own events.
    llm_seeds = 0
    backfills = 0

    for line in (run_dir / "live_events.jsonl").read_text(
            encoding="utf-8").splitlines():
        if not line.strip():
            continue
        try:
            event = json.loads(line)
        except ValueError:
            continue
        name = event.get("event")
        if name == "llm_stimulus_generated":
            llm_seeds += 1
        elif name == "local_backfill_generated":
            backfills += 1

    produced = llm_seeds + backfills

    validity = {
        "llm_stimuli_accepted": llm_seeds,
        "local_backfills": backfills,
        "valid_fraction": (
            round(llm_seeds / produced, 4) if produced else None),
    }

    metrics = {
        "strategy": strategy.name,
        "seed": args.seed,
        "dut": adapter.name,
        # LEGACY PAIR. Kept at their historical values so the 33 runs
        # completed before this note stay byte-comparable. Nothing computes
        # on them any more - analyze.py reads the unambiguous pair below -
        # so treat these two as archival, never as the source of truth.
        "population_size": cycles,
        "generations": per_cycle,
        # CANONICAL. These four are self-describing and cannot be misread.
        # The CLI's own vocabulary: --population-size is the LLM seed count
        # requested per cycle (the crossover parents) and also the number of
        # cycles; --generations is the offspring bred per cycle.
        "cycles": cycles,
        "stimuli_per_cycle": per_cycle,
        "llm_seeds_per_cycle": args.population_size,
        "offspring_per_cycle": per_cycle,
        "max_target_bins": args.max_target_bins,
        "cli_semantics": "run_generic",
        "stimuli_executed": executed,
        # Stimulus length, and the DUT time the run actually bought with
        # it. Two runs at different lengths spend wildly different numbers
        # of cycles for the same stimuli_executed, so a comparison across
        # lengths that does not divide by this is measuring the budget, not
        # the search. Overridable per run via --num-transactions.
        "num_transactions": adapter.num_transactions,
        "transactions_simulated": executed * adapter.num_transactions,
        "coverage_curve": coverage_curve,
        "first_hit": first_hit,
        "final_coverage_pct": round(
            100.0 * sum(coverage.values()) / len(all_bins), 2),
        "zero_hit_bins": [b for b in all_bins if not coverage[b]],
        "bin_category": bin_category,
        "bugs_found": bugs_found,
        # Cycle-bucketed, as core.archive computes it. Saturates at the
        # budget on a DUT that mismatches often; kept for traceability.
        "distinct_bug_signatures": len(distinct_signatures),
        "stimuli_to_each_distinct_bug": distinct_signatures,
        # Cycle-independent defect classes - the metric to rank arms on.
        "distinct_defect_classes": len(defect_classes),
        "stimuli_to_each_defect_class": defect_classes,
        "defect_class_names": sorted(defect_classes),
        # Raw mismatch records, not stimuli-that-mismatched.
        "mismatch_records": mismatch_records,
        # Simulator aborts (GHDL bound-check etc). Counted inside
        # defect_classes as `simulation_abort|dut_simulation_failure`
        # AND reported here, so the analysis can separate "the DUT
        # crashed" from "the DUT produced wrong values".
        "simulation_failures": simulation_failures,
        "first_bug_at": first_bug_at,
        "per_stimulus": per_stimulus,
        "wall_clock_per_generation": wall_clock,
        "diversity_per_generation": diversity,
        "escalation_semantics": "afl_havoc_switch (no force-debug mode in core)",
        # --- LLM usage -------------------------------------------------
        "llm_every_gen": args.llm_every_gen,
        "seed_mode": args.seed_mode,
        "stopped_early": stopped_early,
        "stop_reason": stop_reason,
        "completed_bins": sorted(engine.completed_bins),
        "stop_on_full_coverage": args.stop_on_full_coverage,
        "llm_model": args.model,
        # Generations that reached the generator (engine's own counter).
        "llm_generation_calls": getattr(engine, "llm_calls", 0),
        # Actual API round trips, retries included. Not the same number.
        "llm_usage": (llm_meter.stats.as_dict() if llm_meter else None),
        # Stimulus validity: how much of what the model returned was
        # usable. A model whose output the validator rejects is silently
        # padded with local patterns, so without this it looks identical
        # to one that works.
        "llm_validity": validity,
        "stimuli_to_full_coverage": (
            executed if all(coverage.values()) else None),
        "golden_format": args.golden_format,
        "dut_mode": args.dut_mode,
        "strategy_backend": getattr(strategy, "backend", None),
        "generated_at": datetime.now().isoformat(timespec="seconds"),
    }

    path = run_dir / "metrics.json"
    path.write_text(json.dumps(metrics, indent=2, default=str), encoding="utf-8")
    if llm_meter is not None:
        llm_meter.write(run_dir / "llm_usage.json")
        llm_meter.restore()
        print(f" llm requests  : {llm_meter.stats.requests} "
              f"({llm_meter.stats.failures} failed), "
              f"tokens={llm_meter.stats.total_tokens}")

    tracker.save()

    print(f"\n wrote {path.resolve()}")

if __name__ == "__main__":
    main()
