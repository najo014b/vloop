"""
Aggregate and plot a stimulus-length sweep (num_transactions).

    python scripts/analyze_transactions.py output/experiments/txn_sweep

Reads every runs/n<N>/seed_<k>/metrics.json under the sweep directory and
writes tables + figures into <sweep>/results/.

Why this is not scripts/analyze.py
----------------------------------
analyze.py compares *strategies* at a fixed budget, and groups arms by
metrics["strategy"] - every arm of this sweep is "ga", so it would collapse
them into one. More importantly, num_transactions changes the UNIT of the
budget: N stimuli of 100 transactions is 10x the DUT time of N stimuli of
10. So every comparison here is reported twice, per stimulus and per
transaction simulated, and the two can rank the lengths oppositely.

The reachability ceiling
------------------------
An internal counter moves by at most one step per transaction, so a bin at
"count == DEPTH" is unreachable in fewer than DEPTH+1 transactions no
matter how long the search runs. Those bins are not misses; they were never
on the table. The ceiling is measured here (not assumed) by running
best-case stimuli of each length through the golden model, and every
coverage number is reported against it as well as against all bins.
"""

from __future__ import annotations

import argparse
import json
import re
import statistics
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

import matplotlib

matplotlib.use("Agg")

import matplotlib.pyplot as plt  # noqa: E402
import numpy as np  # noqa: E402

ROOT_DIR = Path(__file__).resolve().parents[1]

# run_strategy.py resolves the DUT package with verif/ on sys.path.
if str(ROOT_DIR / "verif") not in sys.path:
    sys.path.insert(0, str(ROOT_DIR / "verif"))

# ----------------------------------------------------------------------
# Loading
# ----------------------------------------------------------------------

def from_run_generic(run_dir: Path) -> Optional[Dict[str, Any]]:
    """
    Build a metrics-shaped record from a verif/run_generic.py run.

    run_generic.py writes no metrics.json - it has its own artefacts - but
    every number this analysis needs is already in them:
    ``run_config.json`` carries the stimulus length and loop shape, and
    ``live_events.jsonl`` carries one ``stimulus_evaluated`` event per
    stimulus with that stimulus's per-bin hits, which is the same
    granularity run_strategy.py's coverage_curve records. So the curve is
    reconstructed rather than requiring run_generic to duplicate a second
    results schema.
    """

    config_path = run_dir / "run_config.json"
    events_path = run_dir / "live_events.jsonl"

    if not config_path.is_file() or not events_path.is_file():
        return None

    config = json.loads(config_path.read_text(encoding="utf-8"))

    covered: set = set()
    curve: List[List[int]] = []
    executed = 0
    mismatch_records = 0
    bugs_found = 0
    first_bug_at: Optional[int] = None
    all_bins: List[str] = []

    with events_path.open(encoding="utf-8") as handle:
        for line in handle:
            try:
                event = json.loads(line)
            except ValueError:
                continue

            if event.get("event") != "stimulus_evaluated":
                continue

            hits = event.get("hits") or {}

            if not all_bins:
                all_bins = list(hits)

            executed += 1
            covered |= {b for b, hit in hits.items() if hit}
            curve.append([executed, len(covered)])

            # `mismatches` is a count in some engine versions and a list
            # in others; both mean "this stimulus misbehaved".
            raw = event.get("mismatches")
            count = len(raw) if isinstance(raw, list) else int(raw or 0)

            if count:
                mismatch_records += count
                bugs_found += 1

                if first_bug_at is None:
                    first_bug_at = executed

    if not curve:
        return None

    total = config.get("total_bins") or len(all_bins) or len(covered)

    report_path = run_dir / "bin_coverage_report.json"
    uncovered: List[str] = []

    if report_path.is_file():
        report = json.loads(report_path.read_text(encoding="utf-8"))
        uncovered = report.get("uncovered_bins", [])
    else:
        uncovered = [b for b in all_bins if b not in covered]

    return {
        "source": "run_generic",
        "strategy": "engine",
        "seed": config.get("seed", 0),
        "dut": config.get("dut"),
        "num_transactions": config["num_transactions"],
        "transactions_simulated": executed * config["num_transactions"],
        "population_size": config.get("stimuli_per_cycle"),
        "generations": config.get("cycles"),
        "cycles": config.get("cycles"),
        "stimuli_per_cycle": config.get("stimuli_per_cycle"),
        "max_target_bins": config.get("max_target_bins"),
        "stimuli_executed": executed,
        "coverage_curve": curve,
        "final_coverage_pct": round(100.0 * len(covered) / total, 2) if total else 0.0,
        "zero_hit_bins": uncovered,
        "bin_category": {b: "basic" for b in (all_bins or sorted(covered))},
        "bugs_found": bugs_found,
        "mismatch_records": mismatch_records,
        "first_bug_at": first_bug_at,
        # run_generic.py does not wrap the generator in
        # scripts/llm_instrument.py, so there are no request or token
        # counts to report for these runs.
        "llm_usage": None,
        "llm_validity": None,
        "wall_clock_per_generation": None,
        "stopped_early": None,
        "distinct_defect_classes": None,
    }


def load_run_dirs(
    run_dirs: Sequence[Path],
) -> Dict[int, List[Dict[str, Any]]]:
    """
    {num_transactions: [one record per run]} for explicitly named dirs.

    Lets a run_generic.py sweep be analysed where it already sits, under
    output/generic_runs/<name>/ - copying those trees together first
    means duplicating a per-stimulus simulator working directory for
    every stimulus of every arm.
    """

    runs: Dict[int, List[Dict[str, Any]]] = {}

    for run_dir in run_dirs:
        run_dir = Path(run_dir).resolve()

        if not run_dir.is_dir():
            print(f" [!] not a directory, skipped: {run_dir}")
            continue

        record = from_run_generic(run_dir)

        if record is None:
            metrics = run_dir / "metrics.json"

            if metrics.is_file():
                record = json.loads(metrics.read_text(encoding="utf-8"))

        if record is None or record.get("num_transactions") is None:
            print(
                f" [!] no run_config.json or metrics.json with a stimulus "
                f"length, skipped: {run_dir}"
            )
            continue

        runs.setdefault(
            int(record["num_transactions"]),
            [],
        ).append(record)

    for arm in runs.values():
        arm.sort(key=lambda d: d.get("seed", 0))

    return runs


def load_runs(sweep_dir: Path) -> Dict[int, List[Dict[str, Any]]]:
    """
    {num_transactions: [one record per seed]} for every completed run.

    Accepts both layouts: scripts/run_strategy.py's metrics.json, and
    verif/run_generic.py's own artefacts.
    """

    runs: Dict[int, List[Dict[str, Any]]] = {}
    legacy: List[Path] = []

    for path in sorted((sweep_dir / "runs").glob("*/seed_*/run_config.json")):
        record = from_run_generic(path.parent)

        if record is None:
            continue

        runs.setdefault(int(record["num_transactions"]), []).append(record)

    for path in sorted((sweep_dir / "runs").glob("*/seed_*/metrics.json")):
        data = json.loads(path.read_text(encoding="utf-8"))

        length = data.get("num_transactions")

        if length is None:
            # Written before run_strategy.py recorded the length. Fall back
            # to the arm directory name (runs/n80/seed_0), and say so - the
            # alternative is silently mixing lengths into one series.
            match = re.fullmatch(r"n(\d+)", path.parent.parent.name)

            if match is None:
                legacy.append(path)
                continue

            length = int(match.group(1))
            data["num_transactions"] = length
            data.setdefault(
                "transactions_simulated",
                data["stimuli_executed"] * length,
            )
            legacy.append(path)

        runs.setdefault(int(length), []).append(data)

    for arm in runs.values():
        arm.sort(key=lambda d: d["seed"])

    if legacy:
        print(
            f" [!] {len(legacy)} run(s) had no num_transactions in "
            "metrics.json; length taken from the directory name. "
            "Re-run with the current run_strategy.py to record it."
        )

    return runs

# ----------------------------------------------------------------------
# Reachability ceiling
# ----------------------------------------------------------------------

def _txn(schema, cycle: int, **overrides: int) -> Dict[str, int]:
    """An idle transaction with the named fields overridden."""

    txn = {field.name: field.low for field in schema.fields}
    txn["cycle"] = cycle
    txn.update(overrides)
    return txn


def _templates(adapter, length: int) -> List[List[Dict[str, int]]]:
    """
    Best-case stimuli of exactly ``length`` transactions.

    Built from the DUT's own declarations: COUNTERS names the field that
    drives each internal counter up and the one that drives it down, so
    "fill it as fast as possible, then hammer the top, then drain" is
    expressible without knowing it is a FIFO.
    """

    schema = adapter.schema
    reset = schema.reset_field
    data_fields = schema.data_fields

    def fresh(cycle: int, **kw: int) -> Dict[str, int]:
        return _txn(schema, cycle, **kw)

    out: List[List[Dict[str, int]]] = []

    def pad(seq: List[Dict[str, int]]) -> List[Dict[str, int]]:
        while len(seq) < length:
            seq.append(fresh(len(seq)))
        return seq[:length]

    # Cycle 0 is the reset the prompt and the GA both enforce.
    def head() -> List[Dict[str, int]]:
        if reset is None:
            return []
        return [fresh(0, **{reset.name: schema.reset_value_at_cycle0})]

    # Data corners the mandatory-value bins need (B11/B12-style).
    corners: List[int] = []

    for name, values in adapter.mandatory_values.items():
        corners.extend(values)

    for counter, movement in (adapter.counters or {}).items():
        up = movement.get("increment")
        down = movement.get("decrement")

        if not up:
            continue

        level = adapter.constants.get(movement.get("max", ""), length)

        # 1. Nothing but the incrementing field: reaches the counter's
        #    maximum as early as the length allows.
        seq = head()
        index = 0
        while len(seq) < length:
            payload = {
                field.name: (
                    corners[index] if index < len(corners) else field.high
                )
                for field in data_fields
            }
            seq.append(fresh(len(seq), **{up: 1}, **payload))
            index += 1
        out.append(pad(seq))

        # 2. Fill to the top, hold there, then drain all the way out.
        seq = head()
        for step in range(int(level)):
            if len(seq) >= length:
                break
            payload = {
                field.name: (
                    corners[step] if step < len(corners) else field.high
                )
                for field in data_fields
            }
            seq.append(fresh(len(seq), **{up: 1}, **payload))

        if len(seq) < length:                      # act while at the top
            seq.append(fresh(len(seq), **{up: 1}))

        if down:
            if len(seq) < length:                  # drain from the top
                seq.append(fresh(len(seq), **{down: 1}))
            while len(seq) < length:               # ... and past empty
                seq.append(fresh(len(seq), **{down: 1}))

        out.append(pad(seq))

        # 3. Both at once, and the low-counter states.
        if down:
            seq = head()
            if len(seq) < length:
                seq.append(fresh(len(seq), **{up: 1}))
            if len(seq) < length:
                seq.append(fresh(len(seq), **{up: 1, down: 1}))
            while len(seq) < length:
                seq.append(fresh(len(seq), **{down: 1}))
            out.append(pad(seq))

    if not out:
        # No counter declared: the only template is "exercise everything".
        seq = head()
        index = 0
        while len(seq) < length:
            payload = {
                field.name: (
                    corners[index] if index < len(corners) else field.high
                )
                for field in data_fields
            }
            controls = {
                field.name: (len(seq) + offset) % 2
                for offset, field in enumerate(schema.control_fields)
            }
            seq.append(fresh(len(seq), **controls, **payload))
            index += 1
        out.append(pad(seq))

    return out


def reachable_bins(adapter, length: int) -> List[str]:
    """
    Bins that CAN fire within ``length`` transactions.

    A lower bound: the union over the best-case templates above. For the
    counter bins it is also an upper bound, since a counter cannot move
    more than one step per transaction.
    """

    from core.adapter import golden_run
    from core.scoreboard import evaluate_coverage

    if adapter.golden is None:
        return list(adapter.all_bins)

    hit: set = set()

    for transactions in _templates(adapter, length):
        responses = golden_run(adapter.golden, transactions)
        hits, _ = evaluate_coverage(adapter, transactions, responses)
        hit |= {b for b, fired in hits.items() if fired}

    return [b for b in adapter.all_bins if b in hit]


def ceilings(
    adapter,
    lengths: Sequence[int],
) -> Dict[int, List[str]]:
    return {length: reachable_bins(adapter, length) for length in lengths}

# ----------------------------------------------------------------------
# Per-run metrics
# ----------------------------------------------------------------------

def curve(run: Dict[str, Any]) -> Tuple[np.ndarray, np.ndarray]:
    """(stimuli, bins covered) as arrays."""

    points = run["coverage_curve"]

    return (
        np.array([p[0] for p in points], dtype=float),
        np.array([p[1] for p in points], dtype=float),
    )


def to_bins(run: Dict[str, Any], target: int) -> Optional[int]:
    """Stimuli executed before coverage first reached ``target`` bins."""

    for executed, covered in run["coverage_curve"]:
        if covered >= target:
            return int(executed)

    return None


def auc(run: Dict[str, Any], total: int) -> float:
    """
    Normalised area under the coverage curve, per stimulus (0..1).

    Divided by (stimuli x total bins) so a run that stopped early stays
    comparable. NOTE: computed against ``total`` - pass the reachable
    count to compare lengths fairly, or all bins to see the raw picture.
    """

    x, y = curve(run)

    if len(x) < 2 or total <= 0:
        return 0.0

    return float(np.trapezoid(y, x) / (x[-1] * total))


def mean_std(values: Sequence[Optional[float]]) -> Tuple[Optional[float], Optional[float]]:
    """
    (mean, std) over the values that exist; (None, None) when none do.

    A single sample returns std=None, NOT 0.0 - one run has no measured
    spread, and printing "58.33±0.00" for it claims a reproducibility
    nobody checked.
    """

    present = [float(v) for v in values if v is not None]

    if not present:
        return None, None

    if len(present) == 1:
        return present[0], None

    return statistics.mean(present), statistics.stdev(present)


def fmt(mean: Optional[float], std: Optional[float], nd: int = 1) -> str:
    if mean is None:
        return "n/a"

    if std is None:
        return f"{mean:.{nd}f}"

    return f"{mean:.{nd}f}±{std:.{nd}f}"

# ----------------------------------------------------------------------
# Tables
# ----------------------------------------------------------------------

PER_RUN_COLUMNS = [
    "num_transactions", "seed", "stimuli_executed", "transactions_simulated",
    "total_bins", "reachable_bins", "bins_covered",
    "final_coverage_pct", "coverage_of_reachable_pct",
    "auc_per_stimulus", "auc_of_reachable",
    "stimuli_to_common", "cycles_to_common",
    "stimuli_to_reachable", "cycles_to_reachable",
    "stimuli_to_all_bins", "cycles_to_all_bins",
    "defect_classes", "bugs_found", "mismatch_records", "first_bug_at",
    "zero_hit_bins", "unreachable_bins",
    "llm_requests", "llm_failed", "total_tokens", "valid_fraction",
    "wall_clock_s", "stopped_early",
]


def per_run_rows(
    runs: Dict[int, List[Dict[str, Any]]],
    reach: Dict[int, List[str]],
    common: int,
    total: int,
) -> List[List[str]]:
    """One row per run. Tidy/long - num_transactions is a column."""

    rows: List[List[str]] = []

    for length in sorted(runs):
        reachable = len(reach[length])

        for run in runs[length]:
            covered = int(run["coverage_curve"][-1][1]) if run["coverage_curve"] else 0

            usage = run.get("llm_usage") or {}
            validity = run.get("llm_validity") or {}

            at_common = to_bins(run, common)
            at_reachable = to_bins(run, reachable)
            at_all = to_bins(run, total)

            length_of = run["num_transactions"]

            def cycles(stimuli: Optional[int]) -> str:
                return "" if stimuli is None else str(stimuli * length_of)

            rows.append([
                str(length),
                str(run["seed"]),
                str(run["stimuli_executed"]),
                str(run.get(
                    "transactions_simulated",
                    run["stimuli_executed"] * length_of,
                )),
                str(total),
                str(reachable),
                str(covered),
                f"{run['final_coverage_pct']:.2f}",
                f"{100.0 * covered / reachable:.2f}" if reachable else "",
                f"{auc(run, total):.4f}",
                f"{auc(run, reachable):.4f}" if reachable else "",
                "" if at_common is None else str(at_common),
                cycles(at_common),
                "" if at_reachable is None else str(at_reachable),
                cycles(at_reachable),
                "" if at_all is None else str(at_all),
                cycles(at_all),
                str(run.get("distinct_defect_classes", "")),
                str(run.get("bugs_found", "")),
                str(run.get("mismatch_records", "")),
                str(run.get("first_bug_at", "")),
                str(len(run.get("zero_hit_bins", []))),
                str(total - reachable),
                str(usage.get("requests", "")),
                str(usage.get("failed_requests", "")),
                str(usage.get("total_tokens", "")),
                str(validity.get("valid_fraction", "")),
                f"{sum(run.get('wall_clock_per_generation') or [0]):.1f}",
                str(run.get("stopped_early", "")),
            ])

    return rows


SUMMARY_COLUMNS = [
    "num_transactions", "seeds", "reachable_bins", "unreachable_bins",
    "bins_covered", "final_coverage_pct", "coverage_of_reachable_pct",
    "auc_per_stimulus", "stimuli_to_common", "cycles_to_common",
    "stimuli_to_reachable", "cycles_to_reachable",
    "defect_classes", "first_bug_at", "total_tokens", "wall_clock_s",
]


def summary_rows(
    runs: Dict[int, List[Dict[str, Any]]],
    reach: Dict[int, List[str]],
    common: int,
    total: int,
) -> List[List[str]]:
    """One row per length: mean±std over seeds."""

    rows: List[List[str]] = []

    for length in sorted(runs):
        arm = runs[length]
        reachable = len(reach[length])

        covered = [
            int(r["coverage_curve"][-1][1]) if r["coverage_curve"] else 0
            for r in arm
        ]

        at_common = [to_bins(r, common) for r in arm]
        at_reachable = [to_bins(r, reachable) for r in arm]

        def cycle_values(stimuli: Sequence[Optional[int]]) -> List[Optional[float]]:
            return [
                None if s is None else s * length
                for s in stimuli
            ]

        rows.append([
            str(length),
            str(len(arm)),
            str(reachable),
            str(total - reachable),
            fmt(*mean_std(covered), nd=2),
            fmt(*mean_std([r["final_coverage_pct"] for r in arm]), nd=2),
            fmt(
                *mean_std([
                    100.0 * c / reachable if reachable else None
                    for c in covered
                ]),
                nd=2,
            ),
            fmt(*mean_std([auc(r, total) for r in arm]), nd=3),
            fmt(*mean_std(at_common), nd=1),
            fmt(*mean_std(cycle_values(at_common)), nd=0),
            fmt(*mean_std(at_reachable), nd=1),
            fmt(*mean_std(cycle_values(at_reachable)), nd=0),
            fmt(*mean_std([r.get("distinct_defect_classes") for r in arm]), nd=2),
            fmt(*mean_std([r.get("first_bug_at") for r in arm]), nd=1),
            fmt(
                *mean_std([
                    (r.get("llm_usage") or {}).get("total_tokens")
                    for r in arm
                ]),
                nd=0,
            ),
            fmt(
                *mean_std([
                    sum(r.get("wall_clock_per_generation") or [0])
                    for r in arm
                ]),
                nd=1,
            ),
        ])

    return rows


def write_csv(path: Path, header: Sequence[str], rows: Sequence[Sequence[str]]) -> None:
    lines = [",".join(header)]
    lines += [",".join(row) for row in rows]
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")

# ----------------------------------------------------------------------
# Plots
# ----------------------------------------------------------------------

def _band(
    ax,
    arm: List[Dict[str, Any]],
    scale: int,
    color,
    label: str,
) -> None:
    """Mean coverage curve with a ±1 std band, on a shared x grid."""

    curves = [curve(r) for r in arm]

    limit = min(float(x[-1]) for x, _ in curves)
    grid = np.linspace(1.0, max(limit, 1.0), 200)

    stacked = np.vstack([
        np.interp(grid, x, y) for x, y in curves
    ])

    mean = stacked.mean(axis=0)
    std = stacked.std(axis=0)

    ax.plot(grid * scale, mean, color=color, label=label, linewidth=1.8)

    if len(arm) > 1:
        ax.fill_between(
            grid * scale,
            mean - std,
            mean + std,
            color=color,
            alpha=0.15,
            linewidth=0,
        )


def plot_curves(
    runs: Dict[int, List[Dict[str, Any]]],
    reach: Dict[int, List[str]],
    total: int,
    results: Path,
) -> None:
    """
    Coverage against both budgets, side by side.

    Left: per stimulus - what each LLM call and simulation bought.
    Right: per transaction simulated - equal DUT time, the fair axis.
    A length that wins on the left can lose on the right; that contrast
    is the point of the figure, which is why neither panel stands alone.
    """

    lengths = sorted(runs)
    colors = plt.cm.viridis(np.linspace(0.05, 0.9, len(lengths)))

    figure, axes = plt.subplots(
        1, 2, figsize=(13, 5), sharey=True,
    )

    for axis, per_cycle in zip(axes, (False, True)):
        for length, color in zip(lengths, colors):
            _band(
                axis,
                runs[length],
                length if per_cycle else 1,
                color,
                f"n={length}",
            )

        # The ceiling each length is playing against. Without these, the
        # short lengths read as failed searches rather than capped ones.
        for length, color in zip(lengths, colors):
            limit = len(reach[length])

            if limit < total:
                axis.axhline(
                    limit,
                    color=color,
                    linestyle=":",
                    linewidth=1.2,
                    alpha=0.9,
                )

        axis.axhline(
            total,
            color="0.35",
            linestyle="--",
            linewidth=1.0,
        )

        axis.set_ylabel("coverage bins hit")
        axis.set_ylim(0, total + 0.6)
        axis.grid(alpha=0.25, linewidth=0.6)

        if per_cycle:
            axis.set_xscale("log")
            axis.set_xlabel("transactions simulated (DUT cycles, log)")
            axis.set_title("Equal DUT time")
        else:
            axis.set_xlabel("stimuli executed")
            axis.set_title("Equal stimulus count")

    axes[0].legend(title="stimulus length", fontsize=9)

    figure.suptitle(
        "Coverage vs budget by stimulus length "
        "(dotted = reachability ceiling for that length)",
    )
    figure.tight_layout()
    figure.savefig(results / "coverage_vs_budget.png", dpi=150)
    plt.close(figure)


def plot_summary(
    runs: Dict[int, List[Dict[str, Any]]],
    reach: Dict[int, List[str]],
    common: int,
    total: int,
    results: Path,
) -> None:
    """
    The single-figure summary: what each length reached, and what it cost.

    Left bars stop at the ceiling, so the step between a capped length and
    an uncapped one is not mistaken for a search result. Right panel is the
    only efficiency number defined for every length - cycles to cover the
    bins that ALL lengths can reach.
    """

    lengths = sorted(runs)
    x = np.arange(len(lengths))

    figure, axes = plt.subplots(1, 2, figsize=(12, 4.6))

    covered_mean = []
    covered_std: List[Optional[float]] = []

    for length in lengths:
        values = [
            int(r["coverage_curve"][-1][1]) if r["coverage_curve"] else 0
            for r in runs[length]
        ]
        mean, std = mean_std(values)
        covered_mean.append(mean or 0.0)
        covered_std.append(std)

    limits = [len(reach[length]) for length in lengths]

    # Error bars only where a spread was actually measured; a single seed
    # per length gets bare bars rather than zero-height whiskers.
    covered_err = (
        [s or 0.0 for s in covered_std]
        if any(s is not None for s in covered_std)
        else None
    )

    axes[0].bar(
        x, limits,
        color="0.88", edgecolor="0.6",
        label="reachable at this length",
    )
    axes[0].bar(
        x, covered_mean, yerr=covered_err,
        width=0.55, color="#3b7ea1", capsize=4,
        label=(
            "covered (mean ± std)"
            if covered_err is not None
            else "covered (single seed)"
        ),
    )

    axes[0].axhline(total, color="0.35", linestyle="--", linewidth=1.0)
    axes[0].set_xticks(x)
    axes[0].set_xticklabels([str(n) for n in lengths])
    axes[0].set_xlabel("num_transactions")
    axes[0].set_ylabel("coverage bins")
    axes[0].set_ylim(0, total + 0.6)
    axes[0].set_title("Coverage against the ceiling")
    axes[0].legend(fontsize=8, loc="lower right")
    axes[0].grid(axis="y", alpha=0.25, linewidth=0.6)

    means: List[Optional[float]] = []
    stds: List[Optional[float]] = []

    for length in lengths:
        values = [
            None if s is None else s * length
            for s in (to_bins(r, common) for r in runs[length])
        ]
        mean, std = mean_std(values)
        means.append(mean)
        stds.append(std)

    plotted = [0.0 if m is None else m for m in means]

    errors = (
        [s or 0.0 for s in stds]
        if any(s is not None for s in stds)
        else None
    )

    axes[1].bar(
        x, plotted, yerr=errors,
        width=0.55, color="#a15c3b", capsize=4,
    )

    for index, mean in enumerate(means):
        if mean is None:
            axes[1].text(
                index, 0, " never", rotation=90,
                ha="center", va="bottom", fontsize=8, color="0.3",
            )

    axes[1].set_xticks(x)
    axes[1].set_xticklabels([str(n) for n in lengths])
    axes[1].set_xlabel("num_transactions")
    axes[1].set_ylabel("transactions simulated")
    axes[1].set_title(
        f"Cycles to cover the {common} bins every length can reach"
    )
    axes[1].grid(axis="y", alpha=0.25, linewidth=0.6)

    figure.tight_layout()
    figure.savefig(results / "length_summary.png", dpi=150)
    plt.close(figure)

# ----------------------------------------------------------------------
# Report
# ----------------------------------------------------------------------

def write_report(
    runs: Dict[int, List[Dict[str, Any]]],
    reach: Dict[int, List[str]],
    common: int,
    total: int,
    summary: Sequence[Sequence[str]],
    results: Path,
) -> None:
    lengths = sorted(runs)

    lines = [
        "# Stimulus-length sweep (num_transactions)",
        "",
        f"DUT bins: {total}. Seeds per length: "
        + ", ".join(f"n={n}: {len(runs[n])}" for n in lengths)
        + ".",
        "",
    ]

    if any(len(runs[n]) < 2 for n in lengths):
        lines += [
            "> **Single seed at one or more lengths.** The numbers below are",
            "> one sample, not an estimate: no spread is reported because",
            "> none was measured, and a difference between two lengths",
            "> cannot be separated from run-to-run noise. Treat this as a",
            "> direction-finding pass; add seeds before drawing a",
            "> conclusion from any gap.",
            "",
        ]

    lines += [
        "## Reachability ceiling",
        "",
        "A counter moves at most one step per transaction, so bins at a",
        "counter threshold are unreachable below a minimum length - no",
        "search can find them. Measured by running best-case stimuli of",
        "each length through the golden model.",
        "",
        "| num_transactions | reachable | unreachable bins |",
        "| --- | --- | --- |",
    ]

    for length in lengths:
        missing = [
            b for b in _all_bin_ids(runs)
            if b not in reach[length]
        ]
        lines.append(
            f"| {length} | {len(reach[length])}/{total} | "
            + (", ".join(missing) if missing else "-")
            + " |"
        )

    lines += [
        "",
        f"All lengths can reach {common} bins; that common set is what",
        "`stimuli_to_common` / `cycles_to_common` measure, and it is the",
        "only efficiency figure defined for every length.",
        "",
        "## Summary",
        "",
        "| " + " | ".join(SUMMARY_COLUMNS) + " |",
        "| " + " | ".join("---" for _ in SUMMARY_COLUMNS) + " |",
    ]

    for row in summary:
        lines.append("| " + " | ".join(row) + " |")

    lines += [
        "",
        "## Files",
        "",
        "- `per_run_table.csv` - one row per run (tidy; group by",
        "  num_transactions).",
        "- `summary_table.csv` - one row per length, mean±std over seeds.",
        "- `coverage_vs_budget.png` - coverage per stimulus and per",
        "  transaction simulated.",
        "- `length_summary.png` - coverage against ceiling, and cycles to",
        "  the common bin set.",
        "",
        "## Reading it",
        "",
        "Compare lengths on the right-hand panel of",
        "`coverage_vs_budget.png` (equal DUT time). The left panel flatters",
        "long stimuli by construction: each point there costs n cycles.",
        "A raw `final_coverage_pct` gap between a capped and an uncapped",
        "length is the ceiling, not the search - use",
        "`coverage_of_reachable_pct` for that comparison.",
    ]

    (results / "summary.md").write_text("\n".join(lines) + "\n", encoding="utf-8")


def _all_bin_ids(runs: Dict[int, List[Dict[str, Any]]]) -> List[str]:
    for arm in runs.values():
        for run in arm:
            if run.get("bin_category"):
                return list(run["bin_category"])
    return []

# ----------------------------------------------------------------------
# Entry point
# ----------------------------------------------------------------------

def main() -> None:
    ap = argparse.ArgumentParser(
        description="Aggregate and plot a num_transactions sweep.")
    ap.add_argument("sweep_dir", nargs="?",
                    help="Sweep directory holding runs/n<N>/seed_<k>/. "
                         "Omit when using --runs.")
    ap.add_argument("--runs", nargs="+", metavar="RUN_DIR",
                    help="Analyse these run directories in place instead, "
                         "each holding run_config.json (run_generic.py) or "
                         "metrics.json (run_strategy.py). The stimulus "
                         "length comes from the run's own data, so the "
                         "directories need no particular naming and nothing "
                         "has to be copied. Requires --out.")
    ap.add_argument("--out", default=None,
                    help="Where to write results/ when using --runs.")
    ap.add_argument("--dut", default="duts/fifo",
                    help="DUT package, for the reachability ceiling.")
    args = ap.parse_args()

    if args.runs:
        if not args.out:
            ap.error("--runs requires --out")

        if args.sweep_dir:
            ap.error("pass either sweep_dir or --runs, not both")

        sweep_dir = Path(args.out).resolve()
        runs = load_run_dirs([Path(p) for p in args.runs])

        if not runs:
            ap.error("none of the --runs directories held a usable run")

    else:
        if not args.sweep_dir:
            ap.error("give a sweep_dir, or --runs with --out")

        sweep_dir = Path(args.sweep_dir).resolve()
        runs = load_runs(sweep_dir)

        if not runs:
            ap.error(
                f"no metrics.json or run_config.json under "
                f"{sweep_dir / 'runs'}/*/seed_*/ - has the sweep finished?"
            )

    from core.adapter import load_adapter

    adapter = load_adapter(
        str(ROOT_DIR / "verif" / args.dut)
        if not Path(args.dut).is_dir()
        else args.dut
    )

    total = len(adapter.all_bins)
    lengths = sorted(runs)

    reach = ceilings(adapter, lengths)
    common = min(len(reach[length]) for length in lengths)

    results = sweep_dir / "results"
    results.mkdir(parents=True, exist_ok=True)

    write_csv(
        results / "per_run_table.csv",
        PER_RUN_COLUMNS,
        per_run_rows(runs, reach, common, total),
    )

    summary = summary_rows(runs, reach, common, total)

    write_csv(
        results / "summary_table.csv",
        SUMMARY_COLUMNS,
        summary,
    )

    plot_curves(runs, reach, total, results)
    plot_summary(runs, reach, common, total, results)
    write_report(runs, reach, common, total, summary, results)

    print(f" dut           : {adapter.name}  bins={total}")

    for length in lengths:
        limit = len(reach[length])
        print(
            f" n={length:<5d} seeds={len(runs[length]):<3d} "
            f"reachable={limit}/{total}"
            + ("" if limit == total else "   <-- capped")
        )

    print(f" common bins   : {common} (reachable at every length)")
    print(f" wrote         : {results}")


if __name__ == "__main__":
    main()
