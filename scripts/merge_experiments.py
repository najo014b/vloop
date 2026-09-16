"""
Merge several experiment directories into one analysable directory.

``analyze.py`` compares the arms it finds inside a single experiment
directory, and groups them by the ``strategy`` field recorded in each
``metrics.json`` - not by the directory name (``analyze.py:load_runs``).
So two sweeps that differ only in seeding (``--seed-mode pattern`` vs
``--use-llm``) land in separate directories and can never appear on the
same plot: each analysis run sees one sweep's arms and nothing else.

This script copies the runs of several sweeps into one directory, tagging
each arm with the label of the sweep it came from, so ``ga`` from the
pattern sweep becomes ``ga_pattern`` and ``ga`` from the LLM sweep becomes
``ga_llm``. Both then appear as distinct arms in one ``analyze.py`` pass:
one coverage plot, one summary table, and Mann-Whitney between them.

Nothing is modified in place - the source sweeps are left untouched.

Usage
-----
    python scripts/merge_experiments.py \
        --out output/experiments/merged_seeding \
        pattern=output/experiments/exp_20260905_101500 \
        random=output/experiments/exp_20260905_143000 \
        llm=output/experiments/exp_20260905_190000

    python scripts/analyze.py output/experiments/merged_seeding

Each positional argument is ``<label>=<exp_dir>``. Labels become the arm
suffix, so keep them short: they end up on plot legends and table rows.
"""
from __future__ import annotations

import argparse
import json
import shutil
import sys
from pathlib import Path
from typing import Dict, List, Tuple


def parse_source(token: str) -> Tuple[str, Path]:
    """Split a ``label=path`` argument, or exit with a usage error."""

    if "=" not in token:
        sys.exit(f"expected <label>=<exp_dir>, got: {token}")

    label, _, raw = token.partition("=")
    label = label.strip()

    if not label:
        sys.exit(f"empty label in: {token}")

    path = Path(raw.strip()).resolve()

    if not (path / "runs").is_dir():
        sys.exit(f"no runs/ under {path}")

    return label, path


def merge_one(
    label: str,
    src: Path,
    out: Path,
    bare: bool = False,
) -> Tuple[int, List[str]]:
    """Copy one sweep's runs into ``out``, suffixing every arm with ``label``.

    ``bare`` leaves this sweep's arm names untouched. analyze.py hardcodes
    ``"ga"`` as the Mann-Whitney reference arm, so unless one sweep keeps
    its original names there is no ``ga`` in the merged tree and every
    significance table is silently dropped.

    Returns the number of runs copied and the arm names produced.
    """

    copied = 0
    arms: List[str] = []

    for metrics_path in sorted((src / "runs").glob("*/seed_*/metrics.json")):
        data = json.loads(metrics_path.read_text(encoding="utf-8"))

        arm = data["strategy"] if bare else f"{data['strategy']}_{label}"
        seed_dir = metrics_path.parent

        dest = out / "runs" / arm / seed_dir.name
        dest.mkdir(parents=True, exist_ok=True)

        # The arm name analyze.py groups on lives inside the file, so the
        # copy has to carry the renamed strategy - copying the directory
        # alone would merge both sweeps back into one arm.
        data["strategy"] = arm
        data["source_experiment"] = src.name
        data["source_strategy"] = metrics_path.parent.parent.name

        (dest / "metrics.json").write_text(
            json.dumps(data, indent=2), encoding="utf-8")

        # bin_success_rates.json is per-run context; carry it when present
        # so the merged tree stays self-describing.
        sidecar = seed_dir / "bin_success_rates.json"

        if sidecar.exists():
            shutil.copy2(sidecar, dest / sidecar.name)

        copied += 1

        if arm not in arms:
            arms.append(arm)

    return copied, arms


def main() -> None:
    ap = argparse.ArgumentParser(
        description="Merge experiment directories for a single analysis pass.")
    ap.add_argument("sources", nargs="+", metavar="LABEL=EXP_DIR",
                    help="one or more <label>=<experiment dir> pairs")
    ap.add_argument("--out", required=True,
                    help="destination directory (created if absent)")
    ap.add_argument("--force", action="store_true",
                    help="overwrite --out if it already exists")
    ap.add_argument("--reference", default=None, metavar="LABEL",
                    help="keep this source's arm names unsuffixed, so its "
                         "'ga' stays 'ga'. analyze.py uses the literal arm "
                         "name 'ga' as its Mann-Whitney reference; without "
                         "this every significance table in the merged tree "
                         "is dropped. Comparisons then read ga vs ga_<other>.")

    args = ap.parse_args()

    out = Path(args.out).resolve()

    if out.exists():
        if not args.force:
            sys.exit(f"{out} exists; pass --force to overwrite")
        shutil.rmtree(out)

    out.mkdir(parents=True)

    sources = [parse_source(token) for token in args.sources]

    provenance: Dict[str, str] = {}
    total = 0

    labels = [label for label, _ in sources]

    if args.reference and args.reference not in labels:
        sys.exit(f"--reference {args.reference} is not one of: "
                 f"{', '.join(labels)}")

    for label, src in sources:
        copied, arms = merge_one(
            label, src, out, bare=(label == args.reference))

        if not copied:
            print(f"  [warn] {src} produced no metrics.json")

        provenance[label] = str(src)
        total += copied

        print(f"  {label:10s} <- {src.name}  "
              f"{copied} runs, arms: {', '.join(arms) or '(none)'}")

    # Keep each source's config.json so the merged tree still records the
    # parameters every arm was produced under.
    configs = {}

    for label, src in sources:
        config = src / "config.json"

        if config.exists():
            configs[label] = json.loads(config.read_text(encoding="utf-8"))

    (out / "config.json").write_text(json.dumps({
        "merged_from": provenance,
        "reference_label": args.reference,
        "source_configs": configs,
    }, indent=2), encoding="utf-8")

    print(f"\n merged {total} runs into {out}")
    print(f" now run: python scripts/analyze.py {out}")


if __name__ == "__main__":
    main()
