"""
FIFO_UART golden-free coverage + assertions - input #3 (the ONLY oracle).

model.py defines no golden, so:
  * BINS drive *what to exercise* (pydantic-ai / GA targets still-missed bins), and
  * ASSERTIONS are the *pass/fail oracle* - invariants checked on EVERY cycle of
    the DUT trace (not tied to a bin firing, unlike POST_ASSERTIONS).

Both may reference ONLY:
  * the stimulus fields `s`  : rst / write / data_write
  * the sampled DUT outputs in the previous / current response
    `p` / `post`             : tx_serial / fifo_full / fifo_empty
Internal signals (FIFO occupancy, FSM state, uart_busy, ...) are NOT available
without a golden - only what the wrapper exposes on its pins.

Predicates: BINS[id](txn, prev_response) -> bool.
Assertions: ASSERTIONS[id](txn, prev_response, response) -> violation | None,
            evaluated on every cycle.
"""
from __future__ import annotations


BIN_DESCRIPTIONS = {
    "C1":  "write while FIFO empty",
    "C2":  "write while FIFO full (overflow attempt, must be blocked)",
    "C3":  "FIFO observed full",
    "C4":  "FIFO observed empty (after activity)",
    "C5":  "FIFO partially filled (neither empty nor full)",
    "C6":  "back-to-back write into a non-empty FIFO",
    "C7":  "write data 0x00",
    "C8":  "write data 0xFF",
    "C9":  "reset asserted while FIFO not empty (mid-stream flush)",
    "C10": "idle cycle (no write) while FIFO holds data",
}


BINS = {
    "C1":  lambda s, p: s.get("write") == 1 and p.get("fifo_empty") == 1,
    "C2":  lambda s, p: s.get("write") == 1 and p.get("fifo_full") == 1,
    "C3":  lambda s, p: p.get("fifo_full") == 1,
    "C4":  lambda s, p: p.get("fifo_empty") == 1,
    "C5":  lambda s, p: p.get("fifo_empty") == 0 and p.get("fifo_full") == 0,
    "C6":  lambda s, p: s.get("write") == 1 and p.get("fifo_empty") == 0,
    "C7":  lambda s, p: s.get("write") == 1 and s.get("data_write") == 0x00,
    "C8":  lambda s, p: s.get("write") == 1 and s.get("data_write") == 0xFF,
    "C9":  lambda s, p: s.get("rst") == 1 and p.get("fifo_empty") == 0,
    "C10": lambda s, p: s.get("write") == 0 and p.get("fifo_empty") == 0,
}


# Trace-wide invariants - the golden-free oracle. Checked on EVERY cycle.
ASSERTIONS = {
    # full and empty are mutually exclusive - never both asserted.
    "A_excl": lambda s, pre, post: (
        None if not (post.get("fifo_full") == 1 and post.get("fifo_empty") == 1) else
        {"type": "assert_fail", "msg": "fifo_full and fifo_empty both high",
         "post": {k: post.get(k) for k in ("fifo_full", "fifo_empty")}}
    ),
    # tx_serial idles high - this design never drives the line low (UART jumps
    # IDLE->STOP_BIT). If a future edit made it transmit, this flags the change.
    "A_tx_idle": lambda s, pre, post: (
        None if post.get("tx_serial") == 1 else
        {"type": "assert_fail", "msg": "tx_serial driven low", "tx_serial": post.get("tx_serial")}
    ),
    # A reset must flush the FIFO: empty=1, full=0 on the cycle it is applied.
    "A_reset_flush": lambda s, pre, post: (
        None if not (s.get("rst") == 1) or (post.get("fifo_empty") == 1 and post.get("fifo_full") == 0) else
        {"type": "assert_fail", "msg": "reset did not flush the FIFO",
         "post_empty": post.get("fifo_empty"), "post_full": post.get("fifo_full")}
    ),
}
