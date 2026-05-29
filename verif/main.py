"""
main.py - Generate FIFO stimulus with pydantic_ai and run the software model
Demonstrates: coverplan -> LLM prompt -> stimulus -> software model -> coverage report
"""
import argparse
import os
import random
import json
import subprocess
import sys
import shutil
from datetime import datetime
from pathlib import Path

from dotenv import load_dotenv

ROOT_DIR = Path(__file__).resolve().parents[1]
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))
load_dotenv(ROOT_DIR / ".env")

from targeter import PartialBinTargeter
from software_model.software_model import FIFOSoftwareModel
from rtl_dir.coverplan import evaluate_coverage_with_assertions, fitness_score
from scoreboard import run_scoreboard, print_report
from models import FIFOStimulus, FIFOTransaction


ROOT_OUTPUT_FILES = (
    "stim_001.json",
    "sw_responses.json",
    "dut_responses.json",
    "coverage_hits.json",
    "stim_001_sv.txt",
)


def prepare_run_output_dir(output_dir: Path, run_name: str | None = None) -> Path:
    output_dir.mkdir(exist_ok=True)

    archive_root = output_dir / "archive"
    old_files = [output_dir / name for name in ROOT_OUTPUT_FILES if (output_dir / name).exists()]
    if old_files:
        archive_dir = archive_root / datetime.now().strftime("%Y%m%d_%H%M%S")
        archive_dir.mkdir(parents=True, exist_ok=True)
        for old_file in old_files:
            shutil.move(str(old_file), str(archive_dir / old_file.name))
        print(f" Archived previous root outputs to {archive_dir}")

    runs_root = output_dir / "runs"
    runs_root.mkdir(exist_ok=True)
    base_name = run_name or datetime.now().strftime("run_%Y%m%d_%H%M%S")
    run_dir = runs_root / base_name
    suffix = 1
    while run_dir.exists():
        run_dir = runs_root / f"{base_name}_{suffix:02d}"
        suffix += 1
    run_dir.mkdir(parents=True)

    (output_dir / "latest_run.txt").write_text(str(run_dir), encoding="utf-8")
    return run_dir


def clone_stimulus(stimulus: FIFOStimulus, stimulus_id: str) -> FIFOStimulus:
    return FIFOStimulus(
        stimulus_id=stimulus_id,
        target_bins=set(stimulus.target_bins),
        transactions=[txn.model_copy() for txn in stimulus.transactions],
    )


def _subprocess_path_env() -> str:
    path_parts = [os.environ.get("PATH", "")]
    local_app_data = os.environ.get("LOCALAPPDATA")
    if local_app_data:
        path_parts.extend(
            [
                str(Path(local_app_data) / "Microsoft" / "WinGet" / "Packages" / "ghdl.ghdl.ucrt64.mcode_Microsoft.Winget.Source_8wekyb3d8bbwe" / "bin"),
                str(Path(local_app_data) / "Microsoft" / "WinGet" / "Packages" / "ezwinports.make_Microsoft.Winget.Source_8wekyb3d8bbwe" / "bin"),
            ]
        )
    return os.pathsep.join(path_parts)


def run_dut_for_stimulus(stimulus: FIFOStimulus, dut_output_dir: Path) -> tuple[list, list, Path]:
    dut_output_dir.mkdir(parents=True, exist_ok=True)
    stimulus_path = (dut_output_dir / "candidate_stimulus.json").resolve()
    stimulus_path.write_text(stimulus.model_dump_json(indent=2), encoding="utf-8")

    env = os.environ.copy()
    env["PATH"] = _subprocess_path_env()
    env["STIMULUS_JSON"] = str(stimulus_path)
    env["COCOTB_OUTPUT_DIR"] = str(dut_output_dir.resolve())

    completed = subprocess.run(
        [sys.executable, "-m", "pytest", "testbench/test_fifo_runner.py", "-q"],
        cwd=ROOT_DIR,
        env=env,
        capture_output=True,
        text=True,
    )

    (dut_output_dir / "pytest_stdout.txt").write_text(completed.stdout, encoding="utf-8")
    (dut_output_dir / "pytest_stderr.txt").write_text(completed.stderr, encoding="utf-8")

    mismatches_path = dut_output_dir / "mismatches.json"
    dut_responses_path = dut_output_dir / "dut_responses.json"
    if not mismatches_path.exists():
        raise RuntimeError(
            f"Cocotb did not produce mismatches.json for {stimulus.stimulus_id}. "
            f"pytest exit code={completed.returncode}. See {dut_output_dir}."
        )

    mismatches = json.loads(mismatches_path.read_text(encoding="utf-8"))
    dut_responses = []
    if dut_responses_path.exists():
        dut_responses = json.loads(dut_responses_path.read_text(encoding="utf-8"))

    return mismatches, dut_responses, dut_output_dir


def evaluate_stimulus(
    stimulus: FIFOStimulus,
    model: FIFOSoftwareModel,
    dut_output_dir: Path | None = None,
):
    sw_responses = model.run(stimulus)
    hits, bin_violations = evaluate_coverage_with_assertions(stimulus, sw_responses)
    score = fitness_score(hits)
    mismatches = run_scoreboard(stimulus, sw_responses, depth=model.depth)
    mismatches.extend(bin_violations)
    dut_responses = []

    if dut_output_dir is not None:
        mismatches, dut_responses, dut_output_dir = run_dut_for_stimulus(stimulus, dut_output_dir)

    fitness = score - min(len(mismatches), 12) * 0.25
    return score, fitness, hits, mismatches, sw_responses, dut_responses, dut_output_dir


def crossover(parent_a: FIFOStimulus, parent_b: FIFOStimulus, stimulus_id: str) -> FIFOStimulus:
    point = random.randint(1, len(parent_a.transactions) - 2)
    txns = [
        *(txn.model_copy() for txn in parent_a.transactions[:point]),
        *(txn.model_copy() for txn in parent_b.transactions[point:]),
    ]

    normalized = []
    for cycle, txn in enumerate(txns):
        normalized.append(
            FIFOTransaction(
                cycle=cycle,
                syn_reset=1 if cycle == 0 else int(txn.syn_reset),
                wr_en=int(txn.wr_en),
                rd_en=int(txn.rd_en),
                wr_data=int(txn.wr_data) & 0xFFFF,
            )
        )

    return FIFOStimulus(
        stimulus_id=stimulus_id,
        target_bins=set(parent_a.target_bins) | set(parent_b.target_bins),
        transactions=normalized,
    )


# Coverage-guided data corners  - no pure random data anywhere in mutation
_DATA_CORNERS = (
    0x0000,  # all-zeros         (covers B11)
    0x00FF,  # byte-fill low     (covers B12)
    0xFF00,  # byte-fill high
    0xFFFF,  # all-ones
    0x5555,  # alternating bits
    0xAAAA,  # alternating bits (inv)
    0x0F0F,  # nibble low
    0xF0F0,  # nibble high
)


def _apply_burst(txns: list, start: int, length: int, wr_en: int, rd_en: int) -> None:
    """Set wr_en/rd_en on a contiguous window (skip cycle 0 which holds reset)."""
    for i in range(max(1, start), min(len(txns), start + length)):
        txns[i].wr_en = wr_en
        txns[i].rd_en = rd_en


def mutate(stimulus: FIFOStimulus, mutation_rate: float) -> FIFOStimulus:
    from rtl_dir.coverplan import DEPTH

    mutated = clone_stimulus(stimulus, stimulus.stimulus_id)
    txns = mutated.transactions

    # Aggressive structural operators (applied once per mutate call when triggered)
    aggressive_roll = random.random()
    if aggressive_roll < mutation_rate * 3:
        op = random.choice(("burst_write", "burst_read", "boundary_dance",
                            "overflow_probe", "underflow_probe", "reset_mid"))
        n = len(txns)
        mid = n // 2

        if op == "burst_write":
            # Fill FIFO: write DEPTH+2 times from a random start
            start = random.randint(1, max(1, n - DEPTH - 4))
            _apply_burst(txns, start, DEPTH + 2, wr_en=1, rd_en=0)

        elif op == "burst_read":
            # Drain FIFO: read DEPTH+2 times from the middle
            start = random.randint(mid - 5, mid)
            _apply_burst(txns, max(1, start), DEPTH + 2, wr_en=0, rd_en=1)

        elif op == "boundary_dance":
            # Fill to DEPTH-1, then one more write (triggers B3/B6), then read back
            start = random.randint(1, max(1, n - DEPTH - 6))
            _apply_burst(txns, start, DEPTH - 1, wr_en=1, rd_en=0)
            edge = min(n - 1, start + DEPTH - 1)
            txns[edge].wr_en = 1
            txns[edge].rd_en = 0
            _apply_burst(txns, edge + 1, 4, wr_en=0, rd_en=1)

        elif op == "overflow_probe":
            # Write DEPTH cycles then keep writing (stresses overflow blocking)
            start = random.randint(1, max(1, n - DEPTH - 8))
            _apply_burst(txns, start, DEPTH + 4, wr_en=1, rd_en=0)

        elif op == "underflow_probe":
            # Read from empty repeatedly (stresses underflow blocking)
            start = random.randint(1, 5)
            _apply_burst(txns, start, 6, wr_en=0, rd_en=1)

        elif op == "reset_mid":
            # Assert syn_reset in the middle of a busy sequence
            reset_cycle = random.randint(mid - 5, mid + 5)
            if 1 <= reset_cycle < n:
                txns[reset_cycle].syn_reset = 1
                txns[reset_cycle].wr_en = 0
                txns[reset_cycle].rd_en = 0

    # Per-transaction bit-flip mutations (original operators)
    for txn in txns[1:]:
        if random.random() >= mutation_rate:
            continue
        if txn.syn_reset == 1:
            continue

        choice = random.choice(("wr_en", "rd_en", "idle", "data", "simultaneous"))
        if choice == "wr_en":
            txn.wr_en = 1 - int(txn.wr_en)
        elif choice == "rd_en":
            txn.rd_en = 1 - int(txn.rd_en)
        elif choice == "idle":
            txn.wr_en = 0
            txn.rd_en = 0
        elif choice == "simultaneous":
            txn.wr_en = 1
            txn.rd_en = 1
        else:
            txn.wr_data = random.choice(_DATA_CORNERS)

    txns[0].syn_reset = 1
    return mutated


def hamming_distance(stim_a: FIFOStimulus, stim_b: FIFOStimulus) -> float:
    n = min(len(stim_a.transactions), len(stim_b.transactions))
    if n == 0:
        return 0.0
    diffs = sum(
        1 for a, b in zip(stim_a.transactions[:n], stim_b.transactions[:n])
        if a.wr_en != b.wr_en or a.rd_en != b.rd_en
    )
    return diffs / n


def diversity_score(stimulus: FIFOStimulus, others: list) -> float:
    if not others:
        return 1.0
    return sum(hamming_distance(stimulus, other) for other in others) / len(others)


def population_avg_diversity(population: list) -> float:
    """Calculate average Hamming distance across entire population."""
    if len(population) <= 1:
        return 1.0
    total_dist = 0.0
    count = 0
    for i in range(len(population)):
        for j in range(i + 1, len(population)):
            total_dist += hamming_distance(population[i], population[j])
            count += 1
    return total_dist / count if count > 0 else 1.0


# Predefined structural patterns for local diversity fallback  - no LLM call needed
_PATTERNS = ("fill_drain", "alternating", "boundary_stress",
             "empty_stress", "simultaneous_rw", "reset_mid", "corner_data")


def _generate_pattern_stimulus(stimulus_id: str, pattern_idx: int) -> FIFOStimulus:
    """
    Generate a structurally diverse FIFOStimulus locally using a predefined pattern.
    Used when GA crossover produces near-duplicate children (diversity stall).
    No API call, no quota cost, instant.
    """
    from rtl_dir.coverplan import DEPTH

    pattern = _PATTERNS[pattern_idx % len(_PATTERNS)]
    txns = [FIFOTransaction(cycle=0, syn_reset=1, wr_en=0, rd_en=0, wr_data=0)]
    state = 0  # shadow FIFO count

    for cycle in range(1, 50):
        syn_reset = 0
        wr_en = 0
        rd_en = 0
        wr_data = _DATA_CORNERS[cycle % len(_DATA_CORNERS)]

        if pattern == "fill_drain":
            # Cycles 1-DEPTH: fill; rest: drain
            if cycle <= DEPTH:
                wr_en = 1
            else:
                rd_en = 1 if state > 0 else 0

        elif pattern == "alternating":
            # Write 2 cycles, read 1  - steady-state with slight accumulation
            if cycle % 3 != 0:
                wr_en = 1
            else:
                rd_en = 1 if state > 0 else 0

        elif pattern == "boundary_stress":
            # Fill to DEPTH-1, probe overflow, then drain 2, repeat
            if state < DEPTH - 1:
                wr_en = 1
            elif cycle % 4 < 2:
                wr_en = 1  # overflow attempt (B6)
            else:
                rd_en = 1

        elif pattern == "empty_stress":
            # Read 5 cycles from empty (B7), then burst-write, then drain
            if cycle <= 5:
                rd_en = 1  # underflow attempts
            elif cycle <= 5 + DEPTH:
                wr_en = 1
            else:
                rd_en = 1 if state > 0 else 0

        elif pattern == "simultaneous_rw":
            # Only do simultaneous rw when state > 1:
            # - avoids B4 conflict (rd when count==1 expects empty after, but write prevents it)
            # - count stays stable so B5 post-assertion passes
            if 1 < state < DEPTH:
                wr_en, rd_en = 1, 1
            elif state <= 1:
                wr_en = 1  # write only (build up count before simultaneous phase)
            else:
                rd_en = 1  # read only when full

        elif pattern == "reset_mid":
            # Fill to half, hard reset at cycle 20, fill again
            if cycle == 20:
                syn_reset = 1
            elif cycle < 20 and state < DEPTH // 2:
                wr_en = 1
            elif cycle > 20 and state < DEPTH // 2:
                wr_en = 1
            else:
                rd_en = 1 if state > 0 else 0

        elif pattern == "corner_data":
            # Alternate 0x0000 / 0x00FF writes with reads (B11, B12)
            if cycle % 2 == 0 and state < DEPTH:
                wr_en, wr_data = 1, 0x0000 if (cycle // 2) % 2 == 0 else 0x00FF
            else:
                rd_en = 1 if state > 0 else 0

        # Guarantee corner values appear early regardless of pattern
        if cycle == 3:
            wr_en, rd_en, wr_data = 1, 0, 0x0000
        if cycle == 4:
            wr_en, rd_en, wr_data = 1, 0, 0x00FF

        txns.append(FIFOTransaction(
            cycle=cycle, syn_reset=syn_reset,
            wr_en=wr_en, rd_en=rd_en, wr_data=wr_data,
        ))

        if syn_reset:
            state = 0
        else:
            if wr_en and state < DEPTH:
                state += 1
            if rd_en and state > 0:
                state -= 1

    return FIFOStimulus(
        stimulus_id=stimulus_id,
        target_bins=set(),
        transactions=txns,
    )


def make_next_population(ranked, population_size: int, generation: int, mutation_rate: float):
    elite_count = max(1, population_size // 4)
    elites = [clone_stimulus(item["stimulus"], f"gen{generation:03d}_elite{i:03d}") for i, item in enumerate(ranked[:elite_count])]
    next_population = elites[:]

    # Diversity-augmented parent selection
    elite_stims = list(next_population)
    parent_candidates = ranked[: max(2, population_size // 2)]

    def aug_fitness(item):
        return item["fitness"] + 0.5 * diversity_score(item["stimulus"], elite_stims)

    parent_pool = [item["stimulus"] for item in sorted(parent_candidates, key=aug_fitness, reverse=True)]

    max_attempts = population_size * 5
    attempts = 0
    ga_count = 0
    pattern_count = 0

    while len(next_population) < population_size:
        # Diversity stalled: inject a local pattern stimulus (no LLM, no quota cost)
        if attempts > max_attempts // 2:
            sid = f"gen{generation:03d}_pat{pattern_count:02d}"
            pat_stim = _generate_pattern_stimulus(sid, generation + pattern_count)
            next_population.append(pat_stim)
            pattern_count += 1
            attempts = 0
            continue

        # Primary: diversity-preserved GA crossover + corner-value mutation
        parent_a, parent_b = random.sample(parent_pool, 2)
        child_id = f"gen{generation:03d}_ga{ga_count:03d}"
        child = mutate(crossover(parent_a, parent_b, child_id), mutation_rate)
        min_dist = min(hamming_distance(child, existing) for existing in next_population)
        if min_dist >= 0.05 or attempts >= max_attempts:
            next_population.append(child)
            ga_count += 1
            attempts = 0
        else:
            attempts += 1

    print(f"    Next pop: {elite_count} elites + {ga_count} GA + {pattern_count} local-pattern = {len(next_population)}")
    return next_population[:population_size]



def main():
    parser = argparse.ArgumentParser(description="Generate FIFO stimulus with pydantic_ai.")
    parser.add_argument(
        "--model",
        default=None,
        help="pydantic_ai model name, for example google:gemini-2.5-flash. Overrides PYDANTIC_AI_MODEL.",
    )
    parser.add_argument("--population-size", type=int, default=50, help="Number of stimuli per generation (50 recommended).")
    parser.add_argument("--generations", type=int, default=10000, help="Maximum GA generations (will terminate early if coverage goal met).")
    parser.add_argument("--target-score", type=float, default=12.0, help="Stop when best fitness reaches this score.")
    parser.add_argument("--diversity-threshold", type=float, default=0.08, help="Trigger LLM if population diversity drops below this.")
    parser.add_argument("--llm-batch-size", type=int, default=10,
                        help="Stimuli per LLM batch call (default 10 -> 5 calls for N=50).")
    parser.add_argument("--min-hits", type=int, default=3,
                        help="Min clean hits per bin to declare 100%% functional coverage.")
    parser.add_argument("--mutation-rate", type=float, default=0.08, help="Per-transaction mutation probability.")
    parser.add_argument("--seed", type=int, default=1, help="Random seed for GA crossover and mutation.")
    parser.add_argument("--run-name", default=None, help="Optional output/runs folder name for this run.")
    parser.add_argument("--fifo-depth", type=int, default=32, help="FIFO depth used by the software model.")
    parser.add_argument(
        "--dut-mode",
        choices=("all", "off"),
        default="all",
        help="Run every population member through the VHDL DUT with cocotb, or disable DUT execution.",
    )
    parser.add_argument(
        "--no-llm-feedback",
        action="store_true",
        default=False,
        help=(
            "Skip LLM feedback after each generation. "
            "Total API cost = initial population calls only."
        ),
    )
    parser.add_argument(
        "--local-only",
        action="store_true",
        default=False,
        help=(
            "Zero API calls. Initial population built from 7 local structural patterns "
            "(fill_drain, boundary_stress, empty_stress, etc.). "
            "Use when quota is exhausted or to test GA/DUT pipeline offline."
        ),
    )
    args = parser.parse_args()
    if args.local_only:
        args.no_llm_feedback = True  # local-only implies no LLM anywhere
    if args.population_size < 2:
        parser.error("--population-size must be at least 2 for crossover")
    random.seed(args.seed)

    print("=" * 60)
    print(" FIFO LLM + GA Verification - pydantic_ai Mode")
    print("=" * 60)

    # Step 1: Read coverplan, show LLM prompt
    targeter = PartialBinTargeter("output/fifo_coverplan.json", model_name=args.model)
    print(f" Model: {targeter.model_name}")

    output_dir = Path("output")
    run_dir = prepare_run_output_dir(output_dir, args.run_name)
    print(f" Output run directory: {run_dir}")

    # Step 1: Show initial LLM prompt (active bins at run start)
    print("\n[1] Initial LLM Prompt:\n")
    _init_active = targeter.tracker.active_bins(targeter.all_bins)
    _init_focus  = set(targeter.selector.select(_init_active))
    print(targeter.llm_prompt(active_bins=_init_active, focus_bins=_init_focus))

    # Step 2: Generate initial population
    if args.local_only:
        print(f"\n[2] Generating initial population N={args.population_size} "
              f"(LOCAL patterns only  - 0 API calls)")
        population = [
            _generate_pattern_stimulus(f"gen000_pat{i:03d}", i)
            for i in range(args.population_size)
        ]
        print(f"    Initial population ready: {len(population)} stimuli (no API calls used)")
    else:
        n_batches = -(-args.population_size // args.llm_batch_size)
        print(f"\n[2] Generating initial population N={args.population_size} "
              f"({n_batches} LLM calls x {args.llm_batch_size} stimuli each)")
        population = targeter.generate_population(
            args.population_size,
            stimulus_id_prefix="gen000_llm",
            batch_size=args.llm_batch_size,
        )
        feedback_calls_per_gen = 0 if args.no_llm_feedback else -(-(args.population_size // 3) // args.llm_batch_size)
        print(f"    Initial population ready: {len(population)} stimuli")
        print(f"    API calls used: {n_batches} (initial)")
        print(f"    API calls per generation: {feedback_calls_per_gen} "
              f"({'LLM feedback disabled' if args.no_llm_feedback else 'LLM feedback enabled'})")

    # Step 3: GA loop - execute SW and DUT, collect coverage/errors, score, evolve, feedback missed bins
    model = FIFOSoftwareModel(depth=args.fifo_depth, width=16)
    best = None
    best_responses = []
    best_dut_responses = []
    best_generation = 0
    generation_log = []

    for generation in range(args.generations):
        evaluated = []
        for stim in population:
            dut_output_dir = None
            if args.dut_mode == "all":
                dut_output_dir = run_dir / "dut" / f"gen{generation:03d}" / stim.stimulus_id

            score, fitness, hits, mismatches, sw_responses, dut_responses, dut_result_dir = evaluate_stimulus(
                stim,
                model,
                dut_output_dir=dut_output_dir,
            )
            targeter.record_evaluation(hits, mismatches)
            evaluated.append(
                {
                    "stimulus": stim,
                    "score": score,
                    "fitness": fitness,
                    "hits": hits,
                    "mismatches": mismatches,
                    "responses": sw_responses,
                    "dut_responses": dut_responses,
                    "dut_result_dir": str(dut_result_dir) if dut_result_dir else None,
                }
            )

        ranked = sorted(evaluated, key=lambda item: item["fitness"], reverse=True)
        current_best = ranked[0]
        if best is None or current_best["fitness"] > best["fitness"]:
            best = current_best
            best_responses = current_best["responses"]
            best_dut_responses = current_best["dut_responses"]
            best_generation = generation

        missed_bins = {bin_id for bin_id, hit in best["hits"].items() if not hit}
        active_bins = targeter.tracker.active_bins(targeter.all_bins)
        skipped_bins = [b for b in targeter.all_bins if b not in active_bins]
        generation_log.append(
            {
                "generation": generation,
                "current_best_stimulus": current_best["stimulus"].stimulus_id,
                "current_best_score": current_best["score"],
                "current_best_fitness": current_best["fitness"],
                "current_best_mismatches": len(current_best["mismatches"]),
                "overall_best_stimulus": best["stimulus"].stimulus_id,
                "overall_best_score": best["score"],
                "overall_best_fitness": best["fitness"],
                "overall_best_mismatches": len(best["mismatches"]),
                "missed_bins": sorted(missed_bins),
                "active_bins": sorted(active_bins),
                "skipped_bins": sorted(skipped_bins),
                "bin_success_rates": {
                    b: round(targeter.tracker.success_rate(b), 3)
                    for b in targeter.all_bins
                },
                "population": [
                    {
                        "stimulus_id": item["stimulus"].stimulus_id,
                        "score": item["score"],
                        "fitness": item["fitness"],
                        "mismatches": len(item["mismatches"]),
                        "dut_result_dir": item["dut_result_dir"],
                    }
                    for item in ranked
                ],
            }
        )
        print(
            f" Generation {generation:03d}: "
            f"best={current_best['score']:.0f}/12 dut_mismatches={len(current_best['mismatches'])} "
            f"overall={best['score']:.0f}/12 overall_dut_mismatches={len(best['mismatches'])} "
            f"missed={sorted(missed_bins)} "
            f"active={len(active_bins)}/skip={len(skipped_bins)} "
            f"pop_size={len(population)}"
        )

        # PRIMARY TERMINATION: all 12 bins hit with zero violations
        if best["score"] >= args.target_score and len(best["mismatches"]) == 0:
            cov = targeter.tracker.coverage_summary(targeter.all_bins, min_hits=args.min_hits)
            print("\n" + "=" * 60)
            print(" TERMINATION: Coverage Goal Satisfied")
            print("=" * 60)
            print(f"   All {int(best['score'])}/12 bins HIT, zero DUT mismatches")
            print(f"   Generation: {generation}")
            print(f"   Functional coverage: {cov['fully_covered']}/{cov['total_bins']} bins "
                  f"fully verified (>={args.min_hits} clean hits each)")
            print("=" * 60 + "\n")
            break

        # Diversity check  - LLM fallback is always enabled inside make_next_population
        pop_diversity = population_avg_diversity(population)
        hardest = sorted(
            [(b, targeter.tracker.success_rate(b)) for b in active_bins],
            key=lambda x: x[1],
        )
        diversity_flag = "LOW" if pop_diversity < args.diversity_threshold else "OK"
        print(f"  [Diversity={pop_diversity:.4f} {diversity_flag}] hardest bins: "
              + " ".join(f"{b}:{r:.0%}" for b, r in hardest[:4]))

        population = make_next_population(
            ranked, args.population_size, generation + 1, args.mutation_rate,
        )

        if missed_bins and not args.no_llm_feedback:
            llm_slots = max(1, args.population_size // 3)
            print(f"  [LLM Feedback] {llm_slots} slots -> {sorted(missed_bins)}")
            new_stims = targeter.generate_population(
                llm_slots,
                stimulus_id_prefix=f"gen{generation + 1:03d}_feedback",
                focus_bins=missed_bins,
                batch_size=min(llm_slots, args.llm_batch_size),
            )
            for i, stim in enumerate(new_stims):
                population[-(i + 1)] = stim
        elif missed_bins and args.no_llm_feedback:
            print(f"  [LLM Feedback SKIPPED] GA-only mode  - missed bins: {sorted(missed_bins)}")
        
        # Show active bins for next iteration
        print(f"  [Active Bins for Next Generation] {len(active_bins)} bins still below 60% clean-hit threshold:")
        for b, rate in sorted([(b, targeter.tracker.success_rate(b)) for b in active_bins], key=lambda x: x[1]):
            print(f"     {b}: {rate:.1%}")
    else:
        print("\n" + "="*60)
        print(" [!] TERMINATION: Generation Limit Reached (Fallback)")
        print("="*60)
        print(f" Maximum {args.generations} generations executed")
        print(f" Best achieved: {best['score']:.0f}/12 bins, {len(best['mismatches'])} DUT mismatches")
        print(f" Coverage Goal: All 12 bins + Zero mismatches NOT YET SATISFIED")
        print(f"\n  To continue searching:")
        print(f"  * Increase --generations (higher limit)")
        print(f"  * Lower --diversity-threshold (trigger LLM earlier when GA converges)")
        print(f"  * Increase --population-size (more diverse initial population)")
        print("="*60 + "\n")

    stim = clone_stimulus(best["stimulus"], "stim_001")
    hits = best["hits"]
    score = best["score"]
    mismatches = best["mismatches"]
    sw_responses = best_responses
    dut_responses = best_dut_responses

    print(f"\n[4] Best Stimulus: {stim.stimulus_id} from generation {best_generation}")
    print(f" Targets : {sorted(stim.target_bins)}")
    print(f" Cycles  : {len(stim.transactions)}")

    print("\n[5] Scoreboard:")
    print_report(mismatches, stim.stimulus_id)

    print(f"\n[6] Coverage Report ({score:.0f}/12 bins):")
    for bin_id, hit in hits.items():
        status = "HIT" if hit else "MISS"
        print(f" {bin_id:4s}: {status}")

    # Step 7: Save outputs
    with open(run_dir / "stim_001.json", "w") as f:
        f.write(stim.model_dump_json(indent=2))
    print(f"\n[7] Saved: {run_dir / 'stim_001.json'}")

    with open(run_dir / "sw_responses.json", "w") as f:
        json.dump([r.model_dump() for r in sw_responses], f, indent=2)
    print(f" Saved: {run_dir / 'sw_responses.json'}")

    with open(run_dir / "dut_responses.json", "w") as f:
        json.dump(dut_responses, f, indent=2)
    print(f" Saved: {run_dir / 'dut_responses.json'}")

    with open(run_dir / "mismatches.json", "w") as f:
        json.dump(mismatches, f, indent=2)
    print(f" Saved: {run_dir / 'mismatches.json'}")

    with open(run_dir / "coverage_hits.json", "w") as f:
        json.dump(hits, f, indent=2)
    print(f" Saved: {run_dir / 'coverage_hits.json'}")

    with open(run_dir / "generation_log.json", "w") as f:
        json.dump(generation_log, f, indent=2)
    print(f" Saved: {run_dir / 'generation_log.json'}")

    targeter.save_tracker()
    with open(run_dir / "bin_success_rates.json", "w") as f:
        json.dump(targeter.tracker.get_stats(), f, indent=2)
    print(f" Saved: {run_dir / 'bin_success_rates.json'} (bin clean-hit rates)")

    print("\n[Bin Success Rates]")
    for b in targeter.all_bins:
        rate = targeter.tracker.success_rate(b)
        status = "SKIP (>=60%)" if rate >= 0.6 else "active"
        print(f"  {b:<4}: {rate:.0%}  {status}")

    with open(run_dir / "run_config.json", "w") as f:
        json.dump(
            {
                "model": targeter.model_name,
                "population_size": args.population_size,
                "generations": args.generations,
                "target_score": args.target_score,
                "mutation_rate": args.mutation_rate,
                "seed": args.seed,
                "fifo_depth": args.fifo_depth,
                "dut_mode": args.dut_mode,
                "best_generation": best_generation,
                "best_score": score,
                "best_fitness": best["fitness"],
                "best_mismatches": len(mismatches),
            },
            f,
            indent=2,
        )
    print(f" Saved: {run_dir / 'run_config.json'}")

    sv_file = stim.to_sv_stimulus_file()
    with open(run_dir / "stim_001_sv.txt", "w") as f:
        f.write(sv_file)
    print(f" Saved: {run_dir / 'stim_001_sv.txt'} (SV-compatible signal table)")

    print("\n" + "=" * 60)


if __name__ == "__main__":
    main()
