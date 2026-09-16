# Strategy Comparison

Experiment: `merged_pattern_llm_fifo`  
Arms: cdg_llm, cdg_random, ga_llm, ga_random, pso_llm, pso_random  
Seeds per arm: {'cdg_llm': 1, 'cdg_random': 1, 'ga_llm': 1, 'ga_random': 1, 'pso_llm': 1, 'pso_random': 1}  
Budget per run: 500 stimuli (50 x 10); each stimulus is 50 transactions = 25000 transactions per run  
DUT: duts/fifo (dut-mode all)

> **One seed per arm.** Every value below is a single run, not an average, so no ± spread is shown; per-category first hits are the mean over that category's bins. "stimuli (transactions) to …" columns count how many stimuli, and in brackets how many transactions, the run executed before the event happened; `never` means it did not happen within the budget. Coverage is a percentage of the 12 bins; AUC runs from 0 to 1. Differences between arms are single observations, not tested effects.

> **Backend note.** `cdg_llm` backend: builtin; `cdg_random` backend: builtin. The CDG arm uses PyVSC where installable and an equivalent built-in sampler otherwise (pyboolector has no Windows wheel and its sdist does not build). For this schema the two sample the same distribution - fields are independent bounded integers - but a run on the built-in backend must not be described as PyVSC constraint solving.

Only the search step differs between arms. Coverage plan, gen-0 seeding, dual-model execution, fitness, BinSuccessTracker and the AFL-havoc switch are reused from `verif/core` unchanged.

## Coverage Convergence Results

| strategy | stimuli (transactions) to 50% of bins | stimuli (transactions) to 80% of bins | stimuli (transactions) to 100% of bins | final coverage (%) | plateau generation | AUC (0–1) |
|---|---|---|---|---|---|---|
| cdg_llm | 1 (50 txn) | 2 (100 txn) | 4 (200 txn) | 100.00 | 0 | 0.997 |
| cdg_random | 1 (50 txn) | 11 (550 txn) | 12 (600 txn) | 100.00 | 1 | 0.990 |
| ga_llm | 1 (50 txn) | 1 (50 txn) | 5 (250 txn) | 100.00 | 0 | 0.997 |
| ga_random | 1 (50 txn) | 182 (9100 txn) | never | 91.67 | 0 | 0.794 |
| pso_llm | 1 (50 txn) | 5 (250 txn) | 5 (250 txn) | 100.00 | 0 | 0.996 |
| pso_random | 1 (50 txn) | never | never | 58.33 | 0 | 0.582 |

Plot: `coverage_curves.png` (all arms on one axis, solid llm-seeded and dashed other seeding; dot = where final coverage was reached; lines at equal coverage are offset by a fraction of a bin so none is hidden; with more than one seed the shaded band is the spread across seeds).

_No GA arm in this experiment; comparisons skipped._

cdg_llm has the highest mean AUC. AUC integrates coverage over the whole budget, so it rewards reaching bins early rather than merely ending high; a strategy can finish at the same final coverage and still lose on AUC by getting there late. Where stimuli-to-80% reads `never`, no seed of that arm reached 80% within the budget.

## Analysis of State-Aware and Corner-Case Bins

| strategy | category | coverage % | mean stimuli (transactions) to first hit | seeds fully covered |
|---|---|---|---|---|
| cdg_llm | basic | 100 | 2 (100 txn) | 1 |
| cdg_llm | state_aware | 100 | 2 (100 txn) | 1 |
| cdg_llm | corner_case | 100 | 1.2 (58 txn) | 1 |
| cdg_random | basic | 100 | 1 (50 txn) | 1 |
| cdg_random | state_aware | 100 | 1 (50 txn) | 1 |
| cdg_random | corner_case | 100 | 9.5 (475 txn) | 1 |
| ga_llm | basic | 100 | 1 (50 txn) | 1 |
| ga_llm | state_aware | 100 | 2.3 (117 txn) | 1 |
| ga_llm | corner_case | 100 | 1.7 (83 txn) | 1 |
| ga_random | basic | 100 | 1 (50 txn) | 1 |
| ga_random | state_aware | 100 | 1 (50 txn) | 1 |
| ga_random | corner_case | 83.3 | 145.8 (7290 txn) | 0 |
| pso_llm | basic | 100 | 2.3 (117 txn) | 1 |
| pso_llm | state_aware | 100 | 2.3 (117 txn) | 1 |
| pso_llm | corner_case | 100 | 1.7 (83 txn) | 1 |
| pso_random | basic | 100 | 1 (50 txn) | 1 |
| pso_random | state_aware | 100 | 1 (50 txn) | 1 |
| pso_random | corner_case | 16.7 | 1 (50 txn) | 0 |

Heatmap: `report/hard_bins_heatmap.png` (grey cells = bin never hit by that arm).

**First to hit each hard bin (mean across seeds):** B1→cdg_llm, B10→cdg_llm, B2→cdg_llm, B3→cdg_llm, B4→cdg_llm, B6→cdg_llm, B7→cdg_random, B8→cdg_llm, B9→cdg_llm

- No bin was hit by exactly one strategy.

Corner-case bins require a constructed multi-cycle sequence (driving occupancy to a boundary and acting there), so they separate strategies that build on prior structure from those that resample. A category at 0% across every arm is a reachability limit of the stimulus budget, not a ranking signal.

## Bug Detection Results

> **Which column to read.** Rank arms on **defect classes** - distinct `(failing signal, checker type)` pairs. The other counts saturate: `stimuli with a mismatch` hits the budget whenever the DUT misbehaves on nearly every stimulus, and `cycle-bucketed signatures` (what `core.archive.bug_signature` computes) counts the same defect again at each new cycle bucket, so it also tracks the budget - on the 500-stimulus fifo runs every arm scored 500/500 stimuli-with-a-mismatch and ~21-24 signatures, neither of which ranks anything. Note also that `simulation_abort|dut_simulation_failure` is a genuine detection (GHDL bound-check on the out-of-range count), not harness noise, but a stimulus that aborts produces no responses and therefore no cycle-level mismatch records.

| strategy | defect classes | mismatch records | stimuli w/ mismatch | cycle-bucketed sigs | stimuli (transactions) to first bug | mean stimuli (transactions) per class | seeds w/ 0 bugs |
|---|---|---|---|---|---|---|---|
| cdg_llm | 3 | 15648 | 500 | 15 | 1 (50 txn) | 7.7 (383 txn) | 0 |
| cdg_random | 3 | 15757 | 500 | 15 | 1 (50 txn) | 4.3 (217 txn) | 0 |
| ga_llm | 4 | 5648 | 500 | 17 | 1 (50 txn) | 27.5 (1375 txn) | 0 |
| ga_random | 4 | 21956 | 500 | 16 | 1 (50 txn) | 35.5 (1775 txn) | 0 |
| pso_llm | 4 | 19593 | 500 | 16 | 1 (50 txn) | 114.5 (5725 txn) | 0 |
| pso_random | 2 | 20057 | 500 | 14 | 1 (50 txn) | 1 (50 txn) | 0 |

Plot: `report/bugs_over_stimuli.png`.

**Defect classes found, by arm**

| defect class | found by |
|---|---|
| `data_read|output_mismatch` | cdg_llm, cdg_random, ga_llm, ga_random, pso_llm, pso_random |
| `empty|output_mismatch` | cdg_llm, cdg_random, ga_llm, ga_random, pso_llm, pso_random |
| `full|output_mismatch` | ga_llm, ga_random, pso_llm |
| `simulation_abort|dut_simulation_failure` | cdg_llm, cdg_random, ga_llm, ga_random, pso_llm |

Every defect class was reached by more than one arm, so no arm has an exclusive finding at this budget.

## Natural Detection vs. AFL-Havoc Escalation Rate

> **Naming note.** `verif/core` has no force-debug mode; grepping `force|debug|escalat` finds only `schema.py`'s reset pinning. The escalation measured here is core's existing `no_bug_patience` switch from crossover breeding to AFL havoc-mutation generations. `escalated` = the stimulus was bred during a havoc generation.

| strategy | natural_detection_rate | escalation_rate | escalation_success |
|---|---|---|---|
| cdg_llm | 1.000 | 0.000 | never |
| cdg_random | 1.000 | 0.000 | never |
| ga_llm | 1.000 | 0.000 | never |
| ga_random | 1.000 | 0.000 | never |
| pso_llm | 1.000 | 0.000 | never |
| pso_random | 1.000 | 0.000 | never |

Plot: `report/escalation_bar.png`.

No arm shows a high bug count with a low natural-detection rate, so no arm is leaning on the havoc regime for its results.

If `escalation_rate` is 0.000 for every arm, the patience threshold was never reached within the budget — bugs were found often enough that the havoc regime never triggered. That makes this section vacuous rather than negative.

## Sanity Warnings

- None triggered.
