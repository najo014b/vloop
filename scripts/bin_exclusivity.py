"""
Per-bin exclusivity table for one experiment directory.

``analyze.py`` reports exclusivity only as two prose bullets in
``summary.md`` ("Only **ga** ever hit: B3, B6"), and only across
state-aware and corner-case bins. This emits the same information as a
per-bin CSV over *every* bin, which is what a thesis table needs:

    bin, category, n_arms_hit, hit_by, exclusive_to, never_hit,
    fastest_arm, mean_stimuli_to_first_hit, seeds_hit

An arm counts as having hit a bin when at least one of its seeds recorded
a non-null ``first_hit`` for it. ``seeds_hit`` reports how many seeds of
the fastest arm hit it, so a bin reached by one lucky seed is not read as
a reliable capability.

Works on a plain experiment directory or on one produced by
``merge_experiments.py``.

Usage
-----
    python scripts/bin_exclusivity.py output/experiments/exp_20260905_055707
    python scripts/bin_exclusivity.py <exp_dir> --markdown
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from statistics import mean
from typing import Any, Dict, List, Optional

CATEGORY_ORDER = ("basic", "state_aware", "corner_case")


def load_runs(exp_dir: Path) -> Dict[str, List[Dict[str, Any]]]:
    """{arm: [metrics per seed]} - same grouping analyze.py uses."""

    runs: Dict[str, List[Dict[str, Any]]] = {}

    for path in sorted((exp_dir / "runs").glob("*/seed_*/metrics.json")):
        data = json.loads(path.read_text(encoding="utf-8"))
        runs.setdefault(data["strategy"], []).append(data)

    return runs


def bin_sort_key(bin_id: str, categories: Dict[str, str]):
    """Order by category, then by the numeric part of the bin id."""

    digits = "".join(c for c in bin_id if c.isdigit())

    return (
        CATEGORY_ORDER.index(categories.get(bin_id, "basic"))
        if categories.get(bin_id, "basic") in CATEGORY_ORDER else 99,
        int(digits) if digits else 0,
        bin_id,
    )


def build_rows(runs: Dict[str, List[Dict[str, Any]]]) -> List[Dict[str, Any]]:
    """One row per bin, describing which arms reached it."""

    arms = sorted(runs)
    any_run = next(iter(runs.values()))[0]
    categories: Dict[str, str] = any_run["bin_category"]

    rows: List[Dict[str, Any]] = []

    for bin_id in sorted(categories, key=lambda b: bin_sort_key(b, categories)):
        hit_by: List[str] = []
        means: Dict[str, float] = {}
        seeds_hit: Dict[str, str] = {}

        for arm in arms:
            values = [
                r["first_hit"].get(bin_id)
                for r in runs[arm]
            ]

            reached = [v for v in values if v is not None]

            if reached:
                hit_by.append(arm)
                means[arm] = mean(reached)
                seeds_hit[arm] = f"{len(reached)}/{len(values)}"

        fastest: Optional[str] = min(means, key=means.get) if means else None

        rows.append({
            "bin": bin_id,
            "category": categories[bin_id],
            "n_arms_hit": len(hit_by),
            "hit_by": ";".join(hit_by),
            "exclusive_to": hit_by[0] if len(hit_by) == 1 else "",
            "never_hit": "yes" if not hit_by else "",
            "fastest_arm": fastest or "",
            "mean_stimuli_to_first_hit": (
                f"{means[fastest]:.1f}" if fastest else ""),
            "seeds_hit": seeds_hit.get(fastest, "") if fastest else "",
        })

    return rows


FIELDS = ["bin", "category", "n_arms_hit", "hit_by", "exclusive_to",
          "never_hit", "fastest_arm", "mean_stimuli_to_first_hit",
          "seeds_hit"]


def main() -> None:
    ap = argparse.ArgumentParser(
        description="Per-bin exclusivity table for an experiment directory.")
    ap.add_argument("exp_dir")
    ap.add_argument("--markdown", action="store_true",
                    help="also print the table as markdown")

    args = ap.parse_args()

    exp_dir = Path(args.exp_dir).resolve()

    if not (exp_dir / "runs").is_dir():
        sys.exit(f"no runs/ under {exp_dir}")

    runs = load_runs(exp_dir)

    if not runs:
        sys.exit(f"no metrics.json found under {exp_dir / 'runs'}")

    rows = build_rows(runs)

    out = exp_dir / "results" / "report"
    out.mkdir(parents=True, exist_ok=True)

    dest = out / "bin_exclusivity.csv"

    dest.write_text(
        "\n".join(
            [",".join(FIELDS)]
            + [",".join(str(row[f]) for f in FIELDS) for row in rows]
        ),
        encoding="utf-8",
    )

    exclusive = [r for r in rows if r["exclusive_to"]]
    never = [r for r in rows if r["never_hit"]]

    print(f" arms      : {', '.join(sorted(runs))}")
    print(f" bins      : {len(rows)}")
    print(f" exclusive : {len(exclusive)}"
          + (f"  ({', '.join(r['bin'] + '->' + r['exclusive_to'] for r in exclusive)})"
             if exclusive else ""))
    print(f" never hit : {len(never)}"
          + (f"  ({', '.join(r['bin'] for r in never)})" if never else ""))
    print(f"\n wrote {dest}")

    if args.markdown:
        print()
        print("| " + " | ".join(FIELDS) + " |")
        print("|" + "---|" * len(FIELDS))

        for row in rows:
            print("| " + " | ".join(str(row[f]) or "-" for f in FIELDS) + " |")


if __name__ == "__main__":
    main()
