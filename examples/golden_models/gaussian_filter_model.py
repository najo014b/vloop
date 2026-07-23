#!/usr/bin/env python3
"""
Reference EXTERNAL golden model for the Gaussian filter, in Python.

Stands in for a compiled C/C++/SystemC executable: it speaks the
SubprocessGoldenModel line protocol over stdin/stdout (see
verif/core/golden_backends.py). See gaussian_filter_model.c for the C twin.

Cycle-accurate model of the 3x3 line-buffered pipeline in
rtl_dir/gaussian_filter.vhd (entity g_filter_cgat), reproducing its non-blocking
register semantics exactly:

    kernel = 1 2 1 / 2 4 2 / 1 2 1  (sum 16), output = (window . kernel) >> 4

pixel_out / valid_out are the DUT-observable outputs; col_count / row_count /
accepted are internal signals emitted for coverage bins, not DUT pins.
"""
import sys

DATA_WIDTH = 8
IMAGE_WIDTH = 640          # matches the RTL generic default
MASK = (1 << DATA_WIDTH) - 1
MULT_MASK = (1 << (DATA_WIDTH + 4)) - 1
ACC_MASK = (1 << (DATA_WIDTH + 8)) - 1

KERNEL = (1, 2, 1, 2, 4, 2, 1, 2, 1)
KEYS = ("00", "01", "02", "10", "11", "12", "20", "21", "22")


def main() -> None:
    data = sys.stdin.read().split("\n")
    n, m = (int(x) for x in data[0].split())
    names = data[1].split()
    idx = {name: i for i, name in enumerate(names)}
    rows = [list(map(int, data[2 + i].split())) for i in range(n)]

    def col(row, name):
        j = idx.get(name)
        return row[j] if j is not None and j < len(row) else 0

    # pipeline state
    lb0 = [0] * IMAGE_WIDTH
    lb1 = [0] * IMAGE_WIDTH
    col_count = row_count = 0
    win = {k: 0 for k in KEYS}
    mult = {k: 0 for k in KEYS}
    acc = 0
    final = 0
    v1 = v2 = v3 = 0

    out_lines = ["pixel_out valid_out col_count row_count accepted"]

    for row in rows:
        if col(row, "rst") == 1:
            lb0 = [0] * IMAGE_WIDTH
            lb1 = [0] * IMAGE_WIDTH
            col_count = row_count = 0
            win = {k: 0 for k in KEYS}
            mult = {k: 0 for k in KEYS}
            acc = 0
            final = 0
            v1 = v2 = v3 = 0
            out_lines.append(f"0 0 0 0 0")
            continue

        pixel_in = col(row, "pixel_in") & MASK
        valid_in = 1 if col(row, "valid_in") == 1 else 0

        # --- next-state values computed from pre-edge state (non-blocking) ---
        new_v1 = 0
        new_win = dict(win)
        new_lb0, new_lb1 = lb0, lb1
        new_col, new_row = col_count, row_count

        if valid_in == 1:
            new_win["00"] = win["01"]
            new_win["01"] = win["02"]
            new_win["02"] = pixel_in
            new_win["10"] = win["11"]
            new_win["11"] = win["12"]
            new_win["12"] = lb0[col_count]
            new_win["20"] = win["21"]
            new_win["21"] = win["22"]
            new_win["22"] = lb1[col_count]

            prev_lb0 = lb0[col_count]
            new_lb0 = list(lb0)
            new_lb1 = list(lb1)
            new_lb0[col_count] = pixel_in
            new_lb1[col_count] = prev_lb0

            if col_count == IMAGE_WIDTH - 1:
                new_col, new_row = 0, row_count + 1
            else:
                new_col = col_count + 1

            if row_count >= 2 and col_count >= 2:
                new_v1 = 1

        # stage 1: multiply pre-edge window by the kernel
        new_mult = dict(mult)
        if v1 == 1:
            for coef, k in zip(KERNEL, KEYS):
                new_mult[k] = (win[k] * coef) & MULT_MASK
        new_v2 = v1

        # stage 2: accumulate pre-edge products
        new_acc = acc
        if v2 == 1:
            new_acc = sum(mult.values()) & ACC_MASK
        new_v3 = v2

        # stage 3: normalise (>> 4 == divide by 16)
        new_final = final
        if v3 == 1:
            new_final = (acc >> 4) & MASK

        # --- commit ---
        win = new_win
        lb0, lb1 = new_lb0, new_lb1
        col_count, row_count = new_col, new_row
        mult = new_mult
        acc, final = new_acc, new_final
        v1, v2, v3 = new_v1, new_v2, new_v3

        out_lines.append(f"{final} {v3} {col_count} {row_count} {valid_in}")

    sys.stdout.write("\n".join(out_lines) + "\n")


if __name__ == "__main__":
    main()
