"""
LaTeX table of LLM usage per model, built from output/llm_runs.

    python scripts/llm_usage_table.py
    python scripts/llm_usage_table.py --root output/llm_runs --out output/llm_runs

Writes llm_usage_table.tex and llm_usage_table.csv.

One row per run that recorded LLM usage (metrics.json -> llm_usage and
llm_validity). A model with no usable record - its runs finished without
using the LLM, or never finished - is not silently dropped: it gets a
"not measured" row with the reason read from its run.log, because an empty
row would read as a model that was tried and produced nothing.

Run folders are named inconsistently (``alias_huge``, ``openai_deepseek_ai_
DeepSeek_V4_Flash``, ``alias_deepseek-ai/DeepSeek-V4-Flash``), so folder
names are mapped back to model names via scripts/llm_models.json, and the
reasons of runs of the same model are merged into one row.

Params are not recorded by any run - llm_models.json holds only a
size_class - so that column is left as the \\val placeholder to fill in by
hand rather than inferred from a model name.
"""

from __future__ import annotations

import argparse
import csv
import json
import re
from pathlib import Path
from typing import Any, Dict, List, Optional

ROOT_DIR = Path(__file__).resolve().parents[1]
MODELS_JSON = ROOT_DIR / "scripts" / "llm_models.json"

COLUMNS = [
    "Configuration", "Params", "Calls", "Failed", "Retry \\%", "Time (s)",
    "Prompt tok", "Compl.\\ tok", "Accepted", "Backfills", "Valid frac",
]


def tex(text: str) -> str:
    return (
        str(text)
        .replace("\\", "\\textbackslash{}")
        .replace("_", "\\_")
        .replace("&", "\\&")
        .replace("%", "\\%")
    )


def known_models() -> Dict[str, str]:
    """{name or slug: model name} from llm_models.json."""

    try:
        raw = json.loads(MODELS_JSON.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}

    table: Dict[str, str] = {}

    for entry in raw.get("models", []):
        name = entry.get("name")
        if not name:
            continue
        table[name] = name
        if entry.get("slug"):
            table[entry["slug"]] = name
        if entry.get("model_string"):
            table[entry["model_string"].split(":", 1)[-1]] = name

    return table


def canonical(raw: str, models: Dict[str, str]) -> str:
    """Map a model string or run-folder name to the model's name."""

    candidate = raw.split(":", 1)[-1].replace("\\", "/")

    if candidate in models:
        return models[candidate]

    # "alias_deepseek-ai/DeepSeek-V4-Flash": a folder for a run whose model
    # string was wrongly prefixed with "alias-".
    for prefix in ("alias_", "alias-"):
        if candidate.startswith(prefix) and candidate[len(prefix):] in models:
            return models[candidate[len(prefix):]]

    # "alias_huge": a gateway alias not listed in llm_models.json.
    if candidate.startswith("alias_"):
        return "alias-" + candidate[len("alias_"):]

    return candidate


def reason_from_log(run_dir: Path) -> str:
    """Why a run has no usable LLM usage, in a few words."""

    log = run_dir / "run.log"
    body = log.read_text(encoding="utf-8", errors="replace") if log.exists() else ""

    match = re.search(r"LLM generator unavailable \(([^)]*)\)", body)
    if match:
        detail = match.group(1)
        if detail.lower().startswith("unknown model"):
            return "model not loaded (model string missing provider prefix)"
        return f"LLM generator unavailable: {detail[:60]}"

    failures = [line for line in body.splitlines() if "[LLM] batch" in line]
    if failures:
        timeouts = sum("timed out" in line for line in failures)
        limited = sum("429" in line for line in failures)
        bits = []
        if timeouts:
            bits.append(f"{timeouts} timeouts")
        if limited:
            bits.append(f"{limited} rate-limit (429) errors")
        return "run stopped early: " + (", ".join(bits) if bits else "LLM calls failed")

    if not (run_dir / "metrics.json").exists():
        return "run incomplete, no LLM usage recorded"

    return "no LLM usage recorded"


def collect(root: Path) -> Dict[str, Any]:
    models = known_models()
    measured: List[Dict[str, Any]] = []
    missing: Dict[str, List[str]] = {}

    run_dirs = sorted(
        {p.parent for p in root.rglob("metrics.json")}
        | {p.parent for p in root.rglob("run.log")}
    )

    for run_dir in run_dirs:
        if run_dir.name.startswith("_"):
            continue  # scratch probes such as _probe

        metrics_path = run_dir / "metrics.json"
        metrics = (
            json.loads(metrics_path.read_text(encoding="utf-8"))
            if metrics_path.exists() else {}
        )
        usage = metrics.get("llm_usage") or {}
        validity = metrics.get("llm_validity") or {}

        folder = "/".join(
            p for p in run_dir.relative_to(root).parts if not p.startswith("seed_")
        )
        name = canonical(metrics.get("llm_model") or folder, models)

        if usage.get("requests"):
            measured.append({
                "model": name,
                "seed_dir": run_dir.name,
                "run": str(run_dir.relative_to(root)),
                "calls": usage.get("requests"),
                "failed": usage.get("failed_requests"),
                "retry_pct": 100.0 * (usage.get("retry_rate") or 0.0),
                "seconds": usage.get("seconds"),
                "prompt": usage.get("prompt_tokens"),
                "completion": usage.get("completion_tokens"),
                "accepted": validity.get("llm_stimuli_accepted"),
                "backfills": validity.get("local_backfills"),
                "valid": validity.get("valid_fraction"),
                "stimuli": metrics.get("stimuli_executed"),
            })
        else:
            reasons = missing.setdefault(name, [])
            reason = reason_from_log(run_dir)
            if reason not in reasons:
                reasons.append(reason)

    measured_models = {row["model"] for row in measured}

    return {
        "measured": sorted(measured, key=lambda r: (r["model"], r["seed_dir"])),
        # A model with at least one measured run needs no "not measured" row.
        "missing": {
            model: "; ".join(reasons)
            for model, reasons in sorted(missing.items())
            if model not in measured_models
        },
    }


def label(row: Dict[str, Any], counts: Dict[str, int]) -> str:
    seed = row["seed_dir"].replace("seed_", "run ")
    return row["model"] if counts[row["model"]] == 1 else f"{row['model']} ({seed})"


def write(data: Dict[str, Any], out_dir: Path) -> None:
    measured = data["measured"]
    counts: Dict[str, int] = {}
    for row in measured:
        counts[row["model"]] = counts.get(row["model"], 0) + 1

    def num(value: Optional[Any], fmt: str = "{}") -> str:
        return "--" if value is None else fmt.format(value)

    lines = [
        "\\begin{table}[htbp]",
        "\\centering\\scriptsize",
        "\\caption{\\gls{llm} usage for each model on the \\code{fifo} design. "
        "The table shows model size, how many \\gls{llm} calls were made and "
        "how they resolved, how long they took, how many tokens were used, "
        "and how many generated test inputs were valid. ``Backfills'' are "
        "extra test inputs created locally when the \\gls{llm} did not return "
        "enough valid inputs. Runs stopped once every coverage bin was hit, "
        "so the number of stimuli differs between rows ("
        + ", ".join(
            f"\\code{{{tex(label(r, counts))}}}: {r['stimuli']}" for r in measured
        )
        + "). Models marked \\emph{not measured} have no usable \\gls{llm} "
        "usage record; the reason is given in the row. One seed per run.}",
        "\\label{tab:llm}",
        "\\begin{tabular}{lcccccccccc}",
        "\\toprule",
        " & ".join(COLUMNS) + " \\\\",
        "\\midrule",
    ]

    for row in measured:
        lines.append(" & ".join([
            f"\\code{{{tex(label(row, counts))}}}",
            "\\val",
            num(row["calls"]),
            num(row["failed"]),
            num(row["retry_pct"], "{:.1f}"),
            num(row["seconds"], "{:.1f}"),
            num(row["prompt"]),
            num(row["completion"]),
            num(row["accepted"]),
            num(row["backfills"]),
            num(row["valid"], "{:.2f}"),
        ]) + " \\\\")

    if data["missing"]:
        lines.append("\\midrule")
        for model, reason in data["missing"].items():
            lines.append(
                f"\\code{{{tex(model)}}} & \\val & "
                f"\\multicolumn{{9}}{{l}}{{\\emph{{not measured}} -- {tex(reason)}}} \\\\"
            )

    lines += ["\\bottomrule", "\\end{tabular}", "\\end{table}", ""]

    out_dir.mkdir(parents=True, exist_ok=True)
    tex_path = out_dir / "llm_usage_table.tex"
    tex_path.write_text("\n".join(lines), encoding="utf-8")
    print(f" wrote {tex_path}")

    csv_path = out_dir / "llm_usage_table.csv"
    with csv_path.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.writer(handle)
        writer.writerow([
            "model", "run", "calls", "failed", "retry_pct", "time_s",
            "prompt_tokens", "completion_tokens", "accepted", "backfills",
            "valid_fraction", "stimuli_executed", "status",
        ])
        for row in measured:
            writer.writerow([
                row["model"], row["run"], row["calls"], row["failed"],
                f"{row['retry_pct']:.1f}", row["seconds"], row["prompt"],
                row["completion"], row["accepted"], row["backfills"],
                row["valid"], row["stimuli"], "measured",
            ])
        for model, reason in data["missing"].items():
            writer.writerow([model, "", "", "", "", "", "", "", "", "", "", "",
                             f"not measured: {reason}"])
    print(f" wrote {csv_path}")


def main() -> None:
    ap = argparse.ArgumentParser(description="LLM usage table from llm_runs.")
    ap.add_argument("--root", default=str(ROOT_DIR / "output" / "llm_runs"))
    ap.add_argument("--out", default=None, help="Defaults to --root.")
    args = ap.parse_args()

    root = Path(args.root).resolve()
    data = collect(root)
    write(data, Path(args.out).resolve() if args.out else root)

    print()
    for row in data["measured"]:
        print(f" measured      {row['run']:32s} calls={row['calls']} failed={row['failed']}")
    for model, reason in data["missing"].items():
        print(f" not measured  {model:36s} {reason}")


if __name__ == "__main__":
    main()
