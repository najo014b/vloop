"""
Bug figures for a merged strategy x seeding experiment.

    python scripts/merged_bugs_figures.py \
        --out output/experiments/merged_pattern_llm_fifo/results/report \
        llm=output/experiments/exp_20260913_123601 \
        pattern=output/experiments/exp_20260913_062902

Arguments are the same <label>=<exp_dir> pairs given to
merge_experiments.py, so arm ``ga_llm`` is ``runs/ga`` of the ``llm`` sweep.

  fig_bugs_by_class         stimuli that exposed each defect class, per arm
  fig_classes_over_stimuli  distinct defect classes found so far, per arm
  fig_stimuli_to_all        stimuli (transactions) until every class was found
  bugs_by_class.csv         the counts behind all three
  fig_merged_bugs_captions.tex

Why these and not bugs_over_stimuli.png
---------------------------------------
The merged metrics.json files keep only totals and the stimulus at which
each class first appeared, which is why the existing plot and table could
not show how MANY bugs of each kind an arm found. The per-record detail is
in each source run's live_events.jsonl: one stimulus_evaluated event per
stimulus, carrying that stimulus's mismatch records. Counts are rebuilt
from those events and checked against metrics.json before anything is
drawn.

What is counted
---------------
A defect class is ``<failing signal>|<how it failed>``, the scheme
run_strategy.py uses. The figures count STIMULI that exposed a class, not
mismatch records: one stimulus can emit dozens of records for the same
defect, one per mismatching cycle, so record counts measure how long a
stimulus kept misbehaving rather than how often the defect was found.
Simulator aborts are kept as their own class and drawn apart: an aborted
stimulus produced no DUT output, so nothing was compared.
"""

from __future__ import annotations

import argparse
import collections
import csv
import json
import re
import sys
from pathlib import Path
from typing import Any, Dict, Tuple

import matplotlib

matplotlib.use("Agg")

import matplotlib.pyplot as plt  # noqa: E402
import numpy as np  # noqa: E402

STRATEGIES = ["ga", "pso", "cdg"]

# Strategy hue, validated for colour-blind separation in light mode. The
# seeding is carried by fill (solid = LLM, hatched = pattern), so identity
# never rests on colour alone.
STRATEGY_COLOR = {"ga": "#2358A6", "pso": "#C0562E", "cdg": "#2A8A6A"}
STRATEGY_NAME = {"ga": "GA", "pso": "PSO", "cdg": "CDG"}

ABORT = "simulation_abort|dut_simulation_failure"

CLASS_ORDER = [
    "data_read|output_mismatch",
    "empty|output_mismatch",
    "full|output_mismatch",
    ABORT,
]

# The categories at least one run found. "All N categories" counts these,
# not every category the layout has a column for: a DUT on which no run ever
# aborted has nothing to find in the abort column, and "all 2 found: never"
# would read as a failure. Set by configure_classes.
TARGET_CLASSES = list(CLASS_ORDER)


def _count_word(n: int) -> str:
    """Small counts as words in running text ("all four"), digits otherwise."""

    words = {1: "one", 2: "two", 3: "three", 4: "four", 5: "five", 6: "six"}
    return words.get(n, str(n))


def _all_or_one(many: str, one: str) -> str:
    """
    Running-text phrase for the categories found: ``many`` with ``{n}`` filled
    in as a word ("all four classes"), or ``one`` when a single category
    exists, where "all one classes" would be ungrammatical.
    """

    if len(TARGET_CLASSES) == 1:
        return one
    return many.format(n=_count_word(len(TARGET_CLASSES)))


CLASS_TITLE = {
    "data_read|output_mismatch": "data_read output mismatch",
    "empty|output_mismatch": "empty-flag output mismatch",
    "full|output_mismatch": "full-flag output mismatch",
    ABORT: "simulator abort (no DUT output)",
}

def _class_signal(cls: str) -> str:
    return cls.split("|", 1)[0]


def configure_classes(arms) -> None:
    """
    Set CLASS_ORDER from the defect categories the runs actually found.

    The four FIFO categories keep their order; categories this script has no
    name for (another DUT's signals, such as a UART's tx_serial) follow in
    alphabetical order. The abort category always comes last and is kept
    even when no run aborted, since zero aborts is itself a result.
    """

    found = {cls for arm in arms.values() for cls in arm["first_by_class"]}
    known = [c for c in CLASS_TITLE if c != ABORT and c in found]
    other = sorted(c for c in found if c not in CLASS_TITLE and c != ABORT)
    CLASS_ORDER[:] = known + other + [ABORT]
    TARGET_CLASSES[:] = [c for c in CLASS_ORDER if c in found]


def class_title(cls: str) -> str:
    return CLASS_TITLE.get(cls) or f"{_class_signal(cls)} output mismatch"


def class_file(cls: str) -> str:
    stem = re.sub(r"[^0-9A-Za-z]+", "_", _class_signal(cls)).strip("_")
    return CLASS_FILE.get(cls) or f"fig_bugs_class_{stem}"


def class_short(cls: str) -> str:
    return CLASS_SHORT.get(cls, _class_signal(cls))


def class_word(cls: str) -> str:
    return CLASS_WORD.get(cls, _class_signal(cls))


def class_tex_header(cls: str) -> str:
    fifo = {
        "data_read|output_mismatch": "data\\_read",
        "empty|output_mismatch": "empty",
        "full|output_mismatch": "full",
    }
    return fifo.get(cls, _class_signal(cls).replace("_", "\\_"))


def class_csv(cls: str) -> str:
    if cls == ABORT:
        return "simulator_aborts"
    fifo = {
        "data_read|output_mismatch": "data_read_mismatch",
        "empty|output_mismatch": "empty_flag_mismatch",
        "full|output_mismatch": "full_flag_mismatch",
    }
    stem = re.sub(r"[^0-9A-Za-z]+", "_", _class_signal(cls)).strip("_")
    return fifo.get(cls, f"{stem}_mismatch")


def _generic_caption(cls: str):
    signal = _class_signal(cls).replace("_", "\\_")
    return (
        f"{signal} output mismatch.",
        f"Stimuli in which the DUT's {signal} output differed from the "
        "golden model.",
    )


plt.rcParams.update({
    "font.size": 10,
    "font.family": "DejaVu Sans",
    "axes.grid": True,
    "grid.alpha": 0.25,
    "axes.spines.top": False,
    "axes.spines.right": False,
})


def defect_class(record: Dict[str, Any]) -> str:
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


def load_arm(exp_dir: Path, strategy: str) -> Dict[str, Any]:
    """Per-class stimulus and record counts for one arm, from its event log."""

    runs = sorted((exp_dir / "runs" / strategy).glob("seed_*"))

    if not runs:
        raise FileNotFoundError(f"no runs/{strategy}/seed_* under {exp_dir}")

    if len(runs) > 1:
        print(
            f" [!] {exp_dir.name}/{strategy}: {len(runs)} seeds found; "
            "counts are summed across seeds."
        )

    stimuli_by_class: collections.Counter = collections.Counter()
    records_by_class: collections.Counter = collections.Counter()
    first_by_class: Dict[str, int] = {}
    executed = 0
    records = 0
    metrics_records = 0
    valid_stimuli = 0
    invalid_stimuli = 0
    valid_curve = []
    n_txn = None

    for run in runs:
        metrics = json.loads((run / "metrics.json").read_text(encoding="utf-8"))
        metrics_records += int(metrics.get("mismatch_records") or 0)
        n_txn = metrics.get("num_transactions") or n_txn

        index = 0

        for line in (run / "live_events.jsonl").read_text(encoding="utf-8").splitlines():
            try:
                event = json.loads(line)
            except ValueError:
                continue

            if event.get("event") != "stimulus_evaluated":
                continue

            index += 1
            seen = set()

            for record in event.get("mismatches") or []:
                if not isinstance(record, dict):
                    continue

                cls = defect_class(record)
                records_by_class[cls] += 1
                records += 1
                seen.add(cls)

            for cls in seen:
                stimuli_by_class[cls] += 1
                first_by_class.setdefault(cls, index)

            if any(cls != ABORT for cls in seen):
                valid_stimuli += 1

            if ABORT in seen:
                invalid_stimuli += 1

            # Cumulative valid bugs after each stimulus, for plotting.
            valid_curve.append(valid_stimuli)

        executed += index

    # Refuse to draw from an event log that disagrees with the run's own
    # summary - that would mean a truncated or overwritten log.
    if records != metrics_records:
        raise ValueError(
            f"{exp_dir.name}/{strategy}: {records} records in live_events.jsonl "
            f"but {metrics_records} in metrics.json - log is incomplete"
        )

    return {
        "executed": executed,
        "records": records,
        "n_txn": int(n_txn) if n_txn else None,
        "stimuli_by_class": stimuli_by_class,
        "records_by_class": records_by_class,
        "first_by_class": first_by_class,
        "valid_stimuli": valid_stimuli,
        "invalid_stimuli": invalid_stimuli,
        "valid_curve": valid_curve,
    }


def save(figure, out_dir: Path, name: str) -> None:
    for suffix in ("png", "pdf"):
        figure.savefig(out_dir / f"{name}.{suffix}", dpi=200, bbox_inches="tight")
    plt.close(figure)
    print(f" wrote {out_dir / name}.png / .pdf")


def arm_label(strategy: str, label: str) -> str:
    return f"{STRATEGY_NAME[strategy]} · {label}"


def bar_style(strategy: str, label: str, llm_label: str) -> Dict[str, Any]:
    color = STRATEGY_COLOR[strategy]

    if label == llm_label:
        return {"color": color, "edgecolor": color}

    return {"color": "white", "edgecolor": color, "hatch": "////", "linewidth": 1.2}


def txn_text(stimuli: int, n_txn) -> str:
    return f"{stimuli} ({stimuli * n_txn} txn)" if n_txn else str(stimuli)


CLASS_FILE = {
    "data_read|output_mismatch": "fig_bugs_class_data_read",
    "empty|output_mismatch": "fig_bugs_class_empty",
    "full|output_mismatch": "fig_bugs_class_full",
    ABORT: "fig_bugs_class_abort",
}


def _draw_class_panel(axis, arms, labels, llm_label, cls: str) -> None:
    """Horizontal bars: stimuli that exposed ``cls``, one bar per method.

    Shared by the combined four-panel figure and the four standalone ones,
    so the two presentations cannot draw the counts differently.
    """

    order = [(s, lab) for s in STRATEGIES for lab in labels]
    y = np.arange(len(order))[::-1]
    values = [arms[(s, lab)]["stimuli_by_class"].get(cls, 0) for s, lab in order]
    top = max(values) or 1

    for yi, (s, lab), v in zip(y, order, values):
        axis.barh(yi, v, 0.66, **bar_style(s, lab, llm_label))
        axis.text(
            v + top * 0.02, yi, str(v),
            va="center", fontsize=8.5,
            color="#17202A" if v else "#8a9099",
        )

    axis.set_xlim(0, top * 1.25)
    axis.set_xlabel("stimuli that exposed it")
    axis.grid(axis="y", visible=False)
    axis.set_yticks(y)
    axis.set_yticklabels([arm_label(s, lab) for s, lab in order])

    # Aborts are not functional findings; a grey ground keeps that panel
    # from reading as one more bug category.
    if cls == ABORT:
        axis.set_facecolor("#f4f5f6")


def _seeding_legend(figure, labels, llm_label, y: float) -> None:
    other = next(lab for lab in labels if lab != llm_label)
    handles = [
        plt.Rectangle((0, 0), 1, 1, color="#555"),
        plt.Rectangle((0, 0), 1, 1, facecolor="white", edgecolor="#555", hatch="////"),
    ]
    figure.legend(
        handles, [f"{llm_label}-seeded", f"{other}-seeded"],
        loc="lower center", ncol=2, frameon=False, bbox_to_anchor=(0.5, y),
    )


def plot_by_class(arms, labels, llm_label, out_dir: Path) -> None:
    """All four defect classes side by side, each panel on its own scale."""

    figure, axes = plt.subplots(
        1, len(CLASS_ORDER), figsize=(max(7.0, 3.5 * len(CLASS_ORDER)), 4.2),
        sharey=True, squeeze=False,
    )
    axes = axes[0]

    for axis, cls in zip(axes, CLASS_ORDER):
        _draw_class_panel(axis, arms, labels, llm_label, cls)
        axis.set_title(
            class_title(cls), loc="left", fontsize=10,
            color="#6b7280" if cls == ABORT else "#17202A",
        )

    _seeding_legend(figure, labels, llm_label, -0.04)
    figure.tight_layout(rect=(0, 0.05, 1, 1))
    save(figure, out_dir, "fig_bugs_by_class")


def plot_by_class_split(arms, labels, llm_label, out_dir: Path) -> None:
    """
    One standalone, untitled figure per defect class.

    The class name goes in the LaTeX caption (write_split_captions), so each
    figure can sit beside the sentence that discusses that defect.
    """

    for cls in CLASS_ORDER:
        figure, axis = plt.subplots(figsize=(5.6, 3.9))
        _draw_class_panel(axis, arms, labels, llm_label, cls)
        _seeding_legend(figure, labels, llm_label, -0.02)
        figure.tight_layout(rect=(0, 0.08, 1, 1))
        save(figure, out_dir, class_file(cls))


def plot_classes_over_stimuli(arms, labels, llm_label, out_dir: Path) -> None:
    """
    Distinct defect classes found so far, one panel per search strategy.

    Small multiples rather than six lines on one axis: several arms step to
    the same class count at the same stimulus, and on a shared axis those
    lines lie exactly on top of each other and hide one another.
    """

    budget = max(a["executed"] for a in arms.values())
    n_txn = next((a["n_txn"] for a in arms.values() if a["n_txn"]), None)

    figure, axes = plt.subplots(
        1, len(STRATEGIES), figsize=(13, 4.0), sharey=True,
    )

    for axis, s in zip(axes, STRATEGIES):
        for lab in labels:
            arm = arms[(s, lab)]
            firsts = sorted(arm["first_by_class"].values())

            # Step up at the stimulus where each class first appeared.
            step_x, step_y, count = [1], [0], 0

            for first in firsts:
                step_x += [first, first]
                step_y += [count, count + 1]
                count += 1

            step_x.append(arm["executed"])
            step_y.append(count)

            is_llm = lab == llm_label

            axis.plot(
                step_x, step_y,
                color=STRATEGY_COLOR[s],
                lw=2.4 if is_llm else 2.0,
                ls="-" if is_llm else (0, (5, 3)),
                label=f"{lab}-seeded",
            )

            # Final count at the line's end; LLM above, pattern below, so
            # two lines ending on the same count keep separate labels.
            axis.annotate(
                str(count), (arm["executed"], count),
                textcoords="offset points",
                xytext=(5, 5 if is_llm else -13),
                fontsize=8.5, color=STRATEGY_COLOR[s],
            )

        axis.set_title(
            STRATEGY_NAME[s], loc="left", fontweight="bold",
            color=STRATEGY_COLOR[s],
        )
        axis.set_xscale("log")
        axis.set_xlim(1, budget * 1.8)
        axis.set_xticks([1, 10, 100, 500])
        axis.set_xticklabels(["1", "10", "100", "500"])
        axis.set_xlabel("stimuli executed (log scale)")
        axis.legend(frameon=False, fontsize=8.5, loc="lower right")

    axes[0].set_ylim(0, len(CLASS_ORDER) + 0.5)
    axes[0].set_yticks(range(len(CLASS_ORDER) + 1))
    axes[0].set_ylabel("distinct defect classes found")

    if n_txn:
        figure.text(
            0.5, -0.03, f"1 stimulus = {n_txn} transactions",
            ha="center", fontsize=9, color="#555",
        )

    figure.tight_layout()
    save(figure, out_dir, "fig_classes_over_stimuli")


def plot_stimuli_to_all(arms, labels, llm_label, out_dir: Path) -> None:
    """Stimuli until every one of the four classes had been found."""

    order = [(s, lab) for s in STRATEGIES for lab in labels]
    y = np.arange(len(order))[::-1]
    values = []

    for key in order:
        firsts = arms[key]["first_by_class"]
        values.append(
            max(firsts[c] for c in TARGET_CLASSES) if all(c in firsts for c in TARGET_CLASSES)
            else None
        )

    budget = max(a["executed"] for a in arms.values())
    figure, axis = plt.subplots(figsize=(7.4, 3.6))

    for yi, (s, lab), v in zip(y, order, values):
        arm = arms[(s, lab)]

        if v is None:
            axis.text(
                1.08, yi,
                f"never — found {len(arm['first_by_class'])} of {len(TARGET_CLASSES)}",
                va="center", fontsize=8.5, color="#8a9099",
            )
            continue

        axis.barh(yi, v, 0.62, **bar_style(s, lab, llm_label))
        axis.text(v * 1.08, yi, txn_text(v, arm["n_txn"]), va="center", fontsize=8.5)

    axis.set_xscale("log")
    axis.set_xlim(1, budget * 4)
    axis.set_ylim(-0.7, len(order) - 0.3)
    axis.set_xticks([1, 10, 100, 500])
    axis.set_xticklabels(["1", "10", "100", "500"])
    axis.set_yticks(y)
    axis.set_yticklabels([arm_label(s, lab) for s, lab in order])
    axis.set_xlabel(f"stimuli until {_all_or_one('all {n} defect classes were found', 'the defect class was found')} (log scale)")
    axis.grid(axis="y", visible=False)
    figure.tight_layout()
    save(figure, out_dir, "fig_stimuli_to_all")


def write_csv(arms, labels, out_dir: Path) -> None:
    path = out_dir / "bugs_by_class.csv"

    with path.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.writer(handle)
        writer.writerow([
            "arm", "defect_class", "stimuli_exposing", "mismatch_records",
            "first_found_at_stimulus", "first_found_at_transaction",
            "stimuli_executed",
        ])

        for s in STRATEGIES:
            for lab in labels:
                arm = arms[(s, lab)]
                for cls in CLASS_ORDER:
                    first = arm["first_by_class"].get(cls)
                    writer.writerow([
                        f"{s}_{lab}", cls,
                        arm["stimuli_by_class"].get(cls, 0),
                        arm["records_by_class"].get(cls, 0),
                        "" if first is None else first,
                        "" if first is None or not arm["n_txn"] else first * arm["n_txn"],
                        arm["executed"],
                    ])

    print(f" wrote {path}")


def write_captions(arms, labels, llm_label, out_dir: Path) -> None:
    # The non-LLM sweep's label, as given on the command line.
    other_label = next(lab for lab in labels if lab != llm_label)
    order = [(s, lab) for s in STRATEGIES for lab in labels]

    full = {k: arms[k]["stimuli_by_class"].get("full|output_mismatch", 0) for k in order}
    aborts = {k: arms[k]["stimuli_by_class"].get(ABORT, 0) for k in order}

    def name(k):
        return arm_label(*k).replace("·", "--")

    full_text = ", ".join(f"{name(k)} {v}" for k, v in full.items())
    abort_text = ", ".join(f"{name(k)} {v}" for k, v in aborts.items())

    blocks = [
        ("fig_bugs_by_class", "fig:merged-bugs-by-class",
         "\\textbf{Defect classes exposed, by method.} Number of stimuli (out "
         "of 500 per method) that exposed each defect class. Solid bars are "
         f"{llm_label}-seeded, hatched bars {other_label}-seeded; colour is the "
         "search strategy. Each panel has its own scale. Stimuli exposing "
         f"the full-flag mismatch: {full_text}. The shaded panel counts "
         "simulator aborts, which produce no DUT output and are not "
         f"functional findings: {abort_text}."),
        ("fig_classes_over_stimuli", "fig:merged-classes-over-stimuli",
         "\\textbf{Distinct defect classes found over the run.} Cumulative "
         "number of distinct defect classes, stepping at the stimulus where "
         "each class first appeared, one panel per search strategy. Solid "
         f"lines are {llm_label}-seeded, dashed "
         f"{other_label}-seeded. One seed per method."),
        ("fig_stimuli_to_all", "fig:merged-stimuli-to-all",
         f"\\textbf{{Stimuli until {_all_or_one('all {n} defect classes were found', 'the defect class was found')}.}} "
         f"Methods that {_all_or_one('never found all {n}', 'never found it')} within 500 stimuli are marked "
         "with the number they did find. One seed per method."),
    ]

    lines = []

    for stem, label, caption in blocks:
        lines.append(
            "\\begin{figure}[htp]\n"
            "  \\centering\n"
            f"  \\includegraphics[width=\\linewidth]{{{stem}.pdf}}\n"
            f"  \\caption{{{caption}}}\n"
            f"  \\label{{{label}}}\n"
            "\\end{figure}\n"
        )

    path = out_dir / "fig_merged_bugs_captions.tex"
    path.write_text("\n".join(lines), encoding="utf-8")
    print(f" wrote {path}")


def _summary_rows(arms, labels):
    """One row per method: counts per class, classes found, stimuli to all."""

    rows = []

    for s in STRATEGIES:
        for lab in labels:
            arm = arms[(s, lab)]
            firsts = arm["first_by_class"]
            to_all = (
                max(firsts[c] for c in TARGET_CLASSES)
                if all(c in firsts for c in TARGET_CLASSES) else None
            )
            rows.append({
                "strategy": s,
                "seeding": lab,
                "counts": [arm["stimuli_by_class"].get(c, 0) for c in CLASS_ORDER],
                "classes_found": len(firsts),
                "to_all": to_all,
                "to_all_txn": (
                    to_all * arm["n_txn"] if to_all and arm["n_txn"] else None
                ),
                "executed": arm["executed"],
            })

    return rows


def write_table(arms, labels, out_dir: Path) -> None:
    """
    The data behind fig_bugs_by_class and fig_stimuli_to_all, in one table.

    Written twice: a CSV for further analysis and a booktabs LaTeX table for
    the report. Counts are STIMULI that exposed a class, matching the figures.
    """

    rows = _summary_rows(arms, labels)

    csv_path = out_dir / "bugs_summary_table.csv"

    with csv_path.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.writer(handle)
        writer.writerow([
            "method", "stimuli_executed",
            *[class_csv(c) for c in CLASS_ORDER],
            f"classes_found_of_{len(TARGET_CLASSES)}",
            f"stimuli_until_all_{len(TARGET_CLASSES)}",
            f"transactions_until_all_{len(TARGET_CLASSES)}",
        ])

        for row in rows:
            writer.writerow([
                f"{row['strategy']}_{row['seeding']}", row["executed"],
                *row["counts"], row["classes_found"],
                "never" if row["to_all"] is None else row["to_all"],
                "never" if row["to_all_txn"] is None else row["to_all_txn"],
            ])

    print(f" wrote {csv_path}")

    executed = {row["executed"] for row in rows}
    budget = executed.pop() if len(executed) == 1 else None

    n_func = len(CLASS_ORDER) - 1
    summary_tabular = "\\begin{tabular}{l" + "r" * (n_func + 3) + "}"
    summary_group = (
        " & \\multicolumn{" + str(n_func) + "}{c}{Output mismatch} & & & \\\\"
    )
    summary_rule = "\\cmidrule(lr){2-" + str(n_func + 1) + "}"
    summary_header = (
        "Method & "
        + " & ".join(class_tex_header(c) for c in CLASS_ORDER[:-1])
        + " & Aborts & Classes & Stimuli to all "
        + str(len(TARGET_CLASSES)) + " \\\\"
    )

    lines = [
        "\\begin{table}[htp]",
        "\\centering\\small",
        "\\caption{\\textbf{Defect detection by method.} Number of stimuli"
        + (f" (out of {budget} per method)" if budget else "")
        + " that exposed each defect class, the number of distinct classes "
        f"found, and the stimuli until {_all_or_one('all {n} classes', 'that class')} had been found, with "
        "the corresponding simulated transactions in brackets. Simulator "
        "aborts produce no DUT output and are not functional findings. One "
        "seed per method.}",
        "\\label{tab:merged-bugs}",
        summary_tabular,
        "\\toprule",
        summary_group,
        summary_rule,
        summary_header,
        "\\midrule",
    ]

    for index, row in enumerate(rows):
        to_all = (
            "never" if row["to_all"] is None
            else f"{row['to_all']} ({row['to_all_txn']})" if row["to_all_txn"]
            else str(row["to_all"])
        )
        lines.append(
            f"{STRATEGY_NAME[row['strategy']]} -- {row['seeding']} & "
            + " & ".join(str(v) for v in row["counts"])
            + f" & {row['classes_found']} & {to_all} \\\\"
        )

        # A rule between strategies, so each pair reads as a unit.
        if index % len(labels) == len(labels) - 1 and index != len(rows) - 1:
            lines.append("\\addlinespace[2pt]")

    lines += ["\\bottomrule", "\\end{tabular}", "\\end{table}", ""]

    tex_path = out_dir / "bugs_summary_table.tex"
    tex_path.write_text("\n".join(lines), encoding="utf-8")
    print(f" wrote {tex_path}")


def write_split_captions(arms, labels, llm_label, out_dir: Path) -> None:
    """LaTeX figure blocks for the four standalone per-class figures."""

    other = next(lab for lab in labels if lab != llm_label)
    style = (
        f"Solid bars are {llm_label}-seeded, hatched bars {other}-seeded; "
        "colour is the search strategy."
    )

    body = {
        "data_read|output_mismatch": (
            "data\\_read output mismatch.",
            "Stimuli in which the DUT's data output differed from the "
            "golden model.",
        ),
        "empty|output_mismatch": (
            "Empty-flag output mismatch.",
            "Stimuli in which the DUT's empty flag differed from the golden "
            "model.",
        ),
        "full|output_mismatch": (
            "Full-flag output mismatch.",
            "Stimuli in which the DUT's full flag differed from the golden "
            "model. Exposing it requires first filling the FIFO, which makes "
            "it the hardest functional defect to reach.",
        ),
        ABORT: (
            "Simulator aborts.",
            "Stimuli whose DUT simulation aborted and produced no output. "
            "Nothing was compared, so these are not functional findings.",
        ),
    }

    executed = {a["executed"] for a in arms.values()}
    budget = f" (out of {executed.pop()} per method)" if len(executed) == 1 else ""

    blocks = []

    for cls in CLASS_ORDER:
        head, text = body.get(cls, _generic_caption(cls))
        stem = class_file(cls)
        label = "fig:" + stem[len("fig_"):].replace("_", "-")
        blocks.append(
            "\\begin{figure}[htp]\n"
            "  \\centering\n"
            f"  \\includegraphics[width=0.62\\linewidth]{{{stem}.pdf}}\n"
            f"  \\caption{{\\textbf{{{head}}} {text} Counts are stimuli{budget}. "
            f"{style}}}\n"
            f"  \\label{{{label}}}\n"
            "\\end{figure}\n"
        )

    path = out_dir / "fig_bugs_by_class_split_captions.tex"
    path.write_text("\n".join(blocks), encoding="utf-8")
    print(f" wrote {path}")


VALID_COLOR = "#2E7D5B"
INVALID_COLOR = "#B8BEC4"


def plot_valid_invalid(arms, labels, out_dir: Path) -> None:
    """
    Bugs per method, split into valid and invalid.

    valid    a stimulus with at least one output mismatch: the DUT produced
             output and it disagreed with the golden model
    invalid  a stimulus whose DUT simulation aborted: no output was produced,
             so nothing was compared

    Counted per stimulus. An aborted stimulus has no output and therefore
    no output mismatch, so the two groups are disjoint and stack to the
    total number of bug-detecting stimuli.
    """

    order = [(s, lab) for s in STRATEGIES for lab in labels]
    valid = np.array([arms[k]["valid_stimuli"] for k in order])
    invalid = np.array([arms[k]["invalid_stimuli"] for k in order])
    total = valid + invalid
    top = float(total.max()) or 1.0
    x = np.arange(len(order))

    figure, axis = plt.subplots(figsize=(8.4, 4.6))

    axis.bar(
        x, valid, 0.6, color=VALID_COLOR,
        label="valid bugs (output mismatch against the golden model)",
    )
    axis.bar(
        x, invalid, 0.6, bottom=valid, color=INVALID_COLOR,
        label="invalid bugs (simulator abort, no output compared)",
    )

    for i, (v, iv, t) in enumerate(zip(valid, invalid, total)):
        axis.text(
            i, t + top * 0.015, f"{t}",
            ha="center", va="bottom", fontsize=9.5, fontweight="bold",
        )

        # Segment counts inside the bar when there is room, beside it when
        # the segment is too thin to hold a number.
        for value, centre, inside_color in (
            (v, v / 2, "white"),
            (iv, v + iv / 2, "#17202A"),
        ):
            if value == 0:
                continue
            if value >= top * 0.06:
                axis.text(
                    i, centre, str(value), ha="center", va="center",
                    fontsize=8.5, color=inside_color,
                )
            else:
                axis.text(
                    i + 0.33, centre, str(value), ha="left", va="center",
                    fontsize=8, color="#6b7280",
                )

    axis.set_xticks(x)
    axis.set_xticklabels([f"{STRATEGY_NAME[s]}\n{lab}" for s, lab in order])
    axis.set_ylabel("stimuli that detected a bug")
    axis.set_ylim(0, top * 1.12)
    axis.grid(axis="x", visible=False)

    handles, names = axis.get_legend_handles_labels()
    figure.legend(
        handles, names, loc="lower center", ncol=1, frameon=False,
        bbox_to_anchor=(0.5, -0.06), fontsize=9,
    )
    figure.tight_layout(rect=(0, 0.1, 1, 1))
    save(figure, out_dir, "fig_bugs_valid_invalid")

    # Data behind the figure, including record counts for reference.
    path = out_dir / "bugs_valid_invalid.csv"

    with path.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.writer(handle)
        writer.writerow([
            "method", "stimuli_executed", "total_bug_stimuli",
            "valid_bug_stimuli", "invalid_bug_stimuli",
            "valid_mismatch_records", "invalid_mismatch_records",
        ])

        for (s, lab), v, iv, t in zip(order, valid, invalid, total):
            arm = arms[(s, lab)]
            recs = arm["records_by_class"]
            writer.writerow([
                f"{s}_{lab}", arm["executed"], t, v, iv,
                sum(n for c, n in recs.items() if c != ABORT),
                recs.get(ABORT, 0),
            ])

    print(f" wrote {path}")

    executed = {arms[k]["executed"] for k in order}
    budget = f" out of {executed.pop()}" if len(executed) == 1 else ""

    caption = (
        "\\begin{figure}[htp]\n"
        "  \\centering\n"
        "  \\includegraphics[width=0.8\\linewidth]{fig_bugs_valid_invalid.pdf}\n"
        "  \\caption{\\textbf{Valid and invalid bugs by method.} Number of "
        f"stimuli{budget} that detected a bug. \\emph{{Valid}} bugs are "
        "stimuli in which the DUT produced output that disagreed with the "
        "golden model (data, empty-flag or full-flag mismatch). "
        "\\emph{Invalid} bugs are stimuli whose DUT simulation aborted, so "
        "no output was produced and nothing was compared. The two are "
        "disjoint and sum to the total above each bar. One seed per method.}\n"
        "  \\label{fig:bugs-valid-invalid}\n"
        "\\end{figure}\n"
    )

    caption_path = out_dir / "fig_bugs_valid_invalid_caption.tex"
    caption_path.write_text(caption, encoding="utf-8")
    print(f" wrote {caption_path}")


CLASS_SHORT = {
    "data_read|output_mismatch": "data_read",
    "empty|output_mismatch": "empty",
    "full|output_mismatch": "full",
    ABORT: "abort",
}


def _discovery_events(arm):
    """[(stimulus, [short class names first found there], valid bugs so far)]."""

    by_stimulus = collections.defaultdict(list)

    for cls in CLASS_ORDER:
        if cls in arm["first_by_class"]:
            by_stimulus[arm["first_by_class"][cls]].append(cls)

    curve = arm["valid_curve"]

    return [
        (stim, [class_short(c) for c in classes], curve[stim - 1])
        for stim, classes in sorted(by_stimulus.items())
    ]


CLASS_WORD = {
    "data_read|output_mismatch": "data",
    "empty|output_mismatch": "empty flag",
    "full|output_mismatch": "full flag",
    ABORT: "abort",
}


def _discovery_clusters(arm, gap: int = 2):
    """
    Category discoveries grouped when they fall within ``gap`` stimuli.

    Returns [(first_stimulus, last_stimulus, [category words], valid bugs
    at the last stimulus)]. Discoveries a stimulus or two apart would put
    two labels on the same spot, so they share one.
    """

    found = sorted(
        (stim, cls)
        for cls, stim in arm["first_by_class"].items()
    )

    clusters = []

    for stim, cls in found:
        if clusters and stim - clusters[-1][1] <= gap:
            first, _, words = clusters[-1]
            clusters[-1] = (first, stim, words + [class_word(cls)])
        else:
            clusters.append((stim, stim, [class_word(cls)]))

    curve = arm["valid_curve"]

    return [
        (first, last, words, curve[last - 1])
        for first, last, words in clusters
    ]


def _badge(axis, x, y, number, color, filled, **kwargs):
    """A small numbered circle, filled or hollow to match the seeding's dot."""

    return axis.annotate(
        str(number), (x, y),
        fontsize=7.5, fontweight="bold",
        color="white" if filled else color,
        ha="center", va="center",
        bbox=dict(
            boxstyle="circle,pad=0.22",
            fc=color if filled else "white", ec=color, lw=1.2,
        ),
        zorder=7, annotation_clip=False,
        **kwargs,
    )


def plot_bugs_over_stimuli(
    arms, labels, llm_label, out_dir: Path,
    strategies=None,
    stem: str = "fig_bugs_over_stimuli_categories",
    write_data: bool = True,
) -> None:
    """
    Cumulative valid bugs, one panel per strategy, discoveries labelled.

    Square-root x axis: new categories are found in the first few dozen
    stimuli while bugs keep accumulating to 500, and a square root gives
    the early stretch room without the exponential-looking bend a log axis
    puts on a steadily rising count.
    """

    strategies = list(strategies or STRATEGIES)
    budget = max(a["executed"] for a in arms.values())
    n_txn = next((a["n_txn"] for a in arms.values() if a["n_txn"]), None)
    top = max(max(a["valid_curve"] or [0]) for a in arms.values()) or 1

    def forward(v):
        return np.sqrt(np.clip(v, 0, None))

    def inverse(v):
        return np.square(v)

    style = {
        "axes.edgecolor": "#b6bcc3",
        "axes.labelcolor": "#1f2937",
        "xtick.color": "#4b5563",
        "ytick.color": "#4b5563",
        "axes.labelsize": 10.5,
        "xtick.labelsize": 9.5,
        "ytick.labelsize": 9.5,
    }

    with plt.rc_context(style):
        single = len(strategies) == 1
        figure, axes = plt.subplots(
            1, len(strategies),
            figsize=(5.8, 4.9) if single else (14, 4.9),
            sharey=True, squeeze=False,
        )
        axes = axes[0]

        for axis, s in zip(axes, strategies):
            color = STRATEGY_COLOR[s]
            pending = []

            for lab in labels:
                arm = arms[(s, lab)]
                is_llm = lab == llm_label
                firsts = arm["first_by_class"]

                if all(c in firsts for c in TARGET_CLASSES):
                    outcome = f"all {len(TARGET_CLASSES)} by stimulus {max(firsts.values())}"
                else:
                    outcome = f"{len(firsts)} of {len(TARGET_CLASSES)} categories found"

                xs = np.arange(1, len(arm["valid_curve"]) + 1)
                axis.plot(
                    xs, arm["valid_curve"],
                    color=color,
                    lw=2.6 if is_llm else 2.0,
                    ls="-" if is_llm else (0, (6, 3)),
                    label=f"{lab}-seeded: {outcome}",
                    solid_capstyle="round",
                    zorder=2,
                )

                for first, last, words, count in _discovery_clusters(arm):
                    axis.plot(
                        last, count, marker="o", ms=7.5, linestyle="none",
                        mfc=color if is_llm else "white", mec=color, mew=1.8,
                        zorder=4, clip_on=False,
                    )

                    pending.append(
                        (is_llm, last, count, " + ".join(words))
                    )

            # Discoveries crowd the first few stimuli, so the category text
            # does not go next to the dots. Each dot gets a small numbered
            # badge (llm below its line, other seeding above), and the
            # numbers are explained in a key in the panel's empty top-left.
            key_row = 0

            for seeding_is_llm in (True, False):
                entries = [p for p in pending if p[0] is seeding_is_llm]
                entries.sort(key=lambda item: item[1])

                for number, (_, x, y, text) in enumerate(entries, start=1):
                    _badge(
                        axis, x, y, number, color, seeding_is_llm,
                        xytext=(9, -12 if seeding_is_llm else 12),
                        textcoords="offset points",
                    )

                    key_y = 0.79 - key_row * 0.068
                    _badge(
                        axis, 0.045, key_y, number, color, seeding_is_llm,
                        xycoords="axes fraction",
                    )
                    axis.text(
                        0.085, key_y, text,
                        transform=axis.transAxes,
                        ha="left", va="center", fontsize=8.6, color="#1f2937",
                    )
                    key_row += 1

            axis.set_xscale("function", functions=(forward, inverse))
            axis.set_xlim(0, budget)
            axis.set_xticks([0, 10, 50, 100, 200, 300, 400, 500])
            axis.set_ylim(-top * 0.08, top * 1.12)
            axis.set_title(
                STRATEGY_NAME[s], loc="left", fontsize=12,
                fontweight="bold", color=color, pad=8,
            )
            # The standalone figures state the scale in their caption.
            axis.set_xlabel(
                "Stimuli executed" if single
                else "Stimuli executed (square-root scale)"
            )
            axis.grid(axis="x", visible=False)
            axis.grid(axis="y", alpha=0.28)
            axis.axhline(0, color="#d1d5db", lw=0.8, zorder=1)
            axis.legend(
                frameon=False, fontsize=8.8, loc="upper left",
                handlelength=2.6,
            )

        axes[0].set_ylabel("Valid bugs found (cumulative)")

        note = (
            "Dot: the stimulus where a new defect category was first found "
            f"(filled: {llm_label}-seeded, hollow: other). Valid bug: a "
            "stimulus whose DUT output mismatched the golden model. Abort: "
            "the simulator produced no output."
        )
        if n_txn:
            note += f"  1 stimulus = {n_txn} transactions."

        # The standalone per-strategy figures carry this in their caption
        # (write_discovery_split_captions), so they have no footnote.
        if not single:
            figure.text(0.012, -0.01, note, fontsize=8.8, color="#6b7280",
                        ha="left", va="top")
        figure.tight_layout(rect=(0, 0.03, 1, 1))
        save(figure, out_dir, stem)

    if not write_data:
        return

    # ----- data behind the dots -------------------------------------------
    path = out_dir / "bugs_discovery_events.csv"

    with path.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.writer(handle)
        writer.writerow([
            "method", "stimulus", "transaction", "new_categories",
            "valid_bugs_so_far", "categories_found_so_far",
        ])

        for s in STRATEGIES:
            for lab in labels:
                arm = arms[(s, lab)]
                found = 0
                for stim, names, count in _discovery_events(arm):
                    found += len(names)
                    writer.writerow([
                        f"{s}_{lab}", stim,
                        stim * arm["n_txn"] if arm["n_txn"] else "",
                        " + ".join(names), count, found,
                    ])

    print(f" wrote {path}")

    other = next(lab for lab in labels if lab != llm_label)
    caption = (
        "\\begin{figure*}[htp]\n"
        "  \\centering\n"
        "  \\includegraphics[width=\\linewidth]{fig_bugs_over_stimuli_categories.pdf}\n"
        "  \\caption{\\textbf{Valid bugs over the run, and when each defect "
        "category was first found.} One panel per search strategy; solid "
        f"lines are {llm_label}-seeded, dashed lines {other}-seeded. Each line "
        "is the cumulative number of stimuli whose DUT output mismatched the "
        "golden model. Dots mark the stimulus at which a new defect category "
        "was first found, numbered in the order found and explained in each panel's key (filled badges: llm-seeded, hollow: other); categories found within "
        "two stimuli of each other share a number. The x axis uses a "
        "square-root scale so the early discoveries are legible. An abort is "
        "a simulator failure that produced no DUT output, not a functional "
        "bug. One seed per method.}\n"
        "  \\label{fig:bugs-over-stimuli-categories}\n"
        "\\end{figure*}\n"
    )

    caption_path = out_dir / "fig_bugs_over_stimuli_categories_caption.tex"
    caption_path.write_text(caption, encoding="utf-8")
    print(f" wrote {caption_path}")


def plot_bugs_over_stimuli_split(arms, labels, llm_label, out_dir: Path) -> None:
    """The discovery figure as one standalone figure per strategy."""

    for s in STRATEGIES:
        plot_bugs_over_stimuli(
            arms, labels, llm_label, out_dir,
            strategies=[s], stem=f"fig_bugs_over_stimuli_{s}",
            write_data=False,
        )


def write_discovery_table(arms, labels, llm_label, out_dir: Path) -> None:
    """
    The discovery figure as a table: the first stimulus at which each method
    found each defect category, plus how the run ended.

    CSV carries stimuli and transactions; the LaTeX table carries stimuli,
    with the conversion stated in its caption.
    """

    words = {
        "data_read|output_mismatch": "data_read",
        "empty|output_mismatch": "empty flag",
        "full|output_mismatch": "full flag",
        ABORT: "abort",
    }

    rows = []

    for s in STRATEGIES:
        for lab in labels:
            arm = arms[(s, lab)]
            firsts = arm["first_by_class"]
            rows.append({
                "method": f"{STRATEGY_NAME[s]} -- {lab}",
                "key": f"{s}_{lab}",
                "firsts": [firsts.get(c) for c in CLASS_ORDER],
                "found": len(firsts),
                "all4": (
                    max(firsts.values())
                    if all(c in firsts for c in TARGET_CLASSES) else None
                ),
                "valid": arm["valid_stimuli"],
                "aborted": arm["invalid_stimuli"],
                "executed": arm["executed"],
                "n_txn": arm["n_txn"],
            })

    csv_path = out_dir / "bugs_discovery_table.csv"

    with csv_path.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.writer(handle)
        header = ["method"]
        for cls in CLASS_ORDER:
            header += [
                f"first_{words.get(cls, _class_signal(cls)).replace(' ', '_')}_stimulus",
                f"first_{words.get(cls, _class_signal(cls)).replace(' ', '_')}_transaction",
            ]
        header += [
            f"categories_found_of_{len(TARGET_CLASSES)}",
            f"all_{len(TARGET_CLASSES)}_found_at_stimulus",
            "valid_bug_stimuli", "aborted_stimuli", "stimuli_executed",
        ]
        writer.writerow(header)

        for row in rows:
            cells = [row["key"]]
            for first in row["firsts"]:
                cells += [
                    "never" if first is None else first,
                    "never" if first is None or not row["n_txn"]
                    else first * row["n_txn"],
                ]
            cells += [
                row["found"],
                "never" if row["all4"] is None else row["all4"],
                row["valid"], row["aborted"], row["executed"],
            ]
            writer.writerow(cells)

    print(f" wrote {csv_path}")

    n_txn = next((r["n_txn"] for r in rows if r["n_txn"]), None)
    executed = {r["executed"] for r in rows}
    budget = executed.pop() if len(executed) == 1 else None

    def cell(value):
        return "--" if value is None else str(value)

    n_classes = len(CLASS_ORDER)
    discovery_tabular = "\\begin{tabular}{l" + "r" * (n_classes + 4) + "}"
    discovery_group = (
        " & \\multicolumn{" + str(n_classes) + "}{c}{First found at stimulus} & & & "
        "\\multicolumn{2}{c}{Stimuli" + (f" (of {budget})" if budget else "") + "} \\\\"
    )
    discovery_rule = (
        "\\cmidrule(lr){2-" + str(n_classes + 1) + "}\\cmidrule(lr){"
        + str(n_classes + 4) + "-" + str(n_classes + 5) + "}"
    )
    discovery_header = (
        "Method & "
        + " & ".join("abort" if c == ABORT else class_tex_header(c) for c in CLASS_ORDER)
        + " & Found & All " + str(len(TARGET_CLASSES)) + " by & Valid & Aborted \\\\"
    )

    lines = [
        "\\begin{table}[htp]",
        "\\centering\\small",
        "\\caption{\\textbf{When each defect category was first found.} "
        "Stimulus at which each method first exposed each defect category "
        "(-- : never found"
        + (f" within {budget} stimuli" if budget else "")
        + f"), the number of categories found, the stimulus by which {_all_or_one('all {n}', 'it')} "
        "had been found, and how the run ended: stimuli with a valid bug "
        "(DUT output mismatched the golden model) and stimuli that aborted "
        "the simulator."
        + (f" One stimulus is {n_txn} transactions." if n_txn else "")
        + " One seed per method.}",
        "\\label{tab:bug-discovery}",
        discovery_tabular,
        "\\toprule",
        discovery_group,
        discovery_rule,
        discovery_header,
        "\\midrule",
    ]

    for index, row in enumerate(rows):
        lines.append(
            f"{row['method']} & "
            + " & ".join(cell(v) for v in row["firsts"])
            + f" & {row['found']} & {cell(row['all4'])} & {row['valid']} & "
            f"{row['aborted']} \\\\"
        )
        if index % len(labels) == len(labels) - 1 and index != len(rows) - 1:
            lines.append("\\addlinespace[2pt]")

    lines += ["\\bottomrule", "\\end{tabular}", "\\end{table}", ""]

    tex_path = out_dir / "bugs_discovery_table.tex"
    tex_path.write_text("\n".join(lines), encoding="utf-8")
    print(f" wrote {tex_path}")


def write_discovery_split_captions(arms, labels, llm_label, out_dir: Path) -> None:
    """LaTeX figure blocks for the three per-strategy discovery figures."""

    other = next(lab for lab in labels if lab != llm_label)
    n_txn = next((a["n_txn"] for a in arms.values() if a["n_txn"]), None)
    txn_note = f" One stimulus is {n_txn} transactions." if n_txn else ""
    blocks = []

    for s in STRATEGIES:
        name = STRATEGY_NAME[s]
        blocks.append(
            "\\begin{figure}[htp]\n"
            "  \\centering\n"
            f"  \\includegraphics[width=0.62\\linewidth]{{fig_bugs_over_stimuli_{s}.pdf}}\n"
            f"  \\caption{{\\textbf{{{name}: valid bugs and defect-category "
            "discoveries.} Cumulative stimuli whose DUT output mismatched the "
            f"golden model; solid line {llm_label}-seeded, dashed line "
            f"{other}-seeded. Numbered badges mark the stimulus at which a new "
            f"defect category was first found (filled: {llm_label}-seeded, "
            "hollow: "
            f"{other}-seeded), and the key in the panel names each category. "
            "Square-root x axis. A valid bug is a stimulus whose DUT output "
            "mismatched the golden model; an abort is a simulator failure "
            f"that produced no DUT output.{txn_note} One seed per method.}}\n"
            f"  \\label{{fig:bugs-over-stimuli-{s}}}\n"
            "\\end{figure}\n"
        )

    path = out_dir / "fig_bugs_over_stimuli_split_captions.tex"
    path.write_text("\n".join(blocks), encoding="utf-8")
    print(f" wrote {path}")


def parse_source(token: str) -> Tuple[str, Path]:
    if "=" not in token:
        sys.exit(f"expected <label>=<exp_dir>, got: {token}")

    label, _, raw = token.partition("=")
    return label.strip(), Path(raw.strip())


def main() -> None:
    ap = argparse.ArgumentParser(description="Bug figures for a merged experiment.")
    ap.add_argument("sources", nargs=2, metavar="LABEL=EXP_DIR")
    ap.add_argument("--out", required=True)
    ap.add_argument("--llm-label", default="llm",
                    help="Which source label is the LLM-seeded sweep (solid bars).")
    args = ap.parse_args()

    sources = [parse_source(t) for t in args.sources]
    labels = [lab for lab, _ in sources]

    if args.llm_label not in labels:
        ap.error(f"--llm-label {args.llm_label!r} is not one of {labels}")

    # LLM arms first in every figure.
    sources.sort(key=lambda item: item[0] != args.llm_label)
    labels = [lab for lab, _ in sources]

    arms = {
        (s, lab): load_arm(exp, s)
        for lab, exp in sources
        for s in STRATEGIES
    }

    configure_classes(arms)

    out_dir = Path(args.out)
    out_dir.mkdir(parents=True, exist_ok=True)

    plot_by_class(arms, labels, args.llm_label, out_dir)
    plot_classes_over_stimuli(arms, labels, args.llm_label, out_dir)
    plot_stimuli_to_all(arms, labels, args.llm_label, out_dir)
    write_csv(arms, labels, out_dir)
    plot_by_class_split(arms, labels, args.llm_label, out_dir)
    write_table(arms, labels, out_dir)
    write_split_captions(arms, labels, args.llm_label, out_dir)
    plot_valid_invalid(arms, labels, out_dir)
    plot_bugs_over_stimuli(arms, labels, args.llm_label, out_dir)
    plot_bugs_over_stimuli_split(arms, labels, args.llm_label, out_dir)
    write_discovery_table(arms, labels, args.llm_label, out_dir)
    write_discovery_split_captions(arms, labels, args.llm_label, out_dir)
    write_captions(arms, labels, args.llm_label, out_dir)


if __name__ == "__main__":
    main()
