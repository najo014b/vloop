"""
SPC_FSM coverage bins + post-assertions - input #3.

Predicates take (transaction, previous_response) and return bool; the previous
response carries the FSM ``state`` sampled the cycle before, so "action while in
state X" bins compare ``s`` (this transaction's stimulus) against ``p`` (the
state the FSM was in when those inputs were applied).

Post-assertions take (transaction, pre_response, post_response) and return a
violation dict (or None). They encode the spec transitions, so they never fire
for the golden model and localise the fault when the RTL diverges.
"""
from __future__ import annotations

from .model import COMPLETE, IDLE, SEND_ACK, TRANSFER


# Human-readable hints for the LLM prompt (optional but improves targeting).
BIN_DESCRIPTIONS = {
    "B1":  "assert req while IDLE (start a transaction)",
    "B2":  "hold in IDLE with req low (no request)",
    "B3":  "FSM in SEND_ACK (ack/busy cycle)",
    "B4":  "in TRANSFER with ready low (stall / wait for peer)",
    "B5":  "in TRANSFER with ready high (advance to COMPLETE)",
    "B6":  "FSM in COMPLETE (done pulse)",
    "B7":  "busy asserted",
    "B8":  "done asserted",
    "B9":  "ack asserted",
    "B10": "reset asserted mid-transaction (state != IDLE)",
    "B11": "drive data_in 0x00 during TRANSFER",
    "B12": "drive data_in 0xFF during TRANSFER",
}


BINS = {
    "B1":  lambda s, p: p.get("state") == IDLE and s.get("req") == 1,
    "B2":  lambda s, p: p.get("state") == IDLE and s.get("req") == 0,
    "B3":  lambda s, p: p.get("state") == SEND_ACK,
    "B4":  lambda s, p: p.get("state") == TRANSFER and s.get("ready") == 0,
    "B5":  lambda s, p: p.get("state") == TRANSFER and s.get("ready") == 1,
    "B6":  lambda s, p: p.get("state") == COMPLETE,
    "B7":  lambda s, p: p.get("busy") == 1,
    "B8":  lambda s, p: p.get("done") == 1,
    "B9":  lambda s, p: p.get("ack") == 1,
    "B10": lambda s, p: s.get("rst") == 1 and p.get("state") != IDLE,
    "B11": lambda s, p: p.get("state") == TRANSFER and s.get("data_in") == 0x00,
    "B12": lambda s, p: p.get("state") == TRANSFER and s.get("data_in") == 0xFF,
}


POST_ASSERTIONS = {
    # req while IDLE must move to SEND_ACK (ack + busy asserted next cycle).
    "B1": lambda s, pre, post: (
        None if post.get("ack") == 1 and post.get("busy") == 1 else
        {"bin": "B1", "type": "post_assert_fail", "msg": "req in IDLE did not raise ack/busy",
         "post_ack": post.get("ack"), "post_busy": post.get("busy")}
    ),
    # SEND_ACK always advances to TRANSFER (busy held, ack dropped).
    "B3": lambda s, pre, post: (
        None if post.get("busy") == 1 and post.get("ack") == 0 else
        {"bin": "B3", "type": "post_assert_fail", "msg": "SEND_ACK did not advance to TRANSFER",
         "post_busy": post.get("busy"), "post_ack": post.get("ack")}
    ),
    # TRANSFER + ready must reach COMPLETE (done pulses).
    "B5": lambda s, pre, post: (
        None if post.get("done") == 1 else
        {"bin": "B5", "type": "post_assert_fail", "msg": "ready in TRANSFER did not raise done",
         "post_done": post.get("done")}
    ),
    # Spec: COMPLETE is a one-cycle pulse; the FSM returns to IDLE (all outputs
    # low). The buggy RTL stays in COMPLETE, so this catches the stuck state.
    "B6": lambda s, pre, post: (
        None if post.get("done") == 0 and post.get("busy") == 0 and post.get("ack") == 0 else
        {"bin": "B6", "type": "post_assert_fail", "msg": "COMPLETE did not return to IDLE",
         "post_done": post.get("done"), "post_busy": post.get("busy"), "post_ack": post.get("ack")}
    ),
}
