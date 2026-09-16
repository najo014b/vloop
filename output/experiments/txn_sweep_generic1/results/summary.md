# Stimulus-length sweep (num_transactions)

DUT bins: 12. Seeds per length: n=10: 1, n=20: 1, n=50: 1, n=80: 1, n=100: 1.

> **Single seed at one or more lengths.** The numbers below are
> one sample, not an estimate: no spread is reported because
> none was measured, and a difference between two lengths
> cannot be separated from run-to-run noise. Treat this as a
> direction-finding pass; add seeds before drawing a
> conclusion from any gap.

## Reachability ceiling

A counter moves at most one step per transaction, so bins at a
counter threshold are unreachable below a minimum length - no
search can find them. Measured by running best-case stimuli of
each length through the golden model.

| num_transactions | reachable | unreachable bins |
| --- | --- | --- |
| 10 | 7/12 | B2, B3, B6, B8, B9 |
| 20 | 7/12 | B2, B3, B6, B8, B9 |
| 50 | 12/12 | - |
| 80 | 12/12 | - |
| 100 | 12/12 | - |

All lengths can reach 7 bins; that common set is what
`stimuli_to_common` / `cycles_to_common` measure, and it is the
only efficiency figure defined for every length.

## Summary

| num_transactions | seeds | reachable_bins | unreachable_bins | bins_covered | final_coverage_pct | coverage_of_reachable_pct | auc_per_stimulus | stimuli_to_common | cycles_to_common | stimuli_to_reachable | cycles_to_reachable | defect_classes | first_bug_at | total_tokens | wall_clock_s |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| 10 | 1 | 7 | 5 | 7.00 | 58.33 | 100.00 | 0.582 | 2.0 | 20 | 2.0 | 20 | n/a | 1.0 | n/a | 0.0 |
| 20 | 1 | 7 | 5 | 7.00 | 58.33 | 100.00 | 0.582 | 2.0 | 40 | 2.0 | 40 | n/a | 1.0 | n/a | 0.0 |
| 50 | 1 | 12 | 0 | 12.00 | 100.00 | 100.00 | 0.998 | 1.0 | 50 | 2.0 | 100 | n/a | 1.0 | n/a | 0.0 |
| 80 | 1 | 12 | 0 | 12.00 | 100.00 | 100.00 | 0.993 | 2.0 | 160 | 6.0 | 480 | n/a | 1.0 | n/a | 0.0 |
| 100 | 1 | 12 | 0 | 12.00 | 100.00 | 100.00 | 0.993 | 1.0 | 100 | 3.0 | 300 | n/a | 1.0 | n/a | 0.0 |

## Files

- `per_run_table.csv` - one row per run (tidy; group by
  num_transactions).
- `summary_table.csv` - one row per length, mean±std over seeds.
- `coverage_vs_budget.png` - coverage per stimulus and per
  transaction simulated.
- `length_summary.png` - coverage against ceiling, and cycles to
  the common bin set.

## Reading it

Compare lengths on the right-hand panel of
`coverage_vs_budget.png` (equal DUT time). The left panel flatters
long stimuli by construction: each point there costs n cycles.
A raw `final_coverage_pct` gap between a capped and an uncapped
length is the ceiling, not the search - use
`coverage_of_reachable_pct` for that comparison.
