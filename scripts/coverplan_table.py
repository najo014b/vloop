"""
Emit the coverage plan as a LaTeX table, one column per stimulus length.

    python scripts/coverplan_table.py \
        --runs output/generic_runs/txn_n10 output/generic_runs/txn_n20 \
               output/generic_runs/txn_n50 output/generic_runs/txn_n80 \
               output/generic_runs/txn_n100 \
        --out output/experiments/txn_sweep_generic1/results

Three stacked sections: per-bin hit rate, the coverage each length
reached, and what reaching it cost.

Cells are HIT RATE, not raw hit count. A run that retires every bin
stops early (stop_reason ``all_bins_completed``), so the arms do not all
execute the same number of stimuli, and a raw count would rank a long
arm below a short one purely for having finished sooner.

Bins that cannot fire at a given length are printed as a dash rather
than as zero: an internal counter moves at most one step per
transaction, so a bin at "count == DEPTH" is out of reach below DEPTH+1
transactions. Scoring that as a miss would read as a search failure when
the bin was never on the table.

``collect()`` is shared with scripts/coverplan_figures.py so the table
and the figures can never disagree about the same run.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any, Dict, Optional, Sequence

ROOT_DIR = Path(__file__).resolve().parents[1]

if str(ROOT_DIR / "verif") not in sys.path:
    sys.path.insert(0, str(ROOT_DIR / "verif"))

sys.path.insert(0, str(Path(__file__).resolve().parent))

from analyze_transactions import (  # noqa: E402
    auc,
    from_run_generic,
    reachable_bins,
    to_bins,
)

CATEGORIES_PATH = (
    ROOT_DIR / "verif" / "core" / "strategies" / "bin_categories.json"
)

CATEGORY_ORDER = ["basic", "state_aware", "corner_case"]

# LaTeX-special characters that occur in bin descriptions and category
# names ("state_aware", "0x00FF", "count == DEPTH-1").
_ESCAPES = {
    "\\": r"\textbackslash{}",
    "&": r"\&",
    "%": r"\%",
    "$": r"\$",
    "#": r"\#",
    "_": r"\_",
    "{": r"\{",
    "}": r"\}",
    "~": r"\textasciitilde{}",
    "^": r"\textasciicircum{}",
}


def tex(text: str) -> str:
    return "".join(_ESCAPES.get(ch, ch) for ch in str(text))


def load_categories() -> Dict[str, Dict[str, str]]:
    try:
        raw = json.loads(CATEGORIES_PATH.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}

    return raw.get("categories", {})


def load_adapter_for(dut: str):
    from core.adapter import load_adapter

    return load_adapter(
        str(ROOT_DIR / "verif" / dut)
        if not Path(dut).is_dir()
        else dut
    )


def minimum_full_length(adapter, ceiling: int = 512) -> Optional[int]:
    """
    Shortest stimulus at which every bin can fire.

    Scanned rather than derived from DEPTH, so it stays right for a DUT
    whose deepest bin is not the counter maximum.
    """

    total = len(adapter.all_bins)
    low, high = 1, ceiling

    if len(reachable_bins(adapter, high)) < total:
        return None

    while low < high:
        mid = (low + high) // 2

        if len(reachable_bins(adapter, mid)) >= total:
            high = mid
        else:
            low = mid + 1

    return low


def unfinished(run_dir: Path) -> bool:
    """
    True when a run_generic.py run is still going, or died part-way.

    The engine emits ``run_complete`` as its last live event. Until then
    the directory is a mix of two runs: live_events.jsonl has been
    truncated and restarted, while bin_coverage_report.json and the
    gen*_status.json files are still whatever the PREVIOUS run left. Hit
    rates computed across that mixture exceed 100%, so such a directory
    has to be refused rather than charted.
    """

    events = Path(run_dir) / "live_events.jsonl"

    if not events.is_file():
        return False

    with events.open(encoding="utf-8") as handle:
        for line in handle:
            if '"run_complete"' in line:
                return False

    return True


def load_per_run_table(path: Path) -> Dict[int, Dict[str, str]]:
    """{num_transactions: row} from a previously written per_run_table.csv."""

    if not path.is_file():
        return {}

    import csv

    rows: Dict[int, Dict[str, str]] = {}

    with path.open(encoding="utf-8", newline="") as handle:
        for row in csv.DictReader(handle):
            try:
                rows[int(row["num_transactions"])] = row
            except (KeyError, ValueError):
                continue

    return rows


def _maybe_int(text: str) -> Optional[int]:
    try:
        return int(float(text))
    except (TypeError, ValueError):
        return None


def recovered_arm(
    run_dir: Path,
    table: Dict[int, Dict[str, str]],
) -> Optional[Dict[str, Any]]:
    """
    Rebuild a finished run's record after its live log was overwritten.

    Re-running into the same --run-name truncates live_events.jsonl and
    the per-stimulus dut/ tree, but leaves the finished run's aggregates:
    final_report.json still holds that run's cumulative per-bin hit
    counts. The per-stimulus figures it cannot hold - stimuli to first
    coverage, AUC - are taken from a per_run_table.csv written while the
    run was still intact, matched by stimulus length and cross-checked on
    the reachable-bin count so a stale row cannot be silently adopted.
    """

    report_path = run_dir / "final_report.json"
    config_path = run_dir / "run_config.json"

    if not report_path.is_file() or not config_path.is_file():
        return None

    report = json.loads(report_path.read_text(encoding="utf-8"))
    config = json.loads(config_path.read_text(encoding="utf-8"))

    length = config.get("num_transactions")
    row = table.get(int(length)) if length is not None else None

    if row is None:
        return None

    executed = _maybe_int(row.get("stimuli_executed", ""))

    if not executed:
        return None

    hits = report.get("bin_hit_counts", {})

    record: Dict[str, Any] = {
        "source": "recovered",
        "seed": _maybe_int(row.get("seed", "")) or 0,
        "num_transactions": int(length),
        "length": int(length),
        "stimuli_executed": executed,
        "hits": hits,
        "zero_hit_bins": report.get("uncovered_bins", []),
        "stop_reason": report.get("stop_reason", ""),
        "first_bug_at": _maybe_int(row.get("first_bug_at", "")),
        "mismatch_records": _maybe_int(row.get("mismatch_records", "")),
        "bugs_found": _maybe_int(row.get("bugs_found", "")),
        # Per-stimulus figures the aggregates cannot reproduce.
        "_row_reachable": _maybe_int(row.get("reachable_bins", "")),
        "_auc": row.get("auc_per_stimulus"),
        "_stimuli_to_common": _maybe_int(row.get("stimuli_to_common", "")),
        "_stimuli_to_reachable": _maybe_int(row.get("stimuli_to_reachable", "")),
    }

    return record


def load_arm(
    run_dir: Path,
    table: Optional[Dict[int, Dict[str, str]]] = None,
) -> Optional[Dict[str, Any]]:
    """Raw per-run facts: length, per-bin hits, stimuli executed."""

    run_dir = Path(run_dir)
    table = table or {}

    if unfinished(run_dir):
        record = recovered_arm(run_dir, table)

        if record is not None:
            print(
                f" [*] {run_dir.name}: a new run is in progress here, so the "
                "live log is not usable; recovered the FINISHED run from "
                "final_report.json + per_run_table.csv."
            )
            return record

        print(
            f" [!] {run_dir.name}: run still in progress (no run_complete "
            "event) and no recoverable finished run - skipped. Re-run this "
            "command once it finishes."
        )
        return None

    record = from_run_generic(run_dir)

    if record is None:
        metrics = run_dir / "metrics.json"

        if not metrics.is_file():
            print(f" [!] skipped (no run_config.json or metrics.json): {run_dir}")
            return None

        record = json.loads(metrics.read_text(encoding="utf-8"))

    report_path = run_dir / "bin_coverage_report.json"
    hits: Dict[str, int] = {}

    if report_path.is_file():
        report = json.loads(report_path.read_text(encoding="utf-8"))
        hits = report.get("bin_hit_counts", {})
        stop_reason = report.get("stop_reason", "")
    else:
        # run_strategy.py records no cumulative per-bin counter; fall back
        # to presence/absence so the table still builds, and say so.
        covered = {
            b for b in record.get("bin_category", {})
            if b not in set(record.get("zero_hit_bins", []))
        }
        hits = {b: (1 if b in covered else 0) for b in record.get("bin_category", {})}
        stop_reason = "" if not record.get("stopped_early") else "stopped_early"
        print(
            f" [!] {run_dir.name}: no bin_coverage_report.json, so hit RATES "
            "are unavailable; cells will read 0/100 only."
        )

    record["hits"] = hits
    record["stop_reason"] = stop_reason
    record["length"] = int(record["num_transactions"])

    return record


def collect(
    run_dirs: Sequence[Path],
    adapter,
    table: Optional[Dict[int, Dict[str, str]]] = None,
) -> Dict[str, Any]:
    """
    Everything the table and the figures both need, derived once.

    Returns {arms, lengths, reach, common, total, min_full}.
    """

    arms = [a for a in (load_arm(Path(p), table) for p in run_dirs) if a]

    if not arms:
        return {}

    arms.sort(key=lambda a: a["length"])

    total = len(adapter.all_bins)

    reach = {
        arm["length"]: reachable_bins(adapter, arm["length"])
        for arm in arms
    }

    common = min(len(reach[arm["length"]]) for arm in arms)

    for arm in arms:
        reachable = len(reach[arm["length"]])
        executed = arm["stimuli_executed"]

        arm["reachable"] = reachable
        arm["unreachable"] = total - reachable
        arm["covered"] = sum(
            1 for b in adapter.all_bins if arm["hits"].get(b, 0) > 0
        )
        arm["coverage_pct"] = round(100.0 * arm["covered"] / total, 1)

        # A recovered arm has no coverage_curve - its live log was
        # overwritten - so the per-stimulus figures come from the table
        # written while it was intact. Only trusted when that row agrees
        # with the reachability computed here for the same length, so a
        # row from a different sweep cannot be adopted by accident.
        row_ok = (
            arm.get("source") == "recovered"
            and arm.get("_row_reachable") == reachable
        )

        if row_ok:
            arm["auc"] = float(arm["_auc"])
            arm["stimuli_to_common"] = arm["_stimuli_to_common"]
            arm["stimuli_to_reachable"] = arm["_stimuli_to_reachable"]
        else:
            if arm.get("source") == "recovered":
                print(
                    f" [!] n={arm['length']}: recovered run's table row does "
                    "not match the reachability computed here; its "
                    "per-stimulus figures are dropped."
                )

            arm["auc"] = auc(arm, total) if arm.get("coverage_curve") else 0.0
            arm["stimuli_to_common"] = (
                to_bins(arm, common) if arm.get("coverage_curve") else None
            )
            arm["stimuli_to_reachable"] = (
                to_bins(arm, reachable) if arm.get("coverage_curve") else None
            )

        arm["transactions_simulated"] = executed * arm["length"]

        for key in ("common", "reachable"):
            stimuli = arm[f"stimuli_to_{key}"]
            arm[f"transactions_to_{key}"] = (
                None if stimuli is None else stimuli * arm["length"]
            )

        arm["rates"] = {
            b: (
                None
                if b not in reach[arm["length"]]
                else 100.0 * arm["hits"].get(b, 0) / (executed or 1)
            )
            for b in adapter.all_bins
        }

    return {
        "arms": arms,
        "lengths": [a["length"] for a in arms],
        "reach": reach,
        "common": common,
        "total": total,
        "min_full": minimum_full_length(adapter),
    }


def _row(label: str, values: Sequence[Any]) -> str:
    cells = " & ".join(
        r"\textemdash" if v is None else str(v) for v in values
    )
    return rf"\multicolumn{{3}}{{l}}{{{label}}} & {cells} \\"


def build(data: Dict[str, Any], adapter, caption: str, label: str) -> str:
    categories = load_categories()

    arms = data["arms"]
    lengths = data["lengths"]
    reach = data["reach"]
    common = data["common"]

    columns = "llp{4.6cm}" + "r" * len(arms)
    span = len(arms) + 3

    lines = [
        r"\begin{table}[htp]",
        r"\centering\small",
        rf"\caption{{{caption}}}",
        rf"\label{{{label}}}",
        rf"\begin{{tabular}}{{{columns}}}",
        r"\toprule",
        rf"Bin & Category & Bin description & \multicolumn{{{len(arms)}}}{{c}}"
        r"{$N$ transactions per stimulus} \\",
        rf"\cmidrule(lr){{4-{3 + len(arms)}}}",
        r" & & & " + " & ".join(str(n) for n in lengths) + r" \\",
        r"\midrule",
        rf"\multicolumn{{{span}}}{{l}}{{\emph{{Hit rate "
        r"(\% of stimuli executed)}} \\",
        r"\addlinespace[2pt]",
    ]

    # Bins grouped by category, so the three blocks the figures split on
    # read the same way here.
    ordered = sorted(
        adapter.all_bins,
        key=lambda b: (
            CATEGORY_ORDER.index(
                categories.get(b, {}).get("category", "basic")
            )
            if categories.get(b, {}).get("category", "basic") in CATEGORY_ORDER
            else len(CATEGORY_ORDER),
            adapter.all_bins.index(b),
        ),
    )

    for bin_id in ordered:
        meta = categories.get(bin_id, {})

        description = (
            adapter.bin_descriptions.get(bin_id)
            or meta.get("description", "")
        )

        cells = []

        for arm in arms:
            rate = arm["rates"][bin_id]
            cells.append(
                r"\textemdash" if rate is None else f"{rate:.1f}"
            )

        lines.append(
            f"{tex(bin_id)} & {tex(meta.get('category', ''))} & "
            f"{tex(description)} & " + " & ".join(cells) + r" \\"
        )

    lines += [
        r"\midrule",
        rf"\multicolumn{{{span}}}{{l}}{{\emph{{Coverage reached}}}} \\",
        r"\addlinespace[2pt]",
        _row("Bins reachable at this length", [a["reachable"] for a in arms]),
        _row("Bins unreachable at this length", [a["unreachable"] for a in arms]),
        _row("Bins covered", [a["covered"] for a in arms]),
        _row(
            r"Coverage of the full plan (\%)",
            [f"{a['coverage_pct']:.1f}" for a in arms],
        ),
        _row("AUC per stimulus", [f"{a['auc']:.3f}" for a in arms]),
        r"\midrule",
        rf"\multicolumn{{{span}}}{{l}}{{\emph{{Cost of reaching it}}}} \\",
        r"\addlinespace[2pt]",
        _row(
            f"Stimuli to the {common} common bins",
            [a["stimuli_to_common"] for a in arms],
        ),
        _row(
            f"Transactions to the {common} common bins",
            [a["transactions_to_common"] for a in arms],
        ),
        _row(
            "Stimuli to all reachable bins",
            [a["stimuli_to_reachable"] for a in arms],
        ),
        _row(
            "Transactions to all reachable bins",
            [a["transactions_to_reachable"] for a in arms],
        ),
        _row("Stimuli executed", [a["stimuli_executed"] for a in arms]),
        _row(
            "Transactions simulated",
            [a["transactions_simulated"] for a in arms],
        ),
        r"\bottomrule",
        r"\end{tabular}",
        r"\end{table}",
    ]

    # Unused when every arm reaches everything; kept so the reader can see
    # which bins the dashes refer to.
    missing = sorted(
        {
            b
            for arm in arms
            for b in adapter.all_bins
            if b not in reach[arm["length"]]
        }
    )

    if missing:
        lines.insert(
            len(lines) - 3,
            r"\addlinespace[2pt]"
            + rf"\multicolumn{{{span}}}{{l}}{{\footnotesize Dashed bins: "
            + tex(", ".join(missing))
            + r".} \\",
        )

    return "\n".join(lines) + "\n"


def default_caption(data: Dict[str, Any], adapter) -> str:
    arms = data["arms"]
    min_full = data["min_full"]

    seeds = {a.get("seed", 0) for a in arms}
    first_bugs = {a.get("first_bug_at") for a in arms}

    # `min_full` is the shortest length at which the best-case probe in
    # analyze_transactions reached every bin. It is an upper bound on the
    # true minimum, not the minimum itself - the probe spends one cycle
    # per action, where a cleverer stimulus can satisfy two bins at once
    # (a simultaneous write and read while full serves both). Reported as
    # what was measured, so the table never claims a bound it did not
    # establish.
    depth = adapter.constants.get("DEPTH")

    boundary = f"the DEPTH = {depth} boundary" if depth else "the counter boundary"

    caption = (
        f"{tex(adapter.name.upper())} coverage plan, per-bin hit rate, and "
        f"convergence summary across stimulus lengths $N$. A dash marks a "
        f"bin that cannot fire at that length: occupancy moves by at most "
        f"one per transaction, so the bins at {boundary} are out of reach "
        f"in short stimuli"
        + (
            f" (a best-case probe first reached every bin at $N = "
            f"{min_full}$)"
            if min_full
            else ""
        )
        + ". Hit rates are percentages of the "
        "stimuli each run executed, which differ because a run that "
        "retires every bin stops early."
    )

    if len(seeds) == 1:
        caption += " Every run used one seed."

    if len(first_bugs) == 1 and None not in first_bugs:
        caption += (
            f" Every run found its first bug at "
            f"stimulus~{first_bugs.pop()}."
        )

    if all(a["covered"] == a["reachable"] for a in arms):
        caption += (
            r" Every run covered 100\% of the bins reachable at its length."
        )

    return caption


def main() -> None:
    ap = argparse.ArgumentParser(
        description="LaTeX coverage-plan table, one column per length.")
    ap.add_argument("--runs", nargs="+", required=True, metavar="RUN_DIR",
                    help="Run directories, each with run_config.json and "
                         "bin_coverage_report.json.")
    ap.add_argument("--out", default=None,
                    help="Directory to write coverplan_table.tex into. "
                         "Prints to stdout when omitted.")
    ap.add_argument("--dut", default="duts/fifo",
                    help="DUT package, for bin order and the ceiling.")
    ap.add_argument("--per-run-table", default=None,
                    help="A per_run_table.csv from an earlier analysis, used "
                         "to recover the per-stimulus figures of a run whose "
                         "live log has since been overwritten by a re-run. "
                         "Defaults to <out>/per_run_table.csv.")
    ap.add_argument("--caption", default=None)
    ap.add_argument("--label", default="tab:coverplan_txn")
    args = ap.parse_args()

    adapter = load_adapter_for(args.dut)

    table_path = (
        Path(args.per_run_table) if args.per_run_table
        else (Path(args.out) / "per_run_table.csv" if args.out else None)
    )

    table = load_per_run_table(table_path) if table_path else {}

    data = collect([Path(p) for p in args.runs], adapter, table)

    if not data:
        ap.error("no usable run directories")

    caption = args.caption or default_caption(data, adapter)
    table = build(data, adapter, caption, args.label)

    if args.out:
        out_dir = Path(args.out).resolve()
        out_dir.mkdir(parents=True, exist_ok=True)
        path = out_dir / "coverplan_table.tex"
        path.write_text(table, encoding="utf-8")
        print(f" wrote {path}")
    else:
        print(table)


if __name__ == "__main__":
    main()
