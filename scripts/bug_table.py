"""
Emit bug results as JSON, with bug *counts* separated from bug *categories*.

The summary.md bug section mixes the two: a single row carries saturating
counters (mismatch_records, stimuli-with-a-mismatch, cycle-bucketed sigs)
alongside the one column that actually ranks arms (defect classes), and the
per-class breakdown lives in a separate "found by" matrix that loses per-seed
detail. This writes both halves as structured JSON instead.

    python scripts/bug_table.py output/experiments/merged_pattern_llm3

Writes <exp>/results/report/bugs_by_category.json.
"""
from __future__ import annotations

import argparse
import json
import statistics
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence


def load_runs(exp_dir: Path) -> Dict[str, List[Dict[str, Any]]]:
    """Map arm name -> metrics dicts, ordered by seed."""

    runs: Dict[str, List[Dict[str, Any]]] = {}

    for metrics in sorted(exp_dir.glob("runs/*/seed_*/metrics.json")):
        arm = metrics.parent.parent.name
        runs.setdefault(arm, []).append(json.loads(metrics.read_text()))

    for arm in runs:
        runs[arm].sort(key=lambda r: r["seed"])

    return runs


def stats(values: Sequence[Optional[float]]) -> Dict[str, Any]:
    """Per-seed values kept verbatim; aggregates over the non-None ones.

    None means "not reached within the budget" and must not be imputed as a
    number - dropping it and reporting ``seeds_reached`` keeps the mean honest.
    """

    clean = [v for v in values if v is not None]

    return {
        "per_seed": list(values),
        "seeds_reached": len(clean),
        "mean": round(statistics.mean(clean), 4) if clean else None,
        # Sample std (ddof=1), matching analyze.py's statistics.stdev.
        "std": round(statistics.stdev(clean), 4) if len(clean) > 1 else 0.0,
        "median": round(statistics.median(clean), 4) if clean else None,
        "min": min(clean) if clean else None,
        "max": max(clean) if clean else None,
    }


def split_class(name: str) -> Dict[str, str]:
    """Defect classes are '<failing signal>|<checker type>' pairs."""

    signal, _, checker = name.partition("|")
    return {"signal": signal, "checker": checker}


def counts_block(arm: List[Dict[str, Any]]) -> Dict[str, Any]:
    """Scalar bug counters, each flagged for whether it can rank arms.

    Everything except defect classes saturates at the budget on a DUT that
    mismatches on nearly every stimulus, so the flag travels with the data
    rather than living only in the report prose.
    """

    return {
        "defect_classes": {
            **stats([r["distinct_defect_classes"] for r in arm]),
            "ranks_arms": True,
        },
        "stimuli_with_a_mismatch": {
            **stats([r["bugs_found"] for r in arm]),
            "ranks_arms": False,
            "note": "saturates at the budget when the DUT misbehaves often",
        },
        "mismatch_records": {
            **stats([r["mismatch_records"] for r in arm]),
            "ranks_arms": False,
            "note": "cycle-level record count; scales with run length",
        },
        "cycle_bucketed_signatures": {
            **stats([r["distinct_bug_signatures"] for r in arm]),
            "ranks_arms": False,
            "note": "core.archive.bug_signature re-counts a defect per cycle bucket",
        },
        "stimuli_to_first_bug": stats([r["first_bug_at"] for r in arm]),
    }


def categories_block(arm: List[Dict[str, Any]],
                     universe: List[str]) -> Dict[str, Any]:
    """Per-defect-class detection, kept per seed so partial hits stay visible."""

    out: Dict[str, Any] = {}

    for name in universe:
        # None where a seed never reached the class - stats() excludes those
        # from the mean but still reports them in per_seed.
        first = [r["stimuli_to_each_defect_class"].get(name) for r in arm]
        found = [f is not None for f in first]

        out[name] = {
            **split_class(name),
            "seeds_found": sum(found),
            "seeds_total": len(arm),
            "detection_rate": round(sum(found) / len(arm), 4) if arm else None,
            "stimuli_to_first_hit": stats(first),
        }

    return out


def build(exp_dir: Path) -> Dict[str, Any]:
    runs = load_runs(exp_dir)

    if not runs:
        raise SystemExit(f"no runs found under {exp_dir / 'runs'}")

    universe = sorted({
        name for arm in runs.values() for r in arm
        for name in r["defect_class_names"]
    })
    any_run = next(iter(runs.values()))[0]

    return {
        "experiment": exp_dir.name,
        "dut": any_run["dut"],
        "budget_stimuli": any_run["stimuli_executed"],
        "seeds_per_arm": {arm: len(v) for arm, v in runs.items()},
        "defect_class_universe": [
            {"name": n, **split_class(n)} for n in universe
        ],
        "rank_arms_on": "counts.defect_classes",
        "strategies": {
            arm: {
                "counts": counts_block(v),
                "categories": categories_block(v, universe),
            }
            for arm, v in sorted(runs.items())
        },
        "category_found_by": {
            name: sorted(
                arm for arm, v in runs.items()
                if any(name in r["defect_class_names"] for r in v)
            )
            for name in universe
        },
    }


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("exp_dir", type=Path)
    ap.add_argument("--out", type=Path, default=None)
    args = ap.parse_args()

    out = args.out or args.exp_dir / "results" / "report" / "bugs_by_category.json"
    out.parent.mkdir(parents=True, exist_ok=True)

    data = build(args.exp_dir)
    out.write_text(json.dumps(data, indent=2) + "\n")
    print(f"wrote {out}")


if __name__ == "__main__":
    main()
