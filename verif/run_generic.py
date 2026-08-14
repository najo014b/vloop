"""
CLI entry point - runs any DUT package through the engine.

    python verif/run_generic.py --dut fifo
    python verif/run_generic.py --dut path/to/my_dut --dut-mode all

The DUT package just needs rtl/, model.py, coverage.py, testbench.py -
everything else is wired up here.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from dataclasses import asdict
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Tuple

ROOT_DIR = Path(__file__).resolve().parents[1]
for _p in (ROOT_DIR / "verif", ROOT_DIR / "rtl_dir", ROOT_DIR / "software_model", ROOT_DIR / "testbench"):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

from core import load_adapter                       # noqa: E402
from core.adapter import DUTAdapter                 # noqa: E402
from core.engine import EngineConfig, GenericEngine  # noqa: E402
from core.rtl_runner import run_rtl_stimulus         # noqa: E402
from bin_tracker import BinSuccessTracker           # noqa: E402
from rtl_parser import parse_rtl_dir                # noqa: E402


def _resolve_dut_dir(dut_arg: str) -> Path:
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
        return [], dut_responses  # engine scoreboards responses vs golden model

    return run_dut


def main() -> None:
    ap = argparse.ArgumentParser(description="Generic DUT verification engine.")
    ap.add_argument("--dut", required=True, help="DUT package dir, or a name under verif/duts/.")
    ap.add_argument("--population-size", type=int, default=50)
    ap.add_argument("--generations", type=int, default=200)
    ap.add_argument("--mutation-rate", type=float, default=0.08)
    ap.add_argument("--diversity-threshold", type=float, default=0.08)
    ap.add_argument("--seed", type=int, default=1)
    ap.add_argument("--archive-max-niches", type=int, default=50,
                    help="Bug niches beyond this are bucketed into a shared 'misc' niche.")
    ap.add_argument("--archive-visit-cap", type=int, default=20,
                    help="Cap on a niche's visit counter (bookkeeping only; no longer drives parent sampling).")
    ap.add_argument("--no-bug-patience", type=int, default=10,
                    help="Consecutive generations with no new mismatch anywhere before one AFL "
                         "(havoc-mutation-only) generation fires; breeding then reverts to "
                         "crossover-of-bug-triggering-stimuli for another --no-bug-patience generations.")
    ap.add_argument("--afl-max-k", type=int, default=4,
                    help="Upper bound on stacked havoc mutation operators, used only during an AFL generation.")
    ap.add_argument("--dut-mode", choices=("off", "all"), default="off",
                    help="'all' runs every stimulus through the RTL via cocotb; 'off' is model-only.")
    ap.add_argument("--use-llm", action="store_true",
                    help="Use the LLM to generate/escalate stimuli (initial population + targeted "
                         "feedback on stagnation). Falls back to local patterns if unavailable.")
    ap.add_argument("--run-locally", action="store_true",
                    help="Zero API calls: generate every stimulus from local structural patterns "
                         "(offline). Overrides --use-llm. For a *local LLM* instead, use "
                         "--use-llm --model openai:<name> with OPENAI_BASE_URL set to your server.")
    ap.add_argument("--model", default=None, help="pydantic-ai model name (overrides PYDANTIC_AI_MODEL).")
    ap.add_argument("--golden-format", choices=("python", "c", "cpp", "systemc", "vhdl"), default="python",
                    help="Language of the golden model. 'python' uses the package's in-process "
                         "GOLDEN; c/cpp/systemc run a compiled executable via --golden-cmd; "
                         "'vhdl' simulates a second RTL design via --golden-rtl-dir instead.")
    ap.add_argument("--golden-cmd", default=None,
                    help="Command to launch the external golden-model executable (required for "
                         "c/cpp/systemc). E.g. --golden-cmd ./fifo_model")
    ap.add_argument("--golden-persistent", action="store_true",
                    help="Keep one external golden-model process alive across stimuli (faster; "
                         "the model must loop reading one stimulus block per round trip).")
    ap.add_argument("--golden-rtl-dir", default=None,
                    help="Directory of the golden reference RTL (required for --golden-format vhdl). "
                         "Assumed to expose the same field names as the DUT's own ports.")
    ap.add_argument("--golden-toplevel", default=None,
                    help="Top entity/module name for the golden RTL (auto-detected if omitted).")
    ap.add_argument("--golden-clock", default=None,
                    help="Clock signal name for the golden RTL (auto-detected if omitted).")
    ap.add_argument("--golden-simulator", default="ghdl",
                    help="Simulator for the golden RTL (default ghdl).")
    ap.add_argument("--run-name", default=None)
    args = ap.parse_args()

    from dotenv import load_dotenv
    load_dotenv(ROOT_DIR / ".env")

    dut_dir = _resolve_dut_dir(args.dut)
    adapter = load_adapter(dut_dir)

    if adapter.golden is None:
        # no reference model, so bins + POST_ASSERTIONS are the only oracle -
        # that means the RTL has to actually run
        golden_desc = "none - assertion mode (coverage bins + POST_ASSERTIONS oracle)"
        if args.golden_format != "python":
            ap.error("--golden-format needs a golden model; define GOLDEN in model.py "
                     "or drop --golden-format to run golden-free.")
        if args.dut_mode != "all":
            print(" [assertion mode] model.py defines no GOLDEN -> forcing --dut-mode all "
                  "(the RTL must run; there is nothing to score against otherwise).")
            args.dut_mode = "all"
    elif args.golden_format == "vhdl":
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
        py_golden = adapter.golden  # used only to declare output fields / reset state / shape
        init = py_golden.initial_response() if hasattr(py_golden, "initial_response") else None
        adapter.golden = RTLGoldenModel(
            root_dir=ROOT_DIR,
            rtl_sources=golden_rtl_sources,
            toplevel=args.golden_toplevel or golden_name,
            clock_signal=golden_clock,
            input_signal_map={n: n for n in adapter.schema.names},
            output_signal_map={n: n for n in py_golden.output_fields},
            output_fields=list(py_golden.output_fields),
            simulator=args.golden_simulator,
            initial_response=init,
        )
        golden_desc = f"vhdl external -> {golden_rtl_dir} (top={args.golden_toplevel or golden_name})"
    elif args.golden_format != "python":
        import shlex
        if not args.golden_cmd:
            ap.error(f"--golden-format {args.golden_format} requires --golden-cmd "
                     f"(path to the compiled {args.golden_format} model executable)")
        from core.golden_backends import SubprocessGoldenModel
        cmd = [t.strip('"') for t in shlex.split(args.golden_cmd, posix=(os.name != "nt"))]
        py_golden = adapter.golden  # used only to declare output fields / reset state / shape
        init = py_golden.initial_response() if hasattr(py_golden, "initial_response") else None
        adapter.golden = SubprocessGoldenModel(
            cmd=cmd,
            input_fields=adapter.schema.names,
            output_fields=list(py_golden.output_fields),
            initial_response=init,
            persistent=args.golden_persistent,
            cwd=str(ROOT_DIR),
        )
        golden_desc = f"{args.golden_format} external -> {cmd}" + (" [persistent]" if args.golden_persistent else "")
    else:
        golden_desc = "python (in-process)"

    print("=" * 60)
    print(f" Generic Verification Engine  -  DUT: {adapter.name}")
    print("=" * 60)
    print(f" Golden model : {golden_desc}")
    print(f" RTL dir      : {adapter.rtl_dir}")
    print(f" Fields       : {adapter.schema.names}")
    print(f" Output fields: {adapter.output_fields}")
    print(f" Coverage bins: {len(adapter.all_bins)}  {adapter.all_bins}")
    print(f" DUT mode     : {args.dut_mode}")

    run_dir = ROOT_DIR / "output" / "generic_runs" / (
        args.run_name or datetime.now().strftime(f"{adapter.name}_%Y%m%d_%H%M%S"))
    run_dir.mkdir(parents=True, exist_ok=True)

    tracker = BinSuccessTracker(run_dir / "bin_success_rates.json")
    dut_runner = make_dut_runner(adapter) if args.dut_mode == "all" else None

    generator = None
    if args.run_locally:
        print(" Generation : LOCAL patterns only (zero API calls)")
    elif args.use_llm:
        try:
            from core.generator import LLMStimulusGenerator
            generator = LLMStimulusGenerator(adapter, tracker=tracker, model_name=args.model)
            print(f" LLM generator: {generator.model_name}")
        except Exception as e:
            print(f" [!] LLM generator unavailable ({e}); using local pattern generation.")
            generator = None

    cfg = EngineConfig(
        population_size=args.population_size,
        generations=args.generations,
        mutation_rate=args.mutation_rate,
        diversity_threshold=args.diversity_threshold,
        seed=args.seed,
        run_dut=(args.dut_mode == "all"),
        archive_max_niches=args.archive_max_niches,
        archive_visit_cap=args.archive_visit_cap,
        no_bug_patience=args.no_bug_patience,
        afl_max_k=args.afl_max_k,
    )
    engine = GenericEngine(adapter, cfg, generator=generator, dut_runner=dut_runner, tracker=tracker)
    result = engine.run(output_root=str(run_dir / "dut"))

    best = result["best"]
    print("\n[Best stimulus]")
    print(f"  id={best['stimulus'].stimulus_id}  score={best['score']:.0f}/{len(adapter.all_bins)}  "
          f"mismatches={len(best['mismatches'])}  (gen {result['best_generation']})")
    print("  coverage:", {b: ("HIT" if h else "MISS") for b, h in best["hits"].items()})

    archive = result["archive"]
    bug_niches = archive.bug_niches
    print(f"\n[archive] {len(bug_niches)} distinct bug signature(s) found, "
          f"{archive.niches['__baseline__'].visits} baseline-niche visits")

    (run_dir / "best_stimulus.json").write_text(
        json.dumps(engine.stim_to_dict(best["stimulus"]), indent=2), encoding="utf-8")
    (run_dir / "coverage_hits.json").write_text(json.dumps(best["hits"], indent=2), encoding="utf-8")
    (run_dir / "mismatches.json").write_text(json.dumps(best["mismatches"], indent=2), encoding="utf-8")
    (run_dir / "generation_log.json").write_text(
        json.dumps([asdict(r) for r in result["log"]], indent=2), encoding="utf-8")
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


if __name__ == "__main__":
    main()
