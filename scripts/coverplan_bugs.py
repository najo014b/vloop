"""
Bug figures for a stimulus-length sweep: how many, and of what kind.

    python scripts/coverplan_bugs.py \
        --runs output/generic_runs/txn_n10 output/generic_runs/txn_n20 \
               output/generic_runs/txn_n50 output/generic_runs/txn_n80 \
               output/generic_runs/txn_n100 \
        --out output/experiments/txn_sweep_generic1/results

  fig_bugs        rate, composition and distinct defect classes
  bug_table.csv   the same numbers, per arm

Why the split by type matters
-----------------------------
The engine records two very different things as mismatches:

  output_mismatch         the DUT produced a value the golden model
                          disagrees with - a real functional finding
  dut_simulation_failure  the simulator aborted and produced NO output,
                          so nothing was compared at all

Counting them together reports an arm that crashed the simulator on
every stimulus as having "found a bug" every time. They are therefore
never summed here: the composition panel exists precisely so an arm made
entirely of aborts cannot be mistaken for a productive one.

Records come from mismatches.json, which the engine writes once at the
end of a run, so a directory whose live log has been truncated by a
re-run still yields its FINISHED run's bugs.
"""

from __future__ import annotations

import argparse
import collections
import csv
import json
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional

import matplotlib

matplotlib.use("Agg")

import matplotlib.pyplot as plt  # noqa: E402
import numpy as np  # noqa: E402

ROOT_DIR = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(Path(__file__).resolve().parent))

if str(ROOT_DIR / "verif") not in sys.path:
    sys.path.insert(0, str(ROOT_DIR / "verif"))

from coverplan_table import (  # noqa: E402
    collect,
    load_adapter_for,
    load_per_run_table,
)

# Aborts are drawn in a muted grey-red so they never read as a finding.
TYPE_COLOR = {
    "output_mismatch": "#c0392b",
    "dut_simulation_failure": "#9a9a9a",
}

TYPE_LABEL = {
    "output_mismatch": "output mismatch (DUT value disagrees with golden)",
    "dut_simulation_failure": "simulator abort (no DUT output produced)",
}

plt.rcParams.update({
    "font.size": 10,
    "font.family": "DejaVu Sans",
    "axes.grid": True,
    "grid.alpha": 0.25,
    "axes.spines.top": False,
    "axes.spines.right": False,
})


def defect_class(record: Dict[str, Any]) -> str:
    """
    ``<what failed>|<how>``, the cycle-independent defect identity.

    Mirrors scripts/run_strategy.py so a sweep run through either entry
    point classifies the same way. An abort names no field or bin, so it
    is bucketed as ``simulation_abort`` rather than ``unknown``.
    """

    kind = record.get("type", "unknown")

    if kind == "dut_simulation_failure":
        return f"simulation_abort|{kind}"

    failing = (
        record.get("assertion")
        or record.get("bin")
        or record.get("field")
        or "unknown"
    )

    return f"{failing}|{kind}"


def load_bugs(run_dir: Path) -> Optional[Dict[str, Any]]:
    """Mismatch records for one run, already classified."""

    path = Path(run_dir) / "mismatches.json"

    if not path.is_file():
        print(f" [!] no mismatches.json in {run_dir}")
        return None

    records = json.loads(path.read_text(encoding="utf-8"))

    by_type: collections.Counter = collections.Counter()
    by_class: collections.Counter = collections.Counter()
    by_field: collections.Counter = collections.Counter()
    stimuli_by_type: Dict[str, set] = collections.defaultdict(set)
    first_by_class: Dict[str, int] = {}

    for record in records:
        kind = record.get("type", "unknown")
        by_type[kind] += 1
        by_class[defect_class(record)] += 1

        if record.get("field"):
            by_field[record["field"]] += 1

        sid = record.get("stimulus_id")

        if sid:
            stimuli_by_type[kind].add(sid)

        cls = defect_class(record)
        generation = record.get("generation")

        if cls not in first_by_class and generation is not None:
            first_by_class[cls] = generation

    return {
        "records": len(records),
        "by_type": by_type,
        "by_class": by_class,
        "by_field": by_field,
        "stimuli_by_type": {k: len(v) for k, v in stimuli_by_type.items()},
        "first_generation_by_class": first_by_class,
    }


def save(figure, out_dir: Path, name: str) -> None:
    for suffix in ("png", "pdf"):
        figure.savefig(out_dir / f"{name}.{suffix}", dpi=200)

    plt.close(figure)
    print(f" wrote {out_dir / name}.png / .pdf")


def _kinds(arms: List[Dict[str, Any]]) -> List[str]:
    """Record types present, output mismatches first."""

    return sorted(
        {k for a in arms for k in a["bugs"]["by_type"]},
        key=lambda k: k != "output_mismatch",
    )


def _length_axis(axis, arms: List[Dict[str, Any]]) -> np.ndarray:
    x = np.arange(len(arms))
    axis.set_xticks(x)
    axis.set_xticklabels([str(a["length"]) for a in arms])
    axis.set_xlabel("Transactions per stimulus")
    return x


def _panel_rate(axis, arms: List[Dict[str, Any]]) -> None:
    """Mismatch records per 1000 simulated transactions, stacked by type."""

    x = _length_axis(axis, arms)
    bottom = np.zeros(len(arms))

    for kind in _kinds(arms):
        values = np.array([
            1000.0 * a["bugs"]["by_type"].get(kind, 0)
            / (a["transactions_simulated"] or 1)
            for a in arms
        ])

        axis.bar(
            x, values, 0.55, bottom=bottom,
            color=TYPE_COLOR.get(kind, "#777"),
            label=TYPE_LABEL.get(kind, kind),
        )
        bottom += values

    axis.set_ylabel("Mismatch records per 1000 transactions")


def _panel_composition(axis, arms: List[Dict[str, Any]]) -> None:
    """Share of mismatch records by type."""

    x = _length_axis(axis, arms)
    bottom = np.zeros(len(arms))

    for kind in _kinds(arms):
        share = np.array([
            100.0 * a["bugs"]["by_type"].get(kind, 0)
            / (a["bugs"]["records"] or 1)
            for a in arms
        ])

        axis.bar(
            x, share, 0.55, bottom=bottom,
            color=TYPE_COLOR.get(kind, "#777"),
            label=TYPE_LABEL.get(kind, kind),
        )

        for index, value in enumerate(share):
            if value >= 8:
                axis.text(
                    index, bottom[index] + value / 2, f"{value:.0f}%",
                    ha="center", va="center", fontsize=8,
                    color="white", fontweight="bold",
                )

        bottom += share

    axis.set_ylabel("Share of mismatch records (%)")
    axis.set_ylim(0, 100)


def _panel_classes(axis, arms: List[Dict[str, Any]]) -> None:
    """Distinct defect classes: functional classes plus the abort class."""

    x = _length_axis(axis, arms)

    real = np.array([
        sum(
            1 for cls in a["bugs"]["by_class"]
            if not cls.startswith("simulation_abort")
        )
        for a in arms
    ])
    aborts = np.array([
        sum(
            1 for cls in a["bugs"]["by_class"]
            if cls.startswith("simulation_abort")
        )
        for a in arms
    ])

    axis.bar(
        x, real, 0.55, color="#c0392b", label="functional defect classes",
    )
    axis.bar(
        x, aborts, 0.55, bottom=real,
        color="#9a9a9a", label="abort class",
    )

    for index, (r, a) in enumerate(zip(real, aborts)):
        axis.text(
            index, r + a + 0.06, str(r + a),
            ha="center", va="bottom", fontsize=9,
        )

    axis.set_ylabel("Distinct defect classes")
    axis.set_ylim(0, max(3.0, float((real + aborts).max()) + 1.0))
    axis.legend(frameon=False, fontsize=8, loc="upper left")


# (file stem, heading, drawing function). The heading is a panel title in
# the combined figure and the bold caption lead for the standalone ones.
PANELS = [
    ("fig_bugs_rate", "Findings per unit of DUT time", _panel_rate),
    ("fig_bugs_composition", "Composition: finding vs crash", _panel_composition),
    ("fig_bugs_classes", "Distinct defect classes", _panel_classes),
]


def plot_bugs(arms: List[Dict[str, Any]], out_dir: Path) -> None:
    """All three panels in one figure, titled."""

    figure, axes = plt.subplots(1, 3, figsize=(14, 4.4))

    for axis, (_, title, draw) in zip(axes, PANELS):
        draw(axis, arms)
        axis.set_title(title, loc="left", fontweight="bold")

    # The two type-stacked panels share one legend under the figure; the
    # classes panel keeps its own.
    handles, labels = axes[0].get_legend_handles_labels()
    figure.legend(
        handles, labels, frameon=False, fontsize=9,
        loc="lower center", ncol=len(_kinds(arms)),
        bbox_to_anchor=(0.5, -0.02),
    )

    figure.suptitle(
        "A simulator abort is not a bug found",
        x=0.01, ha="left", fontweight="bold", fontsize=11,
    )
    figure.tight_layout(rect=(0, 0.07, 1, 0.93))
    save(figure, out_dir, "fig_bugs")


def plot_bugs_split(arms: List[Dict[str, Any]], out_dir: Path) -> None:
    """
    The three panels as standalone, untitled figures.

    Headings move to the LaTeX captions (write_captions), where they can
    carry the qualification a figure title cannot.
    """

    for name, _, draw in PANELS:
        stacked_by_type = draw is not _panel_classes

        figure, axis = plt.subplots(
            figsize=(5.6, 4.5 if stacked_by_type else 3.9),
        )
        draw(axis, arms)

        if stacked_by_type:
            # Below the plot: these bars fill the axis height, so an inside
            # legend would sit on top of data.
            handles, labels = axis.get_legend_handles_labels()
            figure.legend(
                handles, labels, frameon=False, fontsize=8,
                loc="lower center", ncol=1, bbox_to_anchor=(0.5, 0.0),
            )
            figure.tight_layout(rect=(0, 0.13, 1, 1))
        else:
            figure.tight_layout()

        save(figure, out_dir, name)


def write_captions(arms: List[Dict[str, Any]], out_dir: Path) -> None:
    """LaTeX figure blocks for the standalone figures, numbers from data."""

    def functional_rate(arm: Dict[str, Any]) -> float:
        return (
            1000.0 * arm["bugs"]["by_type"].get("output_mismatch", 0)
            / (arm["transactions_simulated"] or 1)
        )

    first, last = arms[0], arms[-1]

    aborting = [
        (
            a["length"],
            100.0 * a["bugs"]["stimuli_by_type"].get("dut_simulation_failure", 0)
            / (a["stimuli_executed"] or 1),
        )
        for a in arms
        if a["bugs"]["stimuli_by_type"].get("dut_simulation_failure", 0)
    ]

    abort_text = ""

    if aborting:
        abort_text = (
            "; measured by stimuli instead, "
            + ", ".join(f"{share:.1f}\\% at $N={n}$" for n, share in aborting)
            + " aborted the simulator"
        )

    captions = {
        "fig_bugs_rate": (
            "Mismatch records per 1000 simulated transactions at each "
            "stimulus length $N$, split into output mismatches (the DUT "
            "drove a value the golden model disagrees with) and simulator "
            "aborts (no DUT output was produced). Output-mismatch records "
            f"fall from {functional_rate(first):.1f} at $N={first['length']}$ "
            f"to {functional_rate(last):.1f} at $N={last['length']}$."
        ),
        "fig_bugs_composition": (
            "Share of mismatch records that are output mismatches or "
            "simulator aborts. A share of records understates aborts, "
            "because an aborted stimulus yields a single record while a "
            f"completed one yields many{abort_text}."
        ),
        "fig_bugs_classes": (
            "Number of distinct defect classes found at each stimulus "
            "length, split into functional classes (output mismatches on a "
            "named signal) and the simulator-abort class."
        ),
    }

    blocks = []

    for name, heading, _ in PANELS:
        label = "fig:" + name[len("fig_"):].replace("_", "-")
        blocks.append(
            "\\begin{figure}[htp]\n"
            "  \\centering\n"
            f"  \\includegraphics[width=0.62\\linewidth]{{{name}.pdf}}\n"
            f"  \\caption{{\\textbf{{{heading}.}} {captions[name]}}}\n"
            f"  \\label{{{label}}}\n"
            "\\end{figure}\n"
        )

    path = out_dir / "fig_bugs_captions.tex"
    path.write_text("\n".join(blocks), encoding="utf-8")
    print(f" wrote {path}")


def write_table(arms: List[Dict[str, Any]], out_dir: Path) -> None:
    classes = sorted({
        cls for a in arms for cls in a["bugs"]["by_class"]
    })

    header = [
        "num_transactions", "stimuli_executed", "transactions_simulated",
        "mismatch_records", "output_mismatch", "dut_simulation_failure",
        "stimuli_with_output_mismatch", "stimuli_with_abort",
        "records_per_1000_txn", "functional_records_per_1000_txn",
        "distinct_defect_classes", "functional_defect_classes",
    ] + [f"class:{c}" for c in classes]

    rows = [header]

    for arm in arms:
        bugs = arm["bugs"]
        txns = arm["transactions_simulated"] or 1
        functional = bugs["by_type"].get("output_mismatch", 0)

        rows.append([
            str(arm["length"]),
            str(arm["stimuli_executed"]),
            str(arm["transactions_simulated"]),
            str(bugs["records"]),
            str(functional),
            str(bugs["by_type"].get("dut_simulation_failure", 0)),
            str(bugs["stimuli_by_type"].get("output_mismatch", 0)),
            str(bugs["stimuli_by_type"].get("dut_simulation_failure", 0)),
            f"{1000.0 * bugs['records'] / txns:.2f}",
            f"{1000.0 * functional / txns:.2f}",
            str(len(bugs["by_class"])),
            str(sum(
                1 for c in bugs["by_class"]
                if not c.startswith("simulation_abort")
            )),
        ] + [str(bugs["by_class"].get(c, 0)) for c in classes])

    path = out_dir / "bug_table.csv"

    with path.open("w", encoding="utf-8", newline="") as handle:
        csv.writer(handle).writerows(rows)

    print(f" wrote {path}")


def main() -> None:
    ap = argparse.ArgumentParser(
        description="Bug/mismatch figures for a num_transactions sweep.")
    ap.add_argument("--runs", nargs="+", required=True, metavar="RUN_DIR")
    ap.add_argument("--out", required=True)
    ap.add_argument("--dut", default="duts/fifo")
    ap.add_argument("--per-run-table", default=None)
    args = ap.parse_args()

    adapter = load_adapter_for(args.dut)

    table_path = (
        Path(args.per_run_table) if args.per_run_table
        else Path(args.out) / "per_run_table.csv"
    )

    data = collect(
        [Path(p) for p in args.runs],
        adapter,
        load_per_run_table(table_path),
    )

    if not data:
        ap.error("no usable run directories")

    # mismatches.json is keyed to the run directory, so pair it back up by
    # stimulus length.
    by_length = {
        int(json.loads(
            (Path(p) / "run_config.json").read_text(encoding="utf-8")
        )["num_transactions"]): Path(p)
        for p in args.runs
        if (Path(p) / "run_config.json").is_file()
    }

    arms = []

    for arm in data["arms"]:
        run_dir = by_length.get(arm["length"])

        if run_dir is None:
            continue

        bugs = load_bugs(run_dir)

        if bugs is None:
            continue

        arm["bugs"] = bugs
        arms.append(arm)

    if not arms:
        ap.error("no runs had a mismatches.json")

    out_dir = Path(args.out).resolve()
    out_dir.mkdir(parents=True, exist_ok=True)

    plot_bugs(arms, out_dir)
    plot_bugs_split(arms, out_dir)
    write_captions(arms, out_dir)
    write_table(arms, out_dir)

    print()
    for arm in arms:
        bugs = arm["bugs"]
        functional = bugs["by_type"].get("output_mismatch", 0)
        aborts = bugs["by_type"].get("dut_simulation_failure", 0)
        print(
            f" n={arm['length']:<5} records={bugs['records']:<6} "
            f"functional={functional:<6} aborts={aborts:<5} "
            f"classes={len(bugs['by_class'])}"
            + ("   <-- no functional findings" if functional == 0 else "")
        )


if __name__ == "__main__":
    main()
