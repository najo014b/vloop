"""
Three figures for a stimulus-length sweep.

    python scripts/coverplan_figures.py \
        --runs output/generic_runs/txn_n10 output/generic_runs/txn_n20 \
               output/generic_runs/txn_n50 output/generic_runs/txn_n80 \
               output/generic_runs/txn_n100 \
        --out output/experiments/txn_sweep_generic1/results

  fig_reachability  what each length could reach vs what it covered
  fig_hitrate       per-bin hit rate by category, across lengths
  fig_cost          transactions spent before the bins were covered

Every number AND every annotation position is derived from the runs via
coverplan_table.collect(), the same data the LaTeX table is built from -
so the two cannot disagree, and neither goes stale when the sweep is
re-run with different lengths.

Each figure is written as PNG (for drafts) and PDF (for LaTeX).
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path
from typing import Any, Dict

import matplotlib

matplotlib.use("Agg")

import matplotlib.pyplot as plt  # noqa: E402
import numpy as np  # noqa: E402

ROOT_DIR = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(Path(__file__).resolve().parent))

from coverplan_table import (  # noqa: E402
    CATEGORY_ORDER,
    collect,
    load_adapter_for,
    load_categories,
    load_per_run_table,
)

CAT_COLOR = {
    "basic": "#5a9e5a",
    "state_aware": "#4f86c6",
    "corner_case": "#c0392b",
}

CAT_TITLE = {
    "basic": "Basic bins",
    "state_aware": "State-aware bins",
    "corner_case": "Corner-case bins",
}

plt.rcParams.update({
    "font.size": 10,
    "font.family": "DejaVu Sans",
    "axes.grid": True,
    "grid.alpha": 0.25,
    "axes.spines.top": False,
    "axes.spines.right": False,
})


def save(figure, out_dir: Path, name: str) -> None:
    for suffix in ("png", "pdf"):
        figure.savefig(out_dir / f"{name}.{suffix}", dpi=200)

    plt.close(figure)
    print(f" wrote {out_dir / name}.png / .pdf")


def plot_reachability(data: Dict[str, Any], out_dir: Path) -> None:
    """Stacked bars: reachable-and-covered, plus what was out of reach."""

    arms = data["arms"]
    lengths = data["lengths"]
    total = data["total"]
    min_full = data["min_full"]

    covered = np.array([a["covered"] for a in arms])
    unreachable = np.array([a["unreachable"] for a in arms])

    x = np.arange(len(arms))

    figure, axis = plt.subplots(figsize=(7, 4.2))

    axis.bar(x, covered, 0.55, label="reachable and covered", color="#4f86c6")
    axis.bar(
        x, unreachable, 0.55, bottom=covered,
        label="unreachable at this length",
        color="#e8e8e8", edgecolor="#b0b0b0", hatch="//",
    )

    for index, (hit, miss) in enumerate(zip(covered, unreachable)):
        axis.text(
            index, hit / 2, str(hit),
            ha="center", va="center", color="white", fontweight="bold",
        )

        if miss:
            axis.text(
                index, hit + miss / 2, str(miss),
                ha="center", va="center", color="#777",
            )

    # The cliff sits between the last capped length and the first
    # uncapped one, wherever that falls.
    capped = [i for i, a in enumerate(arms) if a["unreachable"] > 0]

    if capped and capped[-1] + 1 < len(arms):
        boundary = capped[-1] + 0.5
        axis.axvline(boundary, color="#c0392b", ls="--", lw=1.8)
        # Stated as the probe's measured threshold, matching the table's
        # caption: it bounds the true minimum from above rather than
        # being it.
        axis.text(
            boundary + 0.08, total * 0.94,
            f"every bin first reachable\nat {min_full} transactions",
            color="#c0392b", fontsize=9, va="top",
        )

    axis.set_xticks(x)
    axis.set_xticklabels([str(n) for n in lengths])
    axis.set_xlabel("Transactions per stimulus")
    axis.set_ylabel(f"Coverage bins (of {total})")
    axis.set_ylim(0, total * 1.13)
    axis.set_title(
        f"Short stimuli cannot reach "
        f"{max(a['unreachable'] for a in arms)} of the {total} bins",
        loc="left", fontweight="bold",
    )
    axis.legend(frameon=False, loc="lower right", fontsize=9)

    figure.tight_layout()
    save(figure, out_dir, "fig_reachability")


def _place_labels(axis, endpoints, color, gap: float = 5.0) -> None:
    """
    Write one label per line end, pushed apart so none overlap.

    ``endpoints`` is [(y, x, text)]. Labels are spread upward from the
    lowest, each kept at least ``gap`` data units from the last, and any
    label moved off its own point gets a short leader line so it stays
    attached to the right curve.
    """

    if not endpoints:
        return

    placed = 0.0

    for y, x, text in sorted(endpoints):
        target = y if y >= placed + gap else placed + gap
        placed = target

        axis.annotate(
            text,
            xy=(x, y),
            xytext=(6, 0),
            textcoords="offset points",
            fontsize=8,
            color=color,
            va="center",
        ) if abs(target - y) < 0.1 else axis.annotate(
            text,
            xy=(x, y),
            xytext=(x + 0.04 * (axis.get_xlim()[1] - axis.get_xlim()[0]), target),
            fontsize=8,
            color=color,
            va="center",
            arrowprops=dict(
                arrowstyle="-", color=color, lw=0.7, alpha=0.6,
                shrinkA=0, shrinkB=2,
            ),
        )


def _bins_by_category(adapter) -> Dict[str, list]:
    categories = load_categories()
    by_category: Dict[str, list] = {c: [] for c in CATEGORY_ORDER}

    for bin_id in adapter.all_bins:
        category = categories.get(bin_id, {}).get("category", "basic")
        by_category.setdefault(category, []).append(bin_id)

    return by_category


def _draw_category(axis, category: str, bin_ids, arms, lengths) -> None:
    """One category's per-bin hit-rate lines on ``axis``.

    Shared by the combined three-panel figure and the three standalone
    figures, so the two presentations can never draw the data differently.
    """

    span = lengths.max() - lengths.min()
    endpoints = []

    for bin_id in bin_ids:
        values = np.array(
            [
                np.nan if arm["rates"][bin_id] is None
                else arm["rates"][bin_id]
                for arm in arms
            ],
            dtype=float,
        )

        if np.all(np.isnan(values)):
            continue

        axis.plot(
            lengths, values, marker="o", ms=4.5, lw=1.8,
            color=CAT_COLOR[category], alpha=0.75,
        )

        live = np.where(~np.isnan(values))[0]

        endpoints.append(
            (float(values[live[-1]]), float(lengths[live[-1]]), bin_id)
        )

        # Hollow ring marks the shortest length at which this bin
        # can fire at all.
        if live[0] > 0:
            axis.plot(
                lengths[live[0]], values[live[0]],
                marker="o", ms=9, mfc="none",
                mec=CAT_COLOR[category], mew=1.5,
            )

    # Bins that end on the same value would otherwise stack their labels
    # on top of each other - B2/B3/B8 land within a point of one another.
    _place_labels(axis, endpoints, CAT_COLOR[category])

    axis.set_xlabel("Transactions per stimulus")
    axis.set_xticks(lengths)
    axis.set_xlim(0, lengths.max() + 0.18 * span)
    axis.set_ylim(0, 108)


def plot_hitrate_split(data: Dict[str, Any], adapter, out_dir: Path) -> None:
    """
    The hit-rate figure as three standalone figures, one per category.

    For a Results section each category makes its own point - basic bins
    are flat, state-aware bins are mostly saturated, corner-case bins only
    appear past the reachability ceiling and then climb - so each gets a
    figure that can be placed next to the paragraph that makes that point.
    """

    arms = data["arms"]
    lengths = np.array(data["lengths"], dtype=float)
    by_category = _bins_by_category(adapter)

    for category in [c for c in CATEGORY_ORDER if by_category.get(c)]:
        bin_ids = by_category[category]

        figure, axis = plt.subplots(figsize=(5.6, 3.9))
        _draw_category(axis, category, bin_ids, arms, lengths)

        axis.set_ylabel("Hit rate (% of stimuli)")
        axis.set_title(
            f"{CAT_TITLE.get(category, category)}: "
            f"{', '.join(bin_ids)}",
            loc="left", fontsize=10.5, color=CAT_COLOR[category],
            fontweight="bold",
        )

        capped = [
            b for b in bin_ids
            if any(arm["rates"][b] is None for arm in arms)
        ]

        if capped:
            first = min(
                arm["length"] for arm in arms
                if all(arm["rates"][b] is not None for b in capped)
            )
            import textwrap

            # Wrapped: a standalone figure is narrow, and an unwrapped
            # note ran past the right edge of the saved image.
            figure.text(
                0.01, 0.015,
                textwrap.fill(
                    f"{', '.join(capped)} cannot fire below N = {first} in "
                    "this sweep (no point drawn); the hollow marker is the "
                    "first length at which each can fire.",
                    width=88,
                ),
                fontsize=8, color="#777", ha="left", va="bottom",
            )
            figure.tight_layout(rect=(0, 0.1, 1, 1))
        else:
            figure.tight_layout()

        save(figure, out_dir, f"fig_hitrate_{category}")


def plot_hitrate(data: Dict[str, Any], adapter, out_dir: Path) -> None:
    """One panel per bin category; a hollow marker is a bin's first length."""

    arms = data["arms"]
    lengths = np.array(data["lengths"], dtype=float)
    by_category = _bins_by_category(adapter)
    present = [c for c in CATEGORY_ORDER if by_category.get(c)]

    figure, axes = plt.subplots(
        1, len(present), figsize=(3.7 * len(present), 3.8), sharey=True,
    )

    if len(present) == 1:
        axes = [axes]

    for axis, category in zip(axes, present):
        _draw_category(axis, category, by_category[category], arms, lengths)
        axis.set_title(
            CAT_TITLE.get(category, category),
            fontsize=10, color=CAT_COLOR[category], fontweight="bold",
        )

    axes[0].set_ylabel("Hit rate (% of stimuli)")

    # Figure-level note rather than an axes annotation: inside the panel
    # it lands on whichever curve happens to run low.
    if any(arm["unreachable"] for arm in arms):
        figure.text(
            0.01, 0.015,
            "Hollow marker: the shortest length at which that bin can fire "
            "at all. Bins absent from a panel's left edge were unreachable "
            "there, not missed.",
            fontsize=8, color="#777", ha="left",
        )

    figure.suptitle(
        "Longer stimuli raise the hit rate of the hard bins, "
        "not the easy ones",
        x=0.01, ha="left", fontweight="bold", fontsize=11,
    )
    figure.tight_layout(rect=(0, 0.05, 1, 0.93))
    save(figure, out_dir, "fig_hitrate")


def _safe_max(*series) -> float:
    """Largest finite value across the given arrays; 0.0 if there is none."""

    values = np.concatenate([np.asarray(s, dtype=float).ravel() for s in series])
    finite = values[np.isfinite(values)]

    return float(finite.max()) if finite.size else 0.0


def plot_cost(data: Dict[str, Any], out_dir: Path) -> None:
    """Transactions simulated before the bins were covered."""

    arms = data["arms"]
    lengths = np.array(data["lengths"], dtype=float)
    common = data["common"]
    min_full = data["min_full"]

    # Only the lengths that can reach the WHOLE plan. At a capped length
    # "every reachable bin" is a smaller target - 7 bins, not 12 - so
    # drawing it as one continuous series would put two different
    # questions on the same line and invite reading the cheap left-hand
    # end as better performance.
    to_reachable = np.array(
        [
            np.nan
            if (
                a["unreachable"] > 0
                or a["transactions_to_reachable"] is None
            )
            else a["transactions_to_reachable"]
            for a in arms
        ],
        dtype=float,
    )

    to_common = np.array(
        [
            np.nan if a["transactions_to_common"] is None
            else a["transactions_to_common"]
            for a in arms
        ],
        dtype=float,
    )

    figure, axis = plt.subplots(figsize=(7, 4.2))

    axis.plot(
        lengths, to_reachable, marker="o", lw=2, color="#c0392b",
        label=f"to cover the full plan (all {data['total']} bins)",
    )
    axis.plot(
        lengths, to_common, marker="s", lw=2, ls="--", color="#4f86c6",
        label=f"to cover the {common} always-reachable bins",
    )

    for x, y in zip(lengths, to_reachable):
        if not np.isnan(y):
            axis.annotate(
                f"{int(y)}", (x, y),
                textcoords="offset points", xytext=(0, 9),
                ha="center", fontsize=9, color="#c0392b",
            )

    # The red series is now absent at capped lengths, so the plot's
    # vertical extent has to consider both curves.
    ceiling = _safe_max(to_reachable, to_common)
    span = lengths.max() - lengths.min()

    # Shade the lengths where the full plan is out of reach.
    capped = [a for a in arms if a["unreachable"] > 0]

    if capped and min_full is not None:
        band_left = lengths.min() - 0.1 * span
        axis.axvspan(band_left, min_full, color="#e8e8e8", alpha=0.6)

        # Both curves run low inside the band and the legend sits at the
        # top, so the label goes in the gap between them - measured from
        # the curves rather than set at a fixed height, which collided as
        # soon as the shortest arm was added back.
        inside = lengths <= min_full

        highest = (
            _safe_max(to_reachable[inside], to_common[inside])
            if inside.any()
            else 0.0
        )

        axis.text(
            (band_left + min_full) / 2,
            (highest + ceiling) / 2,
            "full coverage\nimpossible here",
            fontsize=9, color="#777",
            ha="center", va="center",
        )

    # Cheapest full coverage: fewest transactions among the arms that
    # could reach the whole plan.
    full = [
        (a["transactions_to_reachable"], index)
        for index, a in enumerate(arms)
        if a["unreachable"] == 0 and a["transactions_to_reachable"] is not None
    ]

    if full:
        best_cost, best_index = min(full)
        axis.annotate(
            "cheapest full coverage",
            (lengths[best_index], best_cost),
            xytext=(lengths[best_index] + 0.1 * span, best_cost + 0.22 * ceiling),
            fontsize=9, color="#2b5e2b",
            arrowprops=dict(arrowstyle="->", color="#2b5e2b", lw=1.4),
        )

    axis.set_xticks(lengths)
    axis.set_xlabel("Transactions per stimulus")
    axis.set_ylabel("Transactions to all reachable bins")
    axis.set_xlim(lengths.min() - 0.1 * span, lengths.max() + 0.12 * span)

    # No title: the takeaway belongs in the LaTeX caption, where it can be
    # qualified (single seed), not baked into the figure as a claim.
    axis.legend(frameon=False, fontsize=9, loc="upper left")

    figure.tight_layout()
    save(figure, out_dir, "fig_cost")


def main() -> None:
    ap = argparse.ArgumentParser(
        description="Figures for a num_transactions sweep.")
    ap.add_argument("--runs", nargs="+", required=True, metavar="RUN_DIR")
    ap.add_argument("--out", required=True,
                    help="Directory to write the figures into.")
    ap.add_argument("--dut", default="duts/fifo")
    ap.add_argument("--per-run-table", default=None,
                    help="Defaults to <out>/per_run_table.csv. See "
                         "coverplan_table.py.")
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

    out_dir = Path(args.out).resolve()
    out_dir.mkdir(parents=True, exist_ok=True)

    plot_reachability(data, out_dir)
    plot_hitrate(data, adapter, out_dir)
    plot_hitrate_split(data, adapter, out_dir)
    plot_cost(data, out_dir)


if __name__ == "__main__":
    main()
