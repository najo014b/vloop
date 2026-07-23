#!/usr/bin/env python3
"""
Reference EXTERNAL golden model for the FIFO, in Python.

Stands in for a compiled C/C++/SystemC executable: it speaks the
SubprocessGoldenModel line protocol over stdin/stdout. Swap this for your
compiled binary by changing the `cmd` in the DUT package's model.py - the
protocol is identical. See examples/golden_models/fifo_model.c for the C twin.
"""
import sys

DEPTH = 32
WIDTH = 16
MASK = (1 << WIDTH) - 1


def main() -> None:
    data = sys.stdin.read().split("\n")
    n, m = (int(x) for x in data[0].split())
    names = data[1].split()
    idx = {name: i for i, name in enumerate(names)}
    rows = [list(map(int, data[2 + i].split())) for i in range(n)]

    def col(row, name):
        j = idx.get(name)
        return row[j] if j is not None and j < len(row) else 0

    mem = []          # FIFO storage
    last_read = 0
    # 'count' is an internal signal (not a DUT pin) emitted for coverage bins;
    # the scoreboard only compares the DUT-observable outputs (empty/full/data_read).
    out_lines = ["empty full data_read count"]

    for row in rows:
        if col(row, "syn_reset") == 1:
            mem = []
            last_read = 0
        else:
            do_write = col(row, "write") == 1 and len(mem) < DEPTH
            do_read = col(row, "read") == 1 and len(mem) > 0
            if do_read:
                last_read = mem.pop(0)
            if do_write:
                mem.append(col(row, "data_write") & MASK)
        count = len(mem)
        empty = 1 if count == 0 else 0
        full = 1 if count == DEPTH else 0
        out_lines.append(f"{empty} {full} {last_read} {count}")

    sys.stdout.write("\n".join(out_lines) + "\n")


if __name__ == "__main__":
    main()
