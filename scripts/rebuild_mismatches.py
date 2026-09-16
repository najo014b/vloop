"""
Rebuild mismatches.json for runs recorded before it held every mismatch.

    python scripts/rebuild_mismatches.py output/generic_runs/fifo_2026...
    python scripts/rebuild_mismatches.py output/generic_runs --all

mismatches.json used to hold only the BEST stimulus's mismatches, which is
by definition the least broken one - a 52-mismatch run was written out as
2 records. run_generic.py now writes all of them, but existing runs still
carry the old file.

Nothing is lost in those runs: live_events.jsonl records every stimulus's
mismatches along with its id and generation, so the full list can be
reconstructed after the fact. The original file is kept as
mismatches.best.json rather than overwritten.
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any, Dict, List

def collect(live_log: Path) -> List[Dict[str, Any]]:
    """Every mismatch in a run, tagged with generation and stimulus_id."""

    out: List[Dict[str, Any]] = []

    for line in live_log.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue

        try:
            event = json.loads(line)
        except ValueError:
            continue

        if event.get("event") != "stimulus_evaluated":
            continue

        sid = (event.get("stimulus") or {}).get("stimulus_id")

        for mismatch in event.get("mismatches") or []:
            record = (
                dict(mismatch)
                if isinstance(mismatch, dict)
                else {"detail": mismatch}
            )
            record.setdefault("generation", event.get("generation"))
            record.setdefault("stimulus_id", sid)
            out.append(record)

    return out

def rebuild(run_dir: Path) -> bool:
    """Rewrite one run's mismatches.json. False when it cannot be done."""

    live_log = run_dir / "live_events.jsonl"
    target = run_dir / "mismatches.json"

    if not live_log.is_file():
        print(f"  [skip] {run_dir.name}: no live_events.jsonl")
        return False

    records = collect(live_log)

    before = 0
    if target.is_file():
        try:
            existing = json.loads(target.read_text(encoding="utf-8"))
            before = len(existing) if isinstance(existing, list) else 0
        except ValueError:
            before = 0

        # Preserve the original rather than overwriting it outright.
        backup = run_dir / "mismatches.best.json"
        if not backup.exists():
            backup.write_text(
                target.read_text(encoding="utf-8"), encoding="utf-8")

    target.write_text(json.dumps(records, indent=2), encoding="utf-8")

    print(f"  [ok  ] {run_dir.name}: {before} -> {len(records)} records "
          f"({target.resolve()})")

    return True

def main() -> None:
    ap = argparse.ArgumentParser(
        description="Rebuild mismatches.json from live_events.jsonl.")
    ap.add_argument("path",
                    help="A run directory, or a parent dir with --all.")
    ap.add_argument("--all", action="store_true",
                    help="Treat `path` as a parent and rebuild every run "
                         "directory under it that has a live_events.jsonl.")
    args = ap.parse_args()

    root = Path(args.path).resolve()

    if not root.is_dir():
        ap.error(f"not a directory: {root}")

    if args.all:
        runs = sorted(
            p.parent for p in root.rglob("live_events.jsonl"))
        if not runs:
            ap.error(f"no live_events.jsonl found under {root}")
    else:
        runs = [root]

    done = sum(1 for r in runs if rebuild(r))

    print(f"\n rebuilt {done}/{len(runs)} run(s) under {root}")

if __name__ == "__main__":
    main()
