"""
FIR filter coverage bins + post-assertions.

Predicates take (transaction, previous_response) and return bool.

IMPORTANT - every predicate here reads only the stimulus fields
(``reset`` / ``data_in``) and ``data_out``, because ``data_out`` is the ONLY
signal the design drives as a port. The golden model also reports ``fill``
and ``acc``, but those are Python-side internals with no equivalent port on
``FIR_Filter``, so a bin referencing them would read ``None`` under
``--golden-format vhdl`` and be permanently dead. That is the failure mode
that hid five fifo bins for entire runs; see
``core.adapter.validate_coverage_fields``, which now refuses to start a run
when it happens.

Post-assertions take (transaction, pre_response, post_response) and return a
violation dict or None. They encode invariants that hold for the
spec-correct filter, so they never fire against the golden.
"""
from __future__ import annotations

from .model import ACC_WIDTH, COEFFS, DATA_WIDTH, to_signed

_SIGN_BIT = 1 << (ACC_WIDTH - 1)

#: Largest magnitude the accumulator can reach: every tap at full scale
#: against the matching coefficient sign.
_MAX_ABS_ACC = 32768 * sum(abs(c) for c in COEFFS)

def _out(response) -> int:
    """Signed view of the registered output."""
    return to_signed(response.get("data_out", 0) or 0, ACC_WIDTH)

# Human-readable hints for the LLM prompt (optional but improves targeting).
BIN_DESCRIPTIONS = {
    "F1":  "reset asserted",
    "F2":  "normal operation (reset low)",
    "F3":  "drive data_in 0x0000 (zero sample)",
    "F4":  "drive data_in 0x7FFF (most positive sample)",
    "F5":  "drive data_in 0x8000 (most negative sample)",
    "F6":  "drive data_in 0xFFFF (-1)",
    "F7":  "output still quiescent (data_out == 0)",
    "F8":  "filter producing a non-zero output",
    "F9":  "output negative (sign bit set)",
    "F10": "output magnitude above a quarter of full scale",
    "F11": "reset asserted while the output was non-zero (reset mid-stream)",
    "F12": "negative sample driven while the output was positive "
           "(sign transition through the delay line)",
}

BINS = {
    # Basic - single-transaction stimulus conditions.
    "F1":  lambda s, p: s.get("reset") == 1,
    "F2":  lambda s, p: s.get("reset") == 0,
    "F3":  lambda s, p: s.get("reset") == 0 and s.get("data_in") == 0x0000,
    "F4":  lambda s, p: s.get("reset") == 0 and s.get("data_in") == 0x7FFF,
    "F5":  lambda s, p: s.get("reset") == 0 and s.get("data_in") == 0x8000,
    "F6":  lambda s, p: s.get("reset") == 0 and s.get("data_in") == 0xFFFF,

    # State-aware - read the registered output carried in the previous
    # response, i.e. where the pipeline already is.
    "F7":  lambda s, p: p.get("data_out", 0) == 0,
    "F8":  lambda s, p: p.get("data_out", 0) != 0,
    "F9":  lambda s, p: (p.get("data_out", 0) or 0) & _SIGN_BIT != 0,

    # Corner cases - need a constructed multi-cycle sequence: the delay
    # line has to be driven to a particular state first.
    "F10": lambda s, p: abs(_out(p)) > _MAX_ABS_ACC // 4,
    "F11": lambda s, p: s.get("reset") == 1 and p.get("data_out", 0) != 0,
    "F12": lambda s, p: (s.get("reset") == 0
                         and to_signed(s.get("data_in", 0), DATA_WIDTH) < 0
                         and _out(p) > 0),
}

POST_ASSERTIONS = {
    # Reset must clear the registered sum in the same cycle.
    "F1": lambda s, pre, post: (
        None if s.get("reset") != 1 or post.get("data_out", 0) == 0 else
        {"bin": "F1", "type": "post_assert_fail",
         "msg": "reset did not clear the registered output",
         "post_data_out": post.get("data_out")}
    ),

    # The accumulator cannot exceed what 32 full-scale samples against
    # these coefficients can produce. A wider excursion means a tap, a
    # coefficient or the accumulator width is wrong.
    "F8": lambda s, pre, post: (
        None if abs(_out(post)) <= _MAX_ABS_ACC else
        {"bin": "F8", "type": "post_assert_fail",
         "msg": "output magnitude exceeds the coefficient bound",
         "data_out_signed": _out(post), "bound": _MAX_ABS_ACC}
    ),

    # A zero sample driven into an already-quiescent filter must leave the
    # output at zero: all taps are zero, so the MAC is zero.
    "F7": lambda s, pre, post: (
        None if not (s.get("reset") == 0
                     and s.get("data_in") == 0
                     and pre.get("data_out", 0) == 0)
        or post.get("data_out", 0) == 0 else
        {"bin": "F7", "type": "post_assert_fail",
         "msg": "zero sample into a quiescent filter produced a non-zero output",
         "post_data_out": post.get("data_out")}
    ),
}
