"""
Recompute defect metrics for finished runs, without re-simulating.

    python scripts/rescore_runs.py output/experiments/merged_pattern_llm2
    python scripts/rescore_runs.py output/experiments/exp_2026... --dry-run

Why this exists
---------------
Coverage predicates and post-assertions run against the GOLDEN model, which
is deterministic Python driven only by the stimulus. `live_events.jsonl`
stores every stimulus's full transaction list, so when an assertion is
corrected the affected records can be rebuilt offline - the RTL never has to
run again. Only the DUT-vs-golden `output_mismatch` records depend on the
simulator, and those are replayed verbatim from the log.

What it rewrites in each seed's metrics.json:

    distinct_defect_classes, stimuli_to_each_defect_class, defect_class_names,
    distinct_bug_signatures, stimuli_to_each_distinct_bug,
    mismatch_records, simulation_failures, bugs_found, first_bug_at

Coverage numbers are untouched: bin predicates are unchanged by an
assertion fix, so hits, first_hit and coverage_curve stay as recorded.

The original file is kept as metrics.pre_rescore.json.
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any, Dict, List

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "verif"))

from core.adapter import load_adapter          # noqa: E402
from core.archive import bug_signature         # noqa: E402
from core.scoreboard import evaluate_coverage  # noqa: E402


def defect_class(m: Any) -> tuple[str, bool]:
    """(class name, is_simulation_abort) for one mismatch record."""
    if not isinstance(m, dict):
        return str(m), False

    kind = m.get("type", "unknown")

    if kind == "dut_simulation_failure":
        return f"simulation_abort|{kind}", True

    failing = (m.get("assertion") or m.get("bin")
               or m.get("field") or "unknown")
    return f"{failing}|{kind}", False


def rescore_seed(seed_dir: Path, adapter, dry_run: bool) -> Dict[str, Any] | None:
    log = seed_dir / "live_events.jsonl"
    metrics_path = seed_dir / "metrics.json"

    if not log.exists() or not metrics_path.exists():
        return None

    metrics = json.loads(metrics_path.read_text(encoding="utf-8"))

    defect_classes: Dict[str, int] = {}
    signatures: Dict[str, int] = {}
    mismatch_records = 0
    simulation_failures = 0
    bugs_found = 0
    first_bug_at = None
    executed = 0

    for line in log.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            event = json.loads(line)
        except json.JSONDecodeError:
            continue

        if event.get("event") != "stimulus_evaluated":
            continue

        executed += 1
        transactions = event["stimulus"]["transactions"]

        # Everything the simulator produced, replayed as recorded.
        stored = [m for m in event.get("mismatches", [])
                  if not (isinstance(m, dict)
                          and m.get("type") == "post_assert_fail")]

        # Assertions re-derived from the golden model with today's checks.
        adapter.golden.reset()
        responses = [adapter.golden.step(dict(t)) for t in transactions]
        _hits, violations = evaluate_coverage(adapter, transactions, responses)

        mismatches: List[Any] = list(violations) + stored

        if mismatches:
            bugs_found += 1
            if first_bug_at is None:
                first_bug_at = executed

        for m in mismatches:
            mismatch_records += 1

            cls, is_abort = defect_class(m)
            defect_classes.setdefault(cls, executed)
            if is_abort:
                simulation_failures += 1

            if isinstance(m, dict):
                signatures.setdefault(bug_signature(m), executed)
            else:
                signatures.setdefault(str(m), executed)

    updated = {
        "bugs_found": bugs_found,
        "first_bug_at": first_bug_at,
        "mismatch_records": mismatch_records,
        "simulation_failures": simulation_failures,
        "distinct_defect_classes": len(defect_classes),
        "stimuli_to_each_defect_class": defect_classes,
        "defect_class_names": sorted(defect_classes),
        "distinct_bug_signatures": len(signatures),
        "stimuli_to_each_distinct_bug": signatures,
        "rescored_from": "live_events.jsonl",
        # Assertions are replayed against the Python golden. Runs recorded
        # with golden_format=vhdl keep their original output_mismatch
        # records untouched (those came from the VHDL golden); only the
        # post-assertions are recomputed, and both goldens are meant to be
        # spec-equivalent. Stated here so the substitution is visible.
        "rescored_golden": "python",
    }

    before = (metrics.get("distinct_defect_classes"),
              metrics.get("mismatch_records"))
    after = (updated["distinct_defect_classes"], updated["mismatch_records"])

    if not dry_run:
        backup = seed_dir / "metrics.pre_rescore.json"
        if not backup.exists():
            backup.write_text(json.dumps(metrics, indent=2), encoding="utf-8")
        metrics.update(updated)
        metrics_path.write_text(json.dumps(metrics, indent=2), encoding="utf-8")

    return {"stimuli": executed, "before": before, "after": after,
            "classes": sorted(defect_classes)}


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("exp_dir", type=Path)
    ap.add_argument("--dut", default="duts/fifo",
                    help="DUT package the runs used (default: duts/fifo)")
    ap.add_argument("--dry-run", action="store_true",
                    help="report what would change, write nothing")
    args = ap.parse_args()

    runs = args.exp_dir / "runs"
    if not runs.is_dir():
        sys.exit(f"no runs/ under {args.exp_dir.resolve()}")

    adapter = load_adapter((ROOT / "verif" / args.dut).resolve())

    touched = 0
    for seed_dir in sorted(runs.glob("*/seed_*")):
        result = rescore_seed(seed_dir, adapter, args.dry_run)
        if result is None:
            print(f"  skip {seed_dir.relative_to(runs)} "
                  f"(no live_events.jsonl - nothing to replay)")
            continue

        touched += 1
        arm = seed_dir.parent.name
        b_cls, b_rec = result["before"]
        a_cls, a_rec = result["after"]
        print(f"  {arm:8s} {seed_dir.name:7s} "
              f"stimuli={result['stimuli']:4d}  "
              f"classes {b_cls} -> {a_cls}   "
              f"records {b_rec} -> {a_rec}")

    print(f"\n{touched} seed run(s) "
          f"{'inspected' if args.dry_run else 'rescored'}.")
    if not args.dry_run and touched:
        print("Originals kept as metrics.pre_rescore.json")
        print(f"Now re-run: python scripts/analyze.py {args.exp_dir}")


if __name__ == "__main__":
    main()
