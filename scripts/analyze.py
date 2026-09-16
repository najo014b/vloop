"""
Aggregate a strategy-comparison experiment into tables, plots and a report.

    python scripts/analyze.py output/experiments/exp_YYYYMMDD_HHMMSS

Reads every runs/<strategy>/seed_<k>/metrics.json, then writes the STEP 7
report sections into results/summary.md with supporting files in
results/report/.

All GA-vs-other comparisons use Mann-Whitney U (scipy.stats.mannwhitneyu),
two-sided, on the per-seed values.
"""

from __future__ import annotations

import argparse
import json
import statistics
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

import matplotlib

matplotlib.use("Agg")

import matplotlib.pyplot as plt  # noqa: E402
import numpy as np  # noqa: E402

try:
    from scipy.stats import mannwhitneyu
except ImportError:  # pragma: no cover - env dependent
    mannwhitneyu = None

CATEGORY_ORDER = ["basic", "state_aware", "corner_case"]

# ----------------------------------------------------------------------
# Loading
# ----------------------------------------------------------------------

def load_runs(exp_dir: Path) -> Dict[str, List[Dict[str, Any]]]:
    """{strategy: [metrics per seed]} for every run that produced metrics."""

    runs: Dict[str, List[Dict[str, Any]]] = {}

    for path in sorted((exp_dir / "runs").glob("*/seed_*/metrics.json")):
        data = json.loads(path.read_text(encoding="utf-8"))
        runs.setdefault(data["strategy"], []).append(data)

    for arm in runs.values():
        arm.sort(key=lambda d: d["seed"])

    return runs

# ----------------------------------------------------------------------
# Small stats helpers
# ----------------------------------------------------------------------

def mean_std(values: Sequence[Optional[float]]) -> tuple:
    """
    (mean, std) over non-None values; (None, None) when all are None.

    A single value returns std=None, not 0.0: one run has no measured
    spread, and printing "1.0 ± 0.0" for it reads as a result that was
    reproduced exactly, when it was only ever observed once.
    """

    clean = [v for v in values if v is not None]

    if not clean:
        return None, None

    if len(clean) == 1:
        return float(clean[0]), None

    return float(statistics.mean(clean)), float(statistics.stdev(clean))

def fmt(mean: Optional[float], std: Optional[float], nd: int = 1) -> str:
    """
    ``mean ± std`` when a spread was measured, else the plain value.

    A plain value that is a whole number prints without decimals, so a
    stimulus count reads "182", not "182.0". Precision-sensitive columns
    (coverage %, AUC) pass nd > 1 and keep their decimals.
    """

    if mean is None:
        return "never"

    if std is None:
        if nd == 1 and float(mean).is_integer():
            return f"{int(mean)}"
        return f"{mean:.{nd}f}"

    return f"{mean:.{nd}f} ± {std:.{nd}f}"

def arm_transactions(arm: Sequence[Dict[str, Any]]) -> Optional[int]:
    """Transactions per stimulus for an arm; None if unrecorded or mixed."""

    seen = {r.get("num_transactions") for r in arm}
    seen.discard(None)
    return int(seen.pop()) if len(seen) == 1 else None

def txn(run: Dict[str, Any], stimuli: Optional[float]) -> Optional[int]:
    """A stimulus count converted to transactions for one run."""

    n = run.get("num_transactions")
    if stimuli is None or n is None:
        return None
    return int(round(float(stimuli) * int(n)))

def fmt_stimuli(values: Sequence[Optional[float]], n_txn: Optional[int]) -> str:
    """
    A stimulus count with its transaction count in brackets: "182 (9100 txn)".

    A stimulus is a whole test sequence, not a clock cycle, so "182 stimuli"
    alone hides that it was 9,100 simulated transactions. No thousands
    separator: these cells are split on commas to build the markdown tables.
    """

    mean, std = mean_std(values)
    base = fmt(mean, std)

    if mean is None or not n_txn:
        return base

    total = fmt(
        float(round(mean * n_txn)),
        None if std is None else float(round(std * n_txn)),
    )
    return f"{base} ({total} txn)"

def _opt(value: Optional[Any]) -> str:
    return "" if value is None else str(value)

def mwu(a: Sequence[float], b: Sequence[float]) -> Optional[float]:
    """Two-sided Mann-Whitney U p-value, or None when it cannot be run."""

    a = [x for x in a if x is not None]
    b = [x for x in b if x is not None]

    if mannwhitneyu is None or len(a) < 2 or len(b) < 2:
        return None

    if len(set(a)) == 1 and len(set(b)) == 1 and a[0] == b[0]:
        return 1.0

    try:
        return float(mannwhitneyu(a, b, alternative="two-sided").pvalue)
    except ValueError:
        return None

def p_str(p: Optional[float]) -> str:
    if p is None:
        return "n/a"
    return f"{p:.4f}" + ("*" if p < 0.05 else "")

# ----------------------------------------------------------------------
# Derived per-run quantities
# ----------------------------------------------------------------------

def curve_arrays(run: Dict[str, Any]) -> tuple:
    curve = run["coverage_curve"]
    return (
        np.array([c[0] for c in curve], dtype=float),
        np.array([c[1] for c in curve], dtype=float),
    )

def stimuli_to_pct(run: Dict[str, Any], pct: float) -> Optional[int]:
    """Stimuli executed before coverage first reached ``pct`` of all bins."""

    total = len(run["bin_category"])
    need = pct * total

    for executed, covered in run["coverage_curve"]:
        if covered >= need:
            return int(executed)

    return None

def auc(run: Dict[str, Any]) -> float:
    """Normalised area under the coverage curve (0..1).

    Divided by (budget x total bins) so arms with different budgets - or
    a run that stopped early - stay comparable.
    """

    x, y = curve_arrays(run)
    total = len(run["bin_category"])

    if len(x) < 2:
        return 0.0

    return float(np.trapezoid(y, x) / (x[-1] * total))

def plateau_generation(run: Dict[str, Any], window: int = 10) -> Optional[int]:
    """First generation after which coverage stays flat for ``window`` gens."""

    # Read the UNAMBIGUOUS pair, never population_size/generations, whose
    # meaning depends on which CLI vocabulary wrote the file. The curve is
    # indexed per stimulus executed, so this needs stimuli-per-generation
    # and the generation count specifically. Every run records `cycles` and
    # `stimuli_per_cycle`; the fallbacks cover any file predating them.
    per_gen = run.get("stimuli_per_cycle") or run["population_size"]
    n_gens = run.get("cycles") or run["generations"]
    curve = run["coverage_curve"]

    at_gen = [
        curve[min(len(curve) - 1, (g + 1) * per_gen - 1)][1]
        for g in range(n_gens)
    ]

    for g in range(len(at_gen)):
        tail = at_gen[g: g + window]
        if len(tail) == window and len(set(tail)) == 1:
            return g

    return None

def escalation_rates(run: Dict[str, Any]) -> Dict[str, Optional[float]]:
    """natural_detection_rate / escalation_rate / escalation_success."""

    rows = run["per_stimulus"]
    executed = len(rows) or 1

    escalated = sum(1 for r in rows if r["escalated"])
    natural = sum(1 for r in rows if r["detected_naturally"])
    after = sum(1 for r in rows if r["detected_after_escalation"])
    bugs = run["bugs_found"] or 0

    return {
        "natural_detection_rate": (natural / bugs) if bugs else None,
        "escalation_rate": escalated / executed,
        "escalation_success": (after / escalated) if escalated else None,
        "natural_count": natural,
        "escalated_count": escalated,
        "after_count": after,
    }

# ----------------------------------------------------------------------
# Report sections
# ----------------------------------------------------------------------

_STRATEGY_STYLE = {
    # name, colour - the same hues the bug figures use, validated for
    # colour-blind separation.
    "ga": ("GA", "#2358A6"),
    "pso": ("PSO", "#C0562E"),
    "cdg": ("CDG", "#2A8A6A"),
    "random": ("Random", "#6B7280"),
}
_FALLBACK_COLORS = ["#7B4FA0", "#A0784F", "#4F8AA0", "#A04F6E"]


def plot_coverage_curves(
    runs: Dict[str, List[Dict[str, Any]]],
    results: Path,
) -> None:
    """
    coverage_curves.png: bins covered over the run, every arm on one axis.

    Arms named ``<strategy>_<seeding>`` take the strategy's colour, solid for
    ``llm`` and dashed for any other seeding. The x axis is square-root
    scaled because the arms that reach full coverage do so within a dozen
    stimuli, which a linear 0-500 axis squeezes into its first pixels.

    Several arms sit on exactly the same coverage for most of the run (four
    on bin 12, three on bin 7), which on one axis hides all but the top line.
    Each arm is therefore drawn with a small fixed vertical offset - at most
    a third of a bin, far below the one-bin steps the data moves in - and
    the report text says so. A dot marks where each arm reached its final
    coverage; the legend states that result. With several seeds the line is
    the mean.
    """

    n_bins = len(next(iter(runs.values()))[0]["bin_category"])

    def arm_key(name: str):
        base, _, seeding = name.partition("_")
        rank = list(_STRATEGY_STYLE).index(base) if base in _STRATEGY_STYLE else 99
        return (rank, base, seeding != "llm", seeding)

    names = sorted(runs, key=arm_key)
    offset_step = 0.12
    budget = max(len(r["coverage_curve"]) for arm in runs.values() for r in arm)

    def forward(v):
        return np.sqrt(np.clip(v, 0, None))

    def inverse(v):
        return np.square(v)

    style = {
        "axes.edgecolor": "#b6bcc3",
        "axes.labelcolor": "#1f2937",
        "xtick.color": "#4b5563",
        "ytick.color": "#4b5563",
        "axes.spines.top": False,
        "axes.spines.right": False,
    }

    with plt.rc_context(style):
        figure, axis = plt.subplots(figsize=(9.5, 5.4))
        fallback = 0

        for index, name in enumerate(names):
            base, _, seeding = name.partition("_")

            if base in _STRATEGY_STYLE:
                title, color = _STRATEGY_STYLE[base]
            else:
                title = base.upper()
                color = _FALLBACK_COLORS[fallback % len(_FALLBACK_COLORS)]
                fallback += 1

            arm = runs[name]
            length = min(len(r["coverage_curve"]) for r in arm)
            grid = np.arange(1, length + 1)
            stack = np.vstack([
                np.array([c[1] for c in r["coverage_curve"][:length]], dtype=float)
                for r in arm
            ])
            mean = stack.mean(axis=0)
            solid = seeding in ("", "llm")
            offset = (index - (len(names) - 1) / 2) * -offset_step

            final = float(mean[-1])
            reached = int(grid[np.argmax(mean >= final)])
            final_text = f"{int(final)}" if final.is_integer() else f"{final:.1f}"

            if final >= n_bins:
                outcome = f"all {n_bins} bins by stimulus {reached}"
            elif reached > 1:
                outcome = f"{final_text} of {n_bins} bins, from stimulus {reached}"
            else:
                outcome = f"{final_text} of {n_bins} bins"

            label = f"{title} · {seeding}: {outcome}" if seeding else f"{title}: {outcome}"

            axis.step(
                grid, mean + offset, where="post",
                color=color, lw=2.4 if solid else 2.0,
                ls="-" if solid else (0, (6, 3)),
                label=label, zorder=3,
            )

            axis.plot(
                reached, final + offset, marker="o", ms=6.5, linestyle="none",
                mfc=color if solid else "white", mec=color, mew=1.7,
                zorder=5, clip_on=False,
            )

        axis.set_xscale("function", functions=(forward, inverse))
        axis.set_xlim(0, budget)
        axis.set_xticks([t for t in (0, 10, 50, 100, 200, 300, 400, 500) if t <= budget])
        axis.set_ylim(0, n_bins + 0.7)
        axis.set_yticks(range(1, n_bins + 1))
        axis.grid(axis="y", alpha=0.28)
        axis.grid(axis="x", visible=False)
        axis.set_xlabel("Stimuli executed")
        axis.set_ylabel("Coverage bins hit")
        axis.legend(frameon=False, fontsize=9.2, loc="lower right",
                    handlelength=2.8, borderaxespad=0.6)

        figure.tight_layout()

        for suffix in ("png", "pdf"):
            figure.savefig(results / f"coverage_curves.{suffix}", dpi=200,
                           bbox_inches="tight")
        plt.close(figure)


def section_coverage(
    runs: Dict[str, List[Dict[str, Any]]],
    results: Path,
    report: Path,
) -> str:
    strategies = sorted(runs)

    # --- plot -------------------------------------------------------
    plot_coverage_curves(runs, results)

    # --- convergence.csv -------------------------------------------
    lines = ["strategy,stimuli_to_50pct,stimuli_to_80pct,stimuli_to_100pct,"
             "final_coverage_pct,generations_to_plateau,auc"]

    rows: Dict[str, Dict[str, Any]] = {}

    for name in strategies:
        arm = runs[name]
        n_txn = arm_transactions(arm)

        to50 = [stimuli_to_pct(r, 0.50) for r in arm]
        to80 = [stimuli_to_pct(r, 0.80) for r in arm]
        to100 = [stimuli_to_pct(r, 1.00) for r in arm]
        finals = [r["final_coverage_pct"] for r in arm]
        plateaus = [plateau_generation(r) for r in arm]
        aucs = [auc(r) for r in arm]

        rows[name] = {"to80": to80, "auc": aucs}

        lines.append(",".join([
            name,
            fmt_stimuli(to50, n_txn),
            fmt_stimuli(to80, n_txn),
            fmt_stimuli(to100, n_txn),
            fmt(*mean_std(finals), nd=2),
            fmt(*mean_std(plateaus)),
            fmt(*mean_std(aucs), nd=3),
        ]).replace(" ± ", "±"))

    (report / "convergence.csv").write_text("\n".join(lines), encoding="utf-8")

    # --- markdown ---------------------------------------------------
    md = ["## Coverage Convergence Results", "",
          "| strategy | stimuli (transactions) to 50% of bins | stimuli (transactions) to 80% of bins | stimuli (transactions) to 100% of bins | final coverage (%) | plateau generation | AUC (0–1) |",
          "|---|---|---|---|---|---|---|"]

    for line in lines[1:]:
        md.append("| " + " | ".join(line.split(",")) + " |")

    md += ["", "Plot: `coverage_curves.png` (all arms on one axis, solid llm-seeded "
          "and dashed other seeding; dot = where final coverage was "
          "reached; lines at equal coverage are offset by a fraction of "
          "a bin so none is hidden; with more than one "
          "seed the shaded band is the spread across seeds).", ""]

    if "ga" in rows:
        md.append("**Mann-Whitney U vs GA** (two-sided; * = p<0.05)", )
        md.append("")
        md.append("| comparison | stimuli-to-80% | AUC |")
        md.append("|---|---|---|")

        for name in strategies:
            if name == "ga":
                continue
            md.append(
                f"| ga vs {name} | "
                f"{p_str(mwu(rows['ga']['to80'], rows[name]['to80']))} | "
                f"{p_str(mwu(rows['ga']['auc'], rows[name]['auc']))} |")
        md.append("")
    else:
        md += ["_No GA arm in this experiment; comparisons skipped._", ""]

    best_auc = max(strategies, key=lambda n: mean_std([auc(r) for r in runs[n]])[0] or 0)
    md.append(
        f"{best_auc} has the highest mean AUC. AUC integrates coverage over the "
        f"whole budget, so it rewards reaching bins early rather than merely "
        f"ending high; a strategy can finish at the same final coverage and "
        f"still lose on AUC by getting there late. Where stimuli-to-80% reads "
        f"`never`, no seed of that arm reached 80% within the budget.")
    md.append("")

    return "\n".join(md)

def section_categories(
    runs: Dict[str, List[Dict[str, Any]]],
    results: Path,
    report: Path,
) -> str:
    strategies = sorted(runs)
    any_run = next(iter(runs.values()))[0]
    categories = any_run["bin_category"]

    hard_bins = [b for b, c in categories.items()
                 if c in ("state_aware", "corner_case")]
    hard_bins.sort(key=lambda b: (categories[b], int(b[1:]) if b[1:].isdigit() else 0))

    # --- bin_category.csv -------------------------------------------
    lines = ["strategy,category,coverage_pct,mean_stimuli_to_first_hit,"
             "seeds_category_fully_covered"]

    for name in strategies:
        arm = runs[name]

        for cat in CATEGORY_ORDER:
            bins_in = [b for b, c in categories.items() if c == cat]
            if not bins_in:
                continue

            covered_fraction = []
            first_hits: List[float] = []
            full_seeds = 0

            for r in arm:
                hit = [b for b in bins_in if r["first_hit"].get(b) is not None]
                covered_fraction.append(100.0 * len(hit) / len(bins_in))
                first_hits += [r["first_hit"][b] for b in hit]
                if len(hit) == len(bins_in):
                    full_seeds += 1

            lines.append(",".join([
                name, cat,
                fmt(*mean_std(covered_fraction), nd=1).replace(" ± ", "±"),
                fmt_stimuli([float(np.mean(first_hits))] if first_hits else [],
                            arm_transactions(arm)).replace(" ± ", "±"),
                str(full_seeds),
            ]))

    (report / "bin_category.csv").write_text("\n".join(lines), encoding="utf-8")

    # --- heatmap ----------------------------------------------------
    matrix = np.full((len(strategies), len(hard_bins)), np.nan)

    for i, name in enumerate(strategies):
        for j, b in enumerate(hard_bins):
            vals = [r["first_hit"].get(b) for r in runs[name]]
            m, _ = mean_std(vals)
            if m is not None:
                matrix[i, j] = m

    plt.figure(figsize=(max(6, len(hard_bins) * 0.9), 2 + 0.6 * len(strategies)))
    masked = np.ma.masked_invalid(matrix)
    cmap = plt.get_cmap("viridis_r").copy()
    cmap.set_bad(color="0.90")

    plt.imshow(masked, aspect="auto", cmap=cmap)
    plt.colorbar(label="mean stimuli to first hit")
    plt.xticks(range(len(hard_bins)),
               [f"{b}\n{categories[b][:6]}" for b in hard_bins], fontsize=8)
    plt.yticks(range(len(strategies)), strategies)
    plt.title("State-aware and corner-case bins (grey = never hit)")
    plt.tight_layout()
    plt.savefig(report / "hard_bins_heatmap.png", dpi=140)
    plt.close()

    # --- who hit each bin first, and exclusives ---------------------
    fastest: Dict[str, str] = {}
    exclusive: Dict[str, List[str]] = {}

    for b in hard_bins:
        means = {}
        for name in strategies:
            m, _ = mean_std([r["first_hit"].get(b) for r in runs[name]])
            if m is not None:
                means[name] = m

        if means:
            fastest[b] = min(means, key=means.get)
            if len(means) == 1:
                exclusive.setdefault(next(iter(means)), []).append(b)

    md = ["## Analysis of State-Aware and Corner-Case Bins", "",
          "| strategy | category | coverage % | mean stimuli (transactions) to first hit | seeds fully covered |",
          "|---|---|---|---|---|"]

    for line in lines[1:]:
        md.append("| " + " | ".join(line.split(",")) + " |")

    md += ["", "Heatmap: `report/hard_bins_heatmap.png` "
               "(grey cells = bin never hit by that arm).", ""]

    if fastest:
        md.append("**First to hit each hard bin (mean across seeds):** " +
                  ", ".join(f"{b}→{s}" for b, s in sorted(fastest.items())))
    else:
        md.append("**No state-aware or corner-case bin was hit by any arm.**")

    md.append("")

    if exclusive:
        for name, bins_only in exclusive.items():
            md.append(f"- Only **{name}** ever hit: {', '.join(bins_only)}")
    else:
        md.append("- No bin was hit by exactly one strategy.")

    never = [b for b in hard_bins if b not in fastest]
    if never:
        md.append(f"- Never hit by any arm: {', '.join(never)}")

    md += ["", "Corner-case bins require a constructed multi-cycle sequence "
               "(driving occupancy to a boundary and acting there), so they "
               "separate strategies that build on prior structure from those "
               "that resample. A category at 0% across every arm is a "
               "reachability limit of the stimulus budget, not a ranking "
               "signal.", ""]

    return "\n".join(md)

def section_bugs(
    runs: Dict[str, List[Dict[str, Any]]],
    results: Path,
    report: Path,
) -> str:
    strategies = sorted(runs)

    lines = ["strategy,defect_classes,mismatch_records,stimuli_with_a_mismatch,"
             "cycle_bucketed_signatures,stimuli_to_first_bug,"
             "mean_stimuli_per_defect_class,seeds_with_zero_bugs"]

    per_arm: Dict[str, Dict[str, List]] = {}

    for name in strategies:
        arm = runs[name]

        totals = [r["bugs_found"] for r in arm]
        sigs = [r["distinct_bug_signatures"] for r in arm]
        classes = [r.get("distinct_defect_classes") for r in arm]
        records = [r.get("mismatch_records") for r in arm]
        first = [r["first_bug_at"] for r in arm]
        zero = sum(1 for r in arm if not r["bugs_found"])

        each = []
        for r in arm:
            vals = list(
                (r.get("stimuli_to_each_defect_class")
                 or r["stimuli_to_each_distinct_bug"]).values())
            if vals:
                each.append(float(np.mean(vals)))

        per_arm[name] = {
            "first": first,
            "distinct": [c if c is not None else s
                         for c, s in zip(classes, sigs)],
        }

        lines.append(",".join([
            name,
            fmt(*mean_std(classes)).replace(" ± ", "±"),
            fmt(*mean_std(records)).replace(" ± ", "±"),
            fmt(*mean_std(totals)).replace(" ± ", "±"),
            fmt(*mean_std(sigs)).replace(" ± ", "±"),
            fmt_stimuli(first, arm_transactions(arm)).replace(" ± ", "±"),
            fmt_stimuli(each, arm_transactions(arm)).replace(" ± ", "±"),
            str(zero),
        ]))

    (report / "bugs.csv").write_text("\n".join(lines), encoding="utf-8")

    # --- cumulative distinct bugs vs stimuli ------------------------
    plt.figure(figsize=(9, 5))

    # No +/-std band here. With every arm inside a 3-4 class range the bands
    # overlap into a single wash that hides the mean lines entirely, and the
    # spread is already reported numerically in bugs.csv. Arms that sit at
    # identical values (cdg/pso/pso_llm all plateau at 3) would still
    # overplot each other, so each line also gets its own dash pattern and a
    # progressively thinner stroke - a curve drawn later stays visible on top
    # of an identical one drawn earlier.
    styles = ["-", "--", "-.", ":", (0, (3, 1, 1, 1)), (0, (5, 1, 1, 1, 1, 1))]

    for i, name in enumerate(strategies):
        arm = runs[name]
        budget = min(r["stimuli_executed"] for r in arm)
        grid = np.arange(1, budget + 1)

        stack = []
        for r in arm:
            order = sorted(
                (r.get("stimuli_to_each_defect_class")
                 or r["stimuli_to_each_distinct_bug"]).values())
            stack.append(np.searchsorted(order, grid, side="right"))

        mu = np.vstack(stack).astype(float).mean(axis=0)

        plt.plot(grid, mu, label=name,
                 linestyle=styles[i % len(styles)],
                 linewidth=max(1.1, 2.6 - 0.28 * i))

    plt.xlabel("stimuli executed")
    plt.ylabel("cumulative distinct defect classes")
    plt.title("Distinct defect-class discovery (mean across seeds)")
    plt.legend()
    plt.grid(alpha=0.3)
    plt.tight_layout()
    plt.savefig(report / "bugs_over_stimuli.png", dpi=140)
    plt.close()

    md = ["## Bug Detection Results", "",
          "> **Which column to read.** Rank arms on **defect classes** - "
          "distinct `(failing signal, checker type)` pairs. The other counts "
          "saturate: `stimuli with a mismatch` hits the budget whenever the "
          "DUT misbehaves on nearly every stimulus, and "
          "`cycle-bucketed signatures` (what `core.archive.bug_signature` "
          "computes) counts the same defect again at each new cycle bucket, "
          "so it also tracks the budget - on the 500-stimulus fifo runs "
          "every arm scored 500/500 stimuli-with-a-mismatch and ~21-24 "
          "signatures, neither of which ranks anything. Note also that "
          "`simulation_abort|dut_simulation_failure` is a genuine "
          "detection (GHDL bound-check on the out-of-range count), not "
          "harness noise, but a stimulus that aborts produces no "
          "responses and therefore no cycle-level mismatch records.", "",
          "| strategy | defect classes | mismatch records | stimuli w/ mismatch | cycle-bucketed sigs | stimuli (transactions) to first bug | mean stimuli (transactions) per class | seeds w/ 0 bugs |",
          "|---|---|---|---|---|---|---|---|"]

    for line in lines[1:]:
        md.append("| " + " | ".join(line.split(",")) + " |")

    md += ["", "Plot: `report/bugs_over_stimuli.png`.", ""]

    if "ga" in per_arm:
        md += ["**Mann-Whitney U vs GA**", "",
               "| comparison | first_bug_at | distinct bugs |", "|---|---|---|"]

        for name in strategies:
            if name == "ga":
                continue
            md.append(
                f"| ga vs {name} | "
                f"{p_str(mwu(per_arm['ga']['first'], per_arm[name]['first']))} | "
                f"{p_str(mwu(per_arm['ga']['distinct'], per_arm[name]['distinct']))} |")
        md.append("")

    # Which classes did each arm find, and did any find one alone?
    per_class: Dict[str, set] = {}

    for name in strategies:
        for r in runs[name]:
            for cls in r.get("defect_class_names") or []:
                per_class.setdefault(cls, set()).add(name)

    if per_class:
        md.append("**Defect classes found, by arm**")
        md.append("")
        md.append("| defect class | found by |")
        md.append("|---|---|")

        for cls, arms in sorted(per_class.items()):
            only = " **(only)**" if len(arms) == 1 else ""
            md.append(f"| `{cls}` | {', '.join(sorted(arms))}{only} |")

        md.append("")

        exclusive = {c: a for c, a in per_class.items() if len(a) == 1}

        if exclusive:
            md.append("A class found by exactly one arm is the sharpest "
                      "signal in this section: it is a defect the other "
                      "searches never reached within the same budget.")
        else:
            md.append("Every defect class was reached by more than one arm, "
                      "so no arm has an exclusive finding at this budget.")

        md.append("")

    return "\n".join(md)

def section_escalation(
    runs: Dict[str, List[Dict[str, Any]]],
    results: Path,
    report: Path,
) -> str:
    strategies = sorted(runs)

    lines = ["strategy,natural_detection_rate,escalation_rate,escalation_success"]
    bars: Dict[str, tuple] = {}

    for name in strategies:
        arm = [escalation_rates(r) for r in runs[name]]

        nat = [a["natural_detection_rate"] for a in arm]
        esc = [a["escalation_rate"] for a in arm]
        suc = [a["escalation_success"] for a in arm]

        bars[name] = (
            float(np.mean([a["natural_count"] for a in arm])),
            float(np.mean([a["after_count"] for a in arm])),
        )

        lines.append(",".join([
            name,
            fmt(*mean_std(nat), nd=3).replace(" ± ", "±"),
            fmt(*mean_std(esc), nd=3).replace(" ± ", "±"),
            fmt(*mean_std(suc), nd=3).replace(" ± ", "±"),
        ]))

    (report / "escalation.csv").write_text("\n".join(lines), encoding="utf-8")

    x = np.arange(len(strategies))
    width = 0.38

    plt.figure(figsize=(8, 4.5))
    plt.bar(x - width / 2, [bars[s][0] for s in strategies], width,
            label="detected naturally (crossover regime)")
    plt.bar(x + width / 2, [bars[s][1] for s in strategies], width,
            label="detected after escalation (AFL-havoc regime)")
    plt.xticks(x, strategies)
    plt.ylabel("mean detections per run")
    plt.title("Natural vs escalated detections")
    plt.legend()
    plt.grid(alpha=0.3, axis="y")
    plt.tight_layout()
    plt.savefig(report / "escalation_bar.png", dpi=140)
    plt.close()

    md = ["## Natural Detection vs. AFL-Havoc Escalation Rate", "",
          "> **Naming note.** `verif/core` has no force-debug mode; grepping "
          "`force|debug|escalat` finds only `schema.py`'s reset pinning. The "
          "escalation measured here is core's existing `no_bug_patience` "
          "switch from crossover breeding to AFL havoc-mutation generations. "
          "`escalated` = the stimulus was bred during a havoc generation.", "",
          "| strategy | natural_detection_rate | escalation_rate | escalation_success |",
          "|---|---|---|---|"]

    for line in lines[1:]:
        md.append("| " + " | ".join(line.split(",")) + " |")

    md += ["", "Plot: `report/escalation_bar.png`.", ""]

    flagged = []
    for name in strategies:
        arm = [escalation_rates(r) for r in runs[name]]
        nat, _ = mean_std([a["natural_detection_rate"] for a in arm])
        total_bugs, _ = mean_std([r["bugs_found"] for r in runs[name]])

        if nat is not None and nat < 0.5 and (total_bugs or 0) > 0:
            flagged.append(f"**{name}** (natural rate {nat:.2f})")

    if flagged:
        md.append("**Flagged — relying on escalation rather than the search:** "
                  + ", ".join(flagged) +
                  ". A high bug count with a low natural-detection rate means "
                  "the havoc regime, not the strategy, is finding the defects.")
    else:
        md.append("No arm shows a high bug count with a low natural-detection "
                  "rate, so no arm is leaning on the havoc regime for its "
                  "results.")

    md += ["", "If `escalation_rate` is 0.000 for every arm, the patience "
               "threshold was never reached within the budget — bugs were "
               "found often enough that the havoc regime never triggered. "
               "That makes this section vacuous rather than negative.", ""]

    return "\n".join(md)

# ----------------------------------------------------------------------
# STEP 8 sanity warnings
# ----------------------------------------------------------------------

def sanity_warnings(runs: Dict[str, List[Dict[str, Any]]]) -> List[str]:
    warnings: List[str] = []

    def arm_auc(name: str) -> Optional[float]:
        m, _ = mean_std([auc(r) for r in runs[name]])
        return m

    if "random" in runs and "pso" in runs:
        r, p = arm_auc("random"), arm_auc("pso")
        if r is not None and p is not None and r > p:
            warnings.append(
                f"PSO encoding likely wrong: random AUC ({r:.3f}) exceeds "
                f"PSO AUC ({p:.3f}). An informed search losing to unguided "
                f"sampling usually means the genome encoding or the "
                f"velocity/position update is not moving particles "
                f"meaningfully - check verif/core/strategies/encoding.py "
                f"and PSOStrategy._step.")

    if "cdg" in runs:
        cdg_auc = arm_auc("cdg")
        others = [arm_auc(n) for n in runs if n != "cdg"]
        others = [o for o in others if o is not None]

        cdg_bugs, _ = mean_std([r["distinct_bug_signatures"] for r in runs["cdg"]])
        other_bugs = [
            mean_std([r["distinct_bug_signatures"] for r in runs[n]])[0]
            for n in runs if n != "cdg"
        ]
        other_bugs = [b for b in other_bugs if b is not None]

        if (cdg_auc is not None and others and cdg_auc >= max(others)
                and cdg_bugs is not None and other_bugs
                and cdg_bugs < max(other_bugs)):
            warnings.append(
                "CDG reached coverage fastest but found fewer distinct bugs "
                "than another arm. This is the expected trade-off, not a "
                "defect: CDG steers on coverage and ignores fitness, so it "
                "closes the coverage plan quickly without dwelling where "
                "mismatches occur.")

    for name, arm in runs.items():
        for run in arm:
            div = run.get("diversity_per_generation") or []
            if len(div) >= 2 and div[0] > 0 and div[-1] < 0.10 * div[0]:
                warnings.append(
                    f"{name} seed {run['seed']}: diversity collapsed to "
                    f"{div[-1]:.3f} from {div[0]:.3f} (<10% of generation 0) "
                    f"- population stagnation; later generations are "
                    f"re-evaluating near-identical stimuli.")
                break

    return warnings

# ----------------------------------------------------------------------
# Top-level tables
# ----------------------------------------------------------------------

def defect_count(r: Dict[str, Any]) -> int:
    """Distinct defect classes for one run, the metric arms are ranked on.

    Falls back to the cycle-bucketed signature count only for runs recorded
    before `distinct_defect_classes` existed. The two are NOT interchangeable
    - signatures re-count one defect at every new cycle bucket, so they track
    the budget rather than the defect population - so mixing them silently
    across a table is what this helper exists to prevent.
    """
    c = r.get("distinct_defect_classes")
    return c if c is not None else r["distinct_bug_signatures"]


def per_class_mean(r: Dict[str, Any]) -> float:
    """Mean stimuli spent before each defect class first appeared."""
    vals = list((r.get("stimuli_to_each_defect_class")
                 or r.get("stimuli_to_each_distinct_bug") or {}).values())
    return float(np.mean(vals)) if vals else float("nan")


def write_tables(
    runs: Dict[str, List[Dict[str, Any]]],
    results: Path,
) -> None:
    per_run = ["strategy,seed,stimuli,transactions_per_stimulus,"
               "transactions_simulated,final_coverage_pct,auc,bugs,"
               "defect_classes,cycle_bucketed_signatures,"
               "first_bug_at,first_bug_at_transactions,zero_hit_bins"]

    for name in sorted(runs):
        for r in runs[name]:
            per_run.append(",".join([
                name, str(r["seed"]), str(r["stimuli_executed"]),
                _opt(r.get("num_transactions")),
                _opt(txn(r, r["stimuli_executed"])),
                f"{r['final_coverage_pct']:.2f}", f"{auc(r):.4f}",
                str(r["bugs_found"]), str(defect_count(r)),
                str(r["distinct_bug_signatures"]),
                str(r["first_bug_at"]), _opt(txn(r, r["first_bug_at"])),
                str(len(r["zero_hit_bins"])),
            ]))

    (results / "per_run_table.csv").write_text(
        "\n".join(per_run), encoding="utf-8")

    summary = ["strategy,seeds,final_coverage_pct,auc,defect_classes,"
               "cycle_bucketed_signatures,first_bug_at,first_bug_at_transactions"]

    for name in sorted(runs):
        arm = runs[name]
        summary.append(",".join([
            name, str(len(arm)),
            fmt(*mean_std([r["final_coverage_pct"] for r in arm]), nd=2).replace(" ± ", "±"),
            fmt(*mean_std([auc(r) for r in arm]), nd=3).replace(" ± ", "±"),
            fmt(*mean_std([defect_count(r) for r in arm])).replace(" ± ", "±"),
            fmt(*mean_std([r["distinct_bug_signatures"] for r in arm])).replace(" ± ", "±"),
            fmt(*mean_std([r["first_bug_at"] for r in arm])).replace(" ± ", "±"),
            fmt(*mean_std([txn(r, r["first_bug_at"]) for r in arm])).replace(" ± ", "±"),
        ]))

    (results / "summary_table.csv").write_text(
        "\n".join(summary), encoding="utf-8")

    stats = ["comparison,metric,p_value"]

    if "ga" in runs:
        for name in sorted(runs):
            if name == "ga":
                continue
            pairs = [
                ("auc", [auc(r) for r in runs["ga"]], [auc(r) for r in runs[name]]),
                ("stimuli_to_80pct",
                 [stimuli_to_pct(r, 0.8) for r in runs["ga"]],
                 [stimuli_to_pct(r, 0.8) for r in runs[name]]),
                ("first_bug_at",
                 [r["first_bug_at"] for r in runs["ga"]],
                 [r["first_bug_at"] for r in runs[name]]),
                ("defect_classes",
                 [defect_count(r) for r in runs["ga"]],
                 [defect_count(r) for r in runs[name]]),
                # first_bug_at is degenerate when the DUT fails on stimulus
                # 1 for every arm; mean stimuli-to-each-class still varies.
                ("mean_stimuli_per_defect_class",
                 [per_class_mean(r) for r in runs["ga"]],
                 [per_class_mean(r) for r in runs[name]]),
            ]
            for metric, a, b in pairs:
                stats.append(f"ga_vs_{name},{metric},{p_str(mwu(a, b))}")

    (results / "stats.csv").write_text("\n".join(stats), encoding="utf-8")

def plot_diversity(runs: Dict[str, List[Dict[str, Any]]], results: Path) -> None:
    plt.figure(figsize=(9, 4.5))

    for name in sorted(runs):
        arm = runs[name]
        n = min(len(r["diversity_per_generation"]) for r in arm)
        mat = np.vstack([
            r["diversity_per_generation"][:n] for r in arm
        ]).astype(float)

        plt.plot(np.arange(n), mat.mean(axis=0), label=name)
        plt.fill_between(np.arange(n),
                         mat.mean(axis=0) - mat.std(axis=0),
                         mat.mean(axis=0) + mat.std(axis=0), alpha=0.18)

    plt.xlabel("generation")
    plt.ylabel("mean pairwise Hamming diversity")
    plt.title("Population diversity per generation")
    plt.legend()
    plt.grid(alpha=0.3)
    plt.tight_layout()
    plt.savefig(results / "diversity_per_gen.png", dpi=140)
    plt.close()

# ----------------------------------------------------------------------

def _transactions_budget(
    runs: Dict[str, List[Dict[str, Any]]],
    config: Dict[str, Any],
) -> str:
    """"; each stimulus is 50 transactions = 25000 per run", when uniform."""

    lengths = {r.get("num_transactions") for arm in runs.values() for r in arm}
    lengths.discard(None)

    if len(lengths) != 1:
        return ""

    n = int(lengths.pop())
    budget = config.get("budget_per_run")
    total = (
        f" = {int(budget) * n} transactions per run"
        if isinstance(budget, int) else ""
    )
    return f"; each stimulus is {n} transactions{total}"

def _single_seed_note(runs: Dict[str, List[Dict[str, Any]]]) -> str:
    """
    A reader's key when every arm is a single run.

    With one seed a table cell is one observation, not an average, so the
    tables show plain values. Say so up front, and say what the stimulus
    counts mean, before anyone reads a difference between arms as a result.
    """

    if {len(v) for v in runs.values()} != {1}:
        return ""

    return (
        "> **One seed per arm.** Every value below is a single run, not an "
        "average, so no ± spread is shown; per-category first hits are "
        "the mean over that category's bins. \"stimuli (transactions) to …\" columns count how many stimuli, and in brackets how many transactions, "
        "the run executed before the event happened; `never` means it did "
        "not happen within the budget. Coverage is a percentage of the 12 "
        "bins; AUC runs from 0 to 1. Differences between arms are single "
        "observations, not tested effects.\n"
    )

def _backend_note(runs: Dict[str, List[Dict[str, Any]]]) -> str:
    """Name any arm that ran on a non-default backend.

    The CDG arm falls back to a built-in sampler where PyVSC cannot be
    installed. Silence there would let a run be cited as PyVSC-backed
    when it was not, so it is stated in the report header.
    """

    notes = []

    for name in sorted(runs):
        backends = {r.get("strategy_backend") for r in runs[name]}
        backends.discard(None)

        if backends and backends != {"pyvsc"}:
            notes.append(f"`{name}` backend: {', '.join(sorted(backends))}")

    if not notes:
        return ""

    return ("> **Backend note.** " + "; ".join(notes) +
            ". The CDG arm uses PyVSC where installable and an equivalent "
            "built-in sampler otherwise (pyboolector has no Windows wheel "
            "and its sdist does not build). For this schema the two sample "
            "the same distribution - fields are independent bounded "
            "integers - but a run on the built-in backend must not be "
            "described as PyVSC constraint solving.\n")

def main() -> None:
    ap = argparse.ArgumentParser(description="Analyse a strategy experiment.")
    ap.add_argument("exp_dir")
    args = ap.parse_args()

    exp_dir = Path(args.exp_dir).resolve()

    if not (exp_dir / "runs").is_dir():
        ap.error(f"no runs/ under {exp_dir}")

    runs = load_runs(exp_dir)

    if not runs:
        ap.error(f"no metrics.json found under {exp_dir / 'runs'}")

    results = exp_dir / "results"
    report = results / "report"
    report.mkdir(parents=True, exist_ok=True)

    print(f" strategies : {sorted(runs)}")
    print(f" seeds/arm  : { {k: len(v) for k, v in runs.items()} }")

    write_tables(runs, results)
    plot_diversity(runs, results)

    sections = [
        section_coverage(runs, results, report),
        section_categories(runs, results, report),
        section_bugs(runs, results, report),
        section_escalation(runs, results, report),
    ]

    warnings = sanity_warnings(runs)

    config = {}
    config_path = exp_dir / "config.json"
    if config_path.exists():
        config = json.loads(config_path.read_text(encoding="utf-8"))

    # A merged experiment keeps each source run's settings under
    # `source_configs` and has no top-level budget/dut of its own, which
    # printed "Budget per run: n/a" for every merged report. Fall back to
    # the sources when they agree, and say so when they do not.
    if "budget_per_run" not in config and config.get("source_configs"):
        sources = list(config["source_configs"].values())
        for key in ("budget_per_run", "population_size", "generations",
                    "cycles", "stimuli_per_cycle",
                    "dut", "dut_mode", "seeds", "golden_format"):
            seen = [src[key] for src in sources if src.get(key) is not None]
            uniq = sorted({str(v) for v in seen})
            if len(uniq) == 1:
                config[key] = seen[0]
            elif uniq:
                config[key] = "mixed(" + ", ".join(uniq) + ")"

    header = [
        "# Strategy Comparison", "",
        f"Experiment: `{exp_dir.name}`  ",
        f"Arms: {', '.join(sorted(runs))}  ",
        f"Seeds per arm: { {k: len(v) for k, v in runs.items()} }  ",
        # Label the factors. "500 stimuli (50 x 10)" reads as population x
        # generations to anyone who has not memorised which CLI wrote the
        # config, and for half these sweeps that reading is inverted. Prefer
        # the unambiguous pair and say which is which.
        # Fallbacks are NOT a rename - a legacy config stored the raw CLI
        # args, where --population-size is the CYCLE count and --generations
        # is stimuli per cycle. Mapping them the other way round silently
        # prints every pre-`cycles` sweep inverted.
        f"Budget per run: {config.get('budget_per_run', 'n/a')} stimuli "
        f"({config.get('cycles', config.get('population_size', '?'))} cycles x "
        f"{config.get('stimuli_per_cycle', config.get('generations', '?'))}"
        f" stimuli per cycle)"
        f"{_transactions_budget(runs, config)}  ",
        f"DUT: {config.get('dut', 'n/a')} (dut-mode "
        f"{config.get('dut_mode', 'n/a')})", "",
        _single_seed_note(runs),
        _backend_note(runs),
        "Only the search step differs between arms. Coverage plan, gen-0 "
        "seeding, dual-model execution, fitness, BinSuccessTracker and the "
        "AFL-havoc switch are reused from `verif/core` unchanged.", "",
    ]

    body = header + [s for s in sections]

    if warnings:
        body += ["## Sanity Warnings", ""]
        body += [f"- {w}" for w in warnings]
        body += [""]
    else:
        body += ["## Sanity Warnings", "", "- None triggered.", ""]

    (results / "summary.md").write_text("\n".join(body), encoding="utf-8")

    for w in warnings:
        print(f" [warn] {w}")

    print(f"\n wrote {(results / 'summary.md').resolve()}")
    print(f" wrote {results.resolve()}")
    print(f" wrote {report.resolve()}")

if __name__ == "__main__":
    main()
