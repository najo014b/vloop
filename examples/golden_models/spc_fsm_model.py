#!/usr/bin/env python3
"""
Reference EXTERNAL golden model for SPC_FSM, in Python.

Stands in for a compiled C/C++/SystemC executable: it speaks the
SubprocessGoldenModel line protocol over stdin/stdout (see
verif/core/golden_backends.py). Swap this for a compiled binary by changing the
`cmd` in the DUT package's model.py - the protocol is identical. See
spc_fsm_model.c for the C twin.

This is the spec-correct handshake FSM: COMPLETE pulses `done` for one cycle and
returns to IDLE (the RTL entity SPC_FSM_stuck stays in COMPLETE - the bug the
scoreboard catches). `state` is an internal signal emitted for coverage bins,
not a DUT pin; the scoreboard only compares ack/busy/done/data_out.
"""
import sys

WIDTH = 8
MASK = (1 << WIDTH) - 1

IDLE, SEND_ACK, TRANSFER, COMPLETE = 0, 1, 2, 3


def next_state(state, req, ready):
    if state == IDLE:
        return SEND_ACK if req == 1 else IDLE
    if state == SEND_ACK:
        return TRANSFER
    if state == TRANSFER:
        return COMPLETE if ready == 1 else TRANSFER
    if state == COMPLETE:
        return IDLE
    return IDLE


def outputs(state, data_in):
    ack = busy = done = 0
    data_out = 0
    if state == SEND_ACK:
        ack, busy = 1, 1
    elif state == TRANSFER:
        busy, data_out = 1, data_in
    elif state == COMPLETE:
        done = 1
    return ack, busy, done, data_out


def main() -> None:
    data = sys.stdin.read().split("\n")
    n, m = (int(x) for x in data[0].split())
    names = data[1].split()
    idx = {name: i for i, name in enumerate(names)}
    rows = [list(map(int, data[2 + i].split())) for i in range(n)]

    def col(row, name):
        j = idx.get(name)
        return row[j] if j is not None and j < len(row) else 0

    state = IDLE
    out_lines = ["ack busy done data_out state"]

    for row in rows:
        if col(row, "rst") == 1:
            state = IDLE
        else:
            state = next_state(state, col(row, "req"), col(row, "ready"))
        ack, busy, done, data_out = outputs(state, col(row, "data_in") & MASK)
        out_lines.append(f"{ack} {busy} {done} {data_out} {state}")

    sys.stdout.write("\n".join(out_lines) + "\n")


if __name__ == "__main__":
    main()
