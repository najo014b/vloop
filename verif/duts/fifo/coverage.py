"""
FIFO coverage bins + post-assertions - input #3.

Predicates take (transaction, previous_response) and return bool.
Post-assertions take (transaction, pre_response, post_response) and return a
violation dict (or None). All keys are the schema field / response field names.
"""
from __future__ import annotations

from core.scoreboard import margin_from_threshold

from .model import DEPTH


# Human-readable hints for the LLM prompt (optional but improves targeting).
BIN_DESCRIPTIONS = {
    "B1":  "write while FIFO empty",
    "B2":  "read while FIFO full",
    "B3":  "write when count == DEPTH-1 (fills to full)",
    "B4":  "read when count == 1 (drains to empty)",
    "B5":  "simultaneous write and read",
    "B6":  "write while full (overflow attempt, must be blocked)",
    "B7":  "read while empty (underflow attempt, must be blocked)",
    "B8":  "FIFO at full occupancy (count == DEPTH)",
    "B9":  "FIFO one below full (count == DEPTH-1)",
    "B10": "FIFO at count == 1",
    "B11": "write data 0x0000",
    "B12": "write data 0x00FF",
}


BINS = {
    "B1":  lambda s, p: s.get("write") == 1 and p.get("empty") == 1 and p.get("full") == 0,
    "B2":  lambda s, p: s.get("read") == 1 and p.get("full") == 1 and p.get("empty") == 0,
    "B3":  lambda s, p: s.get("write") == 1 and p.get("count") == DEPTH - 1 and p.get("full") == 0,
    "B4":  lambda s, p: s.get("read") == 1 and p.get("count") == 1 and p.get("empty") == 0,
    "B5":  lambda s, p: s.get("write") == 1 and s.get("read") == 1,
    "B6":  lambda s, p: s.get("write") == 1 and p.get("full") == 1,
    "B7":  lambda s, p: s.get("read") == 1 and p.get("empty") == 1,
    "B8":  lambda s, p: p.get("count") == DEPTH,
    "B9":  lambda s, p: p.get("count") == DEPTH - 1,
    "B10": lambda s, p: p.get("count") == 1,
    "B11": lambda s, p: s.get("write") == 1 and s.get("data_write") == 0x0000,
    "B12": lambda s, p: s.get("write") == 1 and s.get("data_write") == 0x00FF,
}


POST_ASSERTIONS = {
    "B3": lambda s, pre, post: (
        None if post.get("full") == 1 else
        {"bin": "B3", "type": "post_assert_fail", "msg": "write-to-full did not set full",
         "pre_count": pre.get("count"), "post_full": post.get("full")}
    ),
    "B4": lambda s, pre, post: (
        None if post.get("empty") == 1 else
        {"bin": "B4", "type": "post_assert_fail", "msg": "read-to-empty did not set empty",
         "pre_count": pre.get("count"), "post_empty": post.get("empty")}
    ),
    "B6": lambda s, pre, post: (
        None if post.get("count", 0) <= DEPTH else
        {"bin": "B6", "type": "post_assert_fail", "msg": "overflow corrupted count above DEPTH",
         "pre_count": pre.get("count"), "post_count": post.get("count"), "depth": DEPTH}
    ),
    "B7": lambda s, pre, post: (
        None if post.get("count", 0) >= 0 else
        {"bin": "B7", "type": "post_assert_fail", "msg": "underflow produced negative count",
         "pre_count": pre.get("count"), "post_count": post.get("count")}
    ),
    "B5": lambda s, pre, post: (
        None if post.get("count") == pre.get("count") else
        {"bin": "B5", "type": "post_assert_fail", "msg": "simultaneous r/w changed count",
         "pre_count": pre.get("count"), "post_count": post.get("count")}
    ),
}


# Distance-to-failure instrumentation (optional, input #3) - fires every cycle
# regardless of pass/fail, so the QD engine's baseline niche can reward
# near-misses even when nothing actually broke. Reference example: the two
# invariants above with a natural "value < threshold" shape.
MARGIN_CHECKS = {
    # B6 overflow guard: post_count must stay <= DEPTH. margin -> 0 as
    # post_count approaches/exceeds DEPTH.
    "B6": lambda s, pre, post: margin_from_threshold(post.get("count", 0), DEPTH + 1),
    # B7 underflow guard: post_count must stay >= 0. margin -> 0 as post_count
    # approaches/goes below 0 (shifted so threshold=1 means "count < 1 is a near-miss").
    "B7": lambda s, pre, post: margin_from_threshold(post.get("count", 0) + 1, 1)
        if s.get("read") == 1 else None,
}
