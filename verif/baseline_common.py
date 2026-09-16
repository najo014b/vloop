"""
Shared setup code for the non-GA baseline drivers (run_random.py,
run_cdg.py, run_pso.py).

This intentionally duplicates (rather than imports) the golden-model
wiring block from run_generic.py's main(), which is not factored out as
a reusable function there. Duplicating ~80 lines here keeps run_generic.py
and the GA engine (core/engine.py, core/generator.py, core/ga.py)
completely untouched, so every baseline is a pure addition, not a
refactor of the existing GA pipeline.

Each baseline driver:
    1. parses the same DUT/golden/dut-mode CLI surface as run_generic.py
    2. builds a DUTAdapter + GenericEngine exactly like run_generic.py does
    3. drives its OWN generation loop (no GA crossover/mutation), calling
       engine.evaluate() / engine._commit_generation() / engine._live()
       directly so every algorithm's live_events.jsonl / live_run.log is
       byte-for-byte comparable to a GA run's.
"""
from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path
from typing import Any, Dict, List, Tuple

ROOT_DIR = Path(__file__).resolve().parent.parent
for _p in (ROOT_DIR / "verif", ROOT_DIR / "rtl_dir", ROOT_DIR / "software_model", ROOT_DIR / "testbench"):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

from core import load_adapter                       # noqa: E402
from core.adapter import DUTAdapter                  # noqa: E402
from core.engine import EngineConfig, GenericEngine   # noqa: E402
from core.rtl_runner import run_rtl_stimulus          # noqa: E402
from bin_tracker import BinSuccessTracker             # noqa: E402
from rtl_parser import parse_rtl_dir                  # noqa: E402


def resolve_dut_dir(dut_arg: str) -> Path:
    """Resolve --dut to a DUT package directory (path or verif/duts/<name>)."""
    p = Path(dut_arg)
    if p.is_dir():
        return p.resolve()
    candidate = ROOT_DIR / "verif" / "duts" / dut_arg
    if candidate.is_dir():
        return candidate.resolve()
    raise FileNotFoundError(f"DUT package not found: {dut_arg} (tried {p} and {candidate})")


def make_dut_runner(adapter: DUTAdapter):
    """Return a DUT runner callback that drives the DUT via the generic cocotb runner."""

    def run_dut(stimulus: Dict[str, Any], output_dir: str) -> Tuple[List[Dict[str, Any]], List[Dict[str, int]]]:
        dut_responses = run_rtl_stimulus(
            root_dir=ROOT_DIR,
            stimulus=stimulus,
            output_dir=output_dir,
            clock_signal=adapter.clock_signal,
            input_signal_map=adapter.input_signal_map,
            output_signal_map=adapter.output_signal_map,
            rtl_sources=adapter.rtl_sources,
            toplevel=adapter.toplevel,
            cocotb_module=adapter.cocotb_module,
            simulator=adapter.simulator,
        )
        return [], dut_responses

    return run_dut


def add_common_args(ap: argparse.ArgumentParser) -> None:
    """CLI surface shared with run_generic.py, minus GA-only knobs
    (mutation-rate, no-bug-patience, afl-max-k, use-llm, run-locally)."""
    ap.add_argument("--dut", required=True, help="DUT package dir, or a name under verif/duts/.")
    ap.add_argument("--population-size", type=int, default=50,
                     help="Stimuli evaluated per generation/iteration/swarm-step.")
    ap.add_argument("--generations", type=int, default=200,
                     help="Number of generations/iterations to run.")
    ap.add_argument("--seed", type=int, default=1)
    ap.add_argument("--archive-max-niches", type=int, default=50)
    ap.add_argument("--archive-visit-cap", type=int, default=20)
    ap.add_argument("--dut-mode", choices=("off", "all"), default="off",
                     help="'all' runs every stimulus through the RTL via cocotb; 'off' is model-only.")
    ap.add_argument("--golden-format", choices=("python", "c", "cpp", "systemc", "vhdl"), default="python")
    ap.add_argument("--golden-cmd", default=None)
    ap.add_argument("--golden-persistent", action="store_true")
    ap.add_argument("--golden-rtl-dir", default=None)
    ap.add_argument("--golden-toplevel", default=None)
    ap.add_argument("--golden-clock", default=None)
    ap.add_argument("--golden-simulator", default="ghdl")
    ap.add_argument("--run-name", default=None)


def build_golden(adapter: DUTAdapter, args: argparse.Namespace, ap: argparse.ArgumentParser) -> str:
    """Wire adapter.golden per --golden-format, mirroring run_generic.py's
    main(). Returns a human-readable description string for the banner."""

    if adapter.golden is None and args.golden_format == "python":
        golden_desc = "none - assertion mode (coverage bins + POST_ASSERTIONS oracle)"
        if args.dut_mode != "all":
            print(" [assertion mode] model.py defines no GOLDEN -> forcing --dut-mode all "
                  "(the RTL must run; there is nothing to score against otherwise).")
            args.dut_mode = "all"
        return golden_desc

    if args.golden_format == "vhdl":
        if not args.golden_rtl_dir:
            ap.error("--golden-format vhdl requires --golden-rtl-dir (path to the golden reference RTL)")
        from core.rtl_golden import RTLGoldenModel
        golden_rtl_dir = Path(args.golden_rtl_dir).resolve()
        golden_name, golden_ports = parse_rtl_dir(golden_rtl_dir)
        golden_clock = args.golden_clock or next(
            (n for n, p in golden_ports.items() if p.is_clock), "")
        if not golden_clock:
            ap.error(f"could not find a clock signal in {golden_rtl_dir}; pass --golden-clock")
        golden_rtl_sources = [str(p) for ext in ("*.vhd", "*.vhdl", "*.v", "*.sv")
                               for p in sorted(golden_rtl_dir.glob(ext))]
        py_golden = adapter.golden
        init = py_golden.initial_response() if py_golden is not None and hasattr(py_golden, "initial_response") else None
        output_fields = list(py_golden.output_fields) if py_golden is not None else adapter.output_fields
        adapter.golden = RTLGoldenModel(
            root_dir=ROOT_DIR,
            rtl_sources=golden_rtl_sources,
            toplevel=args.golden_toplevel or golden_name,
            clock_signal=golden_clock,
            input_signal_map={n: n for n in adapter.schema.names},
            output_signal_map={n: n for n in output_fields},
            output_fields=output_fields,
            simulator=args.golden_simulator,
            initial_response=init,
        )
        return f"vhdl external -> {golden_rtl_dir} (top={args.golden_toplevel or golden_name})"

    if args.golden_format != "python":
        import shlex
        if not args.golden_cmd:
            ap.error(f"--golden-format {args.golden_format} requires --golden-cmd "
                      f"(path to the compiled {args.golden_format} model executable)")
        from core.golden_backends import SubprocessGoldenModel
        cmd = [t.strip('"') for t in shlex.split(args.golden_cmd, posix=(os.name != "nt"))]
        py_golden = adapter.golden
        init = py_golden.initial_response() if py_golden is not None and hasattr(py_golden, "initial_response") else None
        output_fields = list(py_golden.output_fields) if py_golden is not None else adapter.output_fields
        adapter.golden = SubprocessGoldenModel(
            cmd=cmd,
            input_fields=adapter.schema.names,
            output_fields=output_fields,
            initial_response=init,
            persistent=args.golden_persistent,
            cwd=str(ROOT_DIR),
        )
        return f"{args.golden_format} external -> {cmd}" + (" [persistent]" if args.golden_persistent else "")

    return "python (in-process)"


def setup_run(args: argparse.Namespace, ap: argparse.ArgumentParser, algo_name: str):
    """Resolve the DUT/golden model, print the banner, and construct a
    ready-to-drive GenericEngine (its own run()/seed_population()/
    breed_population() are simply never called by the baseline drivers,
    which supply their own stimuli and only reuse evaluate() and the
    _live() logging paths).

    Returns (adapter, engine, run_dir, tracker).
    """
    from datetime import datetime
    from dotenv import load_dotenv
    load_dotenv(ROOT_DIR / ".env")

    dut_dir = resolve_dut_dir(args.dut)
    adapter = load_adapter(dut_dir)
    golden_desc = build_golden(adapter, args, ap)

    print("=" * 60)
    print(f" {algo_name} Baseline  -  DUT: {adapter.name}")
    print("=" * 60)
    print(f" Golden model : {golden_desc}")
    print(f" RTL dir      : {adapter.rtl_dir}")
    print(f" Fields       : {adapter.schema.names}")
    print(f" Output fields: {adapter.output_fields}")
    print(f" Coverage bins: {len(adapter.all_bins)}  {adapter.all_bins}")
    print(f" DUT mode     : {args.dut_mode}")

    run_dir = ROOT_DIR / "output" / "generic_runs" / (
        args.run_name or datetime.now().strftime(f"{adapter.name}_{algo_name.lower()}_%Y%m%d_%H%M%S"))
    run_dir.mkdir(parents=True, exist_ok=True)
    live_log_path = run_dir / "live_events.jsonl"
    print(f" Live log     : {live_log_path}")
    print(f" Notepad log  : {run_dir / 'live_run.log'}")

    tracker = BinSuccessTracker(run_dir / "bin_success_rates.json")
    dut_runner = make_dut_runner(adapter) if args.dut_mode == "all" else None

    cfg = EngineConfig(
        population_size=args.population_size,
        generations=args.generations,
        seed=args.seed,
        run_dut=(args.dut_mode == "all"),
        archive_max_niches=args.archive_max_niches,
        archive_visit_cap=args.archive_visit_cap,
        live_log_path=str(live_log_path),
    )

    engine = GenericEngine(adapter, cfg, generator=None, dut_runner=dut_runner, tracker=tracker)

    return adapter, engine, run_dir, tracker


def save_results(engine: GenericEngine, adapter: DUTAdapter, run_dir: Path,
                  tracker: BinSuccessTracker, best: Dict[str, Any], best_gen: int) -> None:
    """Write the same result files run_generic.py writes, so downstream
    analysis tooling doesn't need to special-case which driver produced a
    given output/generic_runs/<run> directory."""
    import json
    from dataclasses import asdict

    print("\n[Best stimulus]")
    print(f"  id={best['stimulus'].stimulus_id}  score={best['score']:.0f}/{len(adapter.all_bins)}  "
          f"mismatches={len(best['mismatches'])}  (gen {best_gen})")
    print("  coverage:", {b: ("HIT" if h else "MISS") for b, h in best["hits"].items()})

    archive = engine.archive
    print(f"\n[archive] {len(archive.bug_niches)} distinct bug signature(s) found, "
          f"{archive.niches['__baseline__'].visits} baseline-niche visits")

    (run_dir / "best_stimulus.json").write_text(
        json.dumps(engine.stim_to_dict(best["stimulus"]), indent=2), encoding="utf-8")
    (run_dir / "coverage_hits.json").write_text(json.dumps(best["hits"], indent=2), encoding="utf-8")
    (run_dir / "mismatches.json").write_text(json.dumps(best["mismatches"], indent=2), encoding="utf-8")
    (run_dir / "generation_log.json").write_text(
        json.dumps([asdict(r) for r in engine.log], indent=2), encoding="utf-8")
    (run_dir / "archive_summary.json").write_text(json.dumps({
        sig: {
            "visits": ni.visits,
            "gens_since_improvement": ni.gens_since_improvement,
            "elite_score": ni.elite["score"] if ni.elite else None,
            "elite_fitness": ni.elite_fitness,
            "elite_stimulus_id": ni.elite["stimulus"].stimulus_id if ni.elite else None,
        }
        for sig, ni in archive.niches.items()
    }, indent=2), encoding="utf-8")
    tracker.save()
    print(f"\n Saved results to {run_dir}")
