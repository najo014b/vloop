"""
Experiment driver: strategies x seeds -> one run each, then analyze.

Invokes scripts/run_strategy.py as a subprocess per (strategy, seed) pair
so a crash in one arm cannot take down the sweep, and each run gets a
clean interpreter with its own seeding.

    python scripts/run_experiment.py --strategies random ga pso \\
           --seeds 5 --population-size 5 --generations 100

    python scripts/run_experiment.py --resume output/experiments/exp_...
"""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List

ROOT_DIR = Path(__file__).resolve().parents[1]
RUN_STRATEGY = ROOT_DIR / "scripts" / "run_strategy.py"
ANALYZE = ROOT_DIR / "scripts" / "analyze.py"

def run_pair(
    exp_dir: Path,
    strategy: str,
    seed: int,
    args: argparse.Namespace,
) -> bool:
    """Run one (strategy, seed). True when metrics.json ends up present."""

    run_dir = exp_dir / "runs" / strategy / f"seed_{seed}"
    metrics = run_dir / "metrics.json"

    if args.resume and metrics.exists():
        print(f"  [skip] {strategy} seed {seed} (metrics.json exists)")
        return True

    run_dir.mkdir(parents=True, exist_ok=True)

    cmd = [
        sys.executable,
        str(RUN_STRATEGY),
        "--strategy", strategy,
        "--seed", str(seed),
        "--population-size", str(args.population_size),
        "--generations", str(args.generations),
        "--out", str(run_dir),
        "--dut", args.dut,
        "--dut-mode", args.dut_mode,
        "--mutation-rate", str(args.mutation_rate),
        "--no-bug-patience", str(args.no_bug_patience),
    ]

    if args.use_llm:
        cmd.append("--use-llm")

    cmd += ["--golden-format", args.golden_format]
    cmd += ["--seed-mode", args.seed_mode]

    if args.model:
        cmd += ["--model", args.model]

    # Subprocesses run with cwd=verif/, so a path relative to the repo
    # root would be resolved one level too deep. Absolutise it here.
    golden_dir = args.golden_rtl_dir

    if golden_dir:
        candidate = Path(golden_dir)
        if not candidate.is_absolute():
            for base in (Path.cwd(), ROOT_DIR, ROOT_DIR / "verif"):
                if (base / candidate).is_dir():
                    candidate = (base / candidate).resolve()
                    break
        golden_dir = str(candidate)

    for flag, value in (("--golden-rtl-dir", golden_dir),
                        ("--golden-toplevel", args.golden_toplevel),
                        ("--golden-clock", args.golden_clock),
                        ("--golden-simulator", args.golden_simulator)):
        if value:
            cmd += [flag, str(value)]

    print(f"  [run ] {strategy} seed {seed}")

    completed = subprocess.run(
        cmd,
        cwd=str(ROOT_DIR / "verif"),
        capture_output=True,
        text=True,
    )

    if completed.returncode != 0 or not metrics.exists():
        tail = (completed.stderr or completed.stdout or "").strip().splitlines()
        print(f"  [FAIL] {strategy} seed {seed} (exit {completed.returncode})")
        for line in tail[-6:]:
            print(f"         {line}")

        (run_dir / "error.log").write_text(
            (completed.stdout or "") + "\n" + (completed.stderr or ""),
            encoding="utf-8",
        )
        return False

    return True

def main() -> None:
    ap = argparse.ArgumentParser(description="Strategy comparison sweep.")
    ap.add_argument("--strategies", nargs="+",
                    default=["random", "ga", "pso"],
                    choices=("random", "ga", "pso", "cdg"),
                    help="Arms to run. cdg needs pyvsc, which has no Windows "
                         "wheel - see docs/strategy_comparison.md.")
    ap.add_argument("--seeds", type=int, default=5,
                    help="Number of seeds; runs seeds 0..N-1.")
    ap.add_argument("--population-size", type=int, default=5)
    ap.add_argument("--generations", type=int, default=100)
    ap.add_argument("--dut", default="duts/fifo")
    ap.add_argument("--dut-mode", choices=("off", "all"), default="off")
    ap.add_argument("--use-llm", action="store_true",
                    help="LLM-seed generation 0 of every run via the core "
                         "generator. NOTE: this makes runs non-reproducible - "
                         "the same --seed no longer yields the same stimuli.")
    ap.add_argument("--model", default=None,
                    help="pydantic-ai model name, e.g. openai:alias-code. "
                         "Only meaningful with --use-llm.")
    ap.add_argument("--mutation-rate", type=float, default=0.08)
    ap.add_argument("--no-bug-patience", type=int, default=5)
    ap.add_argument("--seed-mode", choices=("pattern", "random"),
                    default="pattern",
                    help="Generation-0 seeding for non-LLM runs: 'pattern' "
                         "(core's deterministic ga.pattern_stimulus) or "
                         "'random' (ga.random_stimulus). See run_strategy.py.")
    ap.add_argument("--golden-format", choices=("python", "vhdl"),
                    default="python")
    ap.add_argument("--golden-rtl-dir", default=None)
    ap.add_argument("--golden-toplevel", default=None)
    ap.add_argument("--golden-clock", default=None)
    ap.add_argument("--golden-simulator", default="ghdl")
    ap.add_argument("--resume", default=None,
                    help="Existing exp dir; skip pairs whose metrics.json exists.")
    ap.add_argument("--no-analyze", action="store_true")
    args = ap.parse_args()

    if args.resume:
        exp_dir = Path(args.resume).resolve()
        if not exp_dir.is_dir():
            ap.error(f"--resume dir not found: {exp_dir}")
    else:
        exp_dir = (ROOT_DIR / "output" / "experiments"
                   / datetime.now().strftime("exp_%Y%m%d_%H%M%S"))
        exp_dir.mkdir(parents=True, exist_ok=True)

    config: Dict[str, Any] = {
        "strategies": args.strategies,
        "seeds": args.seeds,
        "population_size": args.population_size,
        "generations": args.generations,
        "budget_per_run": args.population_size * args.generations,
        "dut": args.dut,
        "dut_mode": args.dut_mode,
        "use_llm": args.use_llm,
        "model": args.model,
        "mutation_rate": args.mutation_rate,
        "no_bug_patience": args.no_bug_patience,
        "seed_mode": args.seed_mode,
        "golden_format": args.golden_format,
        "golden_rtl_dir": args.golden_rtl_dir,
        "started": datetime.now().isoformat(timespec="seconds"),
    }

    (exp_dir / "config.json").write_text(
        json.dumps(config, indent=2), encoding="utf-8")

    print(f" experiment dir : {exp_dir.resolve()}")
    print(f" budget per run : {config['budget_per_run']} stimuli")
    print(f" pairs          : {len(args.strategies)} x {args.seeds}")

    failures: List[str] = []

    for strategy in args.strategies:
        for seed in range(args.seeds):
            if not run_pair(exp_dir, strategy, seed, args):
                failures.append(f"{strategy}/seed_{seed}")

    print(f"\n completed {len(args.strategies) * args.seeds - len(failures)}"
          f"/{len(args.strategies) * args.seeds} runs")

    if failures:
        print(f" failed: {failures}")

    if not args.no_analyze:
        print("\n running analyze.py ...")
        subprocess.run(
            [sys.executable, str(ANALYZE), str(exp_dir)],
            cwd=str(ROOT_DIR),
        )

    print(f"\n experiment dir: {exp_dir.resolve()}")

if __name__ == "__main__":
    main()
