"""
Gaussian filter coverage bins + post-assertions - input #3.

Predicates take (transaction, previous_response) and return bool. The previous
response carries the pipeline internals sampled the cycle before
(col_count/row_count/accepted) so the bins can target the streaming and
line-buffer priming behaviour that is reachable inside a short run.

Post-assertions take (transaction, pre_response, post_response) and return a
violation dict (or None); they encode pipeline invariants (no premature valid,
clean reset) and so never fire for the golden model.
"""
from __future__ import annotations


# Human-readable hints for the LLM prompt (optional but improves targeting).
BIN_DESCRIPTIONS = {
    "B1":  "valid_in high (accept a pixel into the stream)",
    "B2":  "valid_in low (bubble - pipeline holds)",
    "B3":  "back-to-back valid pixels (streaming)",
    "B4":  "valid_in toggles after an accepted pixel (gapped stream)",
    "B5":  "drive pixel_in 0x00 (black) while valid",
    "B6":  "drive pixel_in 0xFF (white) while valid",
    "B7":  "drive pixel_in mid-scale 0x80 while valid",
    "B8":  "window partially primed (col_count >= 1)",
    "B9":  "several pixels buffered (col_count >= 3)",
    "B10": "reset asserted mid-stream (col_count > 0)",
    "B11": "reset while idle (col_count == 0)",
    "B12": "valid_out asserted (filtered pixel produced)",
}


BINS = {
    "B1":  lambda s, p: s.get("valid_in") == 1,
    "B2":  lambda s, p: s.get("valid_in") == 0,
    "B3":  lambda s, p: s.get("valid_in") == 1 and p.get("accepted") == 1,
    "B4":  lambda s, p: s.get("valid_in") == 0 and p.get("accepted") == 1,
    "B5":  lambda s, p: s.get("valid_in") == 1 and s.get("pixel_in") == 0x00,
    "B6":  lambda s, p: s.get("valid_in") == 1 and s.get("pixel_in") == 0xFF,
    "B7":  lambda s, p: s.get("valid_in") == 1 and s.get("pixel_in") == 0x80,
    "B8":  lambda s, p: p.get("col_count", 0) >= 1,
    "B9":  lambda s, p: p.get("col_count", 0) >= 3,
    "B10": lambda s, p: s.get("rst") == 1 and p.get("col_count", 0) > 0,
    "B11": lambda s, p: s.get("rst") == 1 and p.get("col_count", 0) == 0,
    "B12": lambda s, p: p.get("valid_out") == 1,
}


POST_ASSERTIONS = {
    # No filtered output may appear before two rows have been buffered.
    "B1": lambda s, pre, post: (
        None if pre.get("row_count", 0) >= 2 or post.get("valid_out") == 0 else
        {"bin": "B1", "type": "post_assert_fail", "msg": "valid_out raised before pipeline primed",
         "pre_row": pre.get("row_count"), "post_valid": post.get("valid_out")}
    ),
    # Reset must clear the datapath: no valid output, output pixel forced to 0.
    "B10": lambda s, pre, post: (
        None if post.get("valid_out") == 0 and post.get("pixel_out") == 0 else
        {"bin": "B10", "type": "post_assert_fail", "msg": "reset did not clear the pipeline",
         "post_valid": post.get("valid_out"), "post_pixel": post.get("pixel_out")}
    ),
    # A produced pixel is an 8-bit value (window . kernel) >> 4, so it can never
    # exceed the max input intensity.
    "B12": lambda s, pre, post: (
        None if post.get("pixel_out", 0) <= 0xFF else
        {"bin": "B12", "type": "post_assert_fail", "msg": "filtered pixel out of 8-bit range",
         "post_pixel": post.get("pixel_out")}
    ),
}
