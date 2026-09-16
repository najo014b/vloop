# Appendix - Plots, Tables and Metrics Reference

What every figure and every CSV column in `results/` means, how it is
computed, and which ones must not be cited. Written for the thesis appendix;
every claim names the function it comes from.

Companion to `docs/thesis_results_blueprint.md` (which says *where each
artefact goes in the chapter*) and `docs/appendix_stimulus_schema.md` (which
says *what a stimulus is*).

---

## A.0 How a number gets from a run to a table

    run_strategy.py            one (strategy, seed) run
        writes metrics.json    raw per-run record: coverage_curve, first_hit,
                               defect classes, per_stimulus, diversity, ...
        writes live_events.jsonl   every stimulus, its transactions and
                                   its mismatches
              |
    merge_experiments.py       relabels arms, copies runs into one exp dir
              |
    analyze.py                 aggregates across seeds -> mean +/- std,
                               Mann-Whitney U, CSVs and PNGs
              |
    results/*.csv, *.png       what the thesis cites

`rescore_runs.py` sits beside this: it replays `live_events.jsonl` through the
golden model to rebuild the defect metrics when a coverage assertion is
corrected, so an assertion fix does not require re-simulating the RTL. This is
sound because post-assertions never feed fitness (`scoreboard.fitness_score`
reads bin hits only), so correcting them changes what a run *reports* without
changing how it *searched*.

## A.1 Conventions

* **Unit of measurement** = one *run* = (strategy, seed). Every table cell is
  aggregated across the seeds of one arm.
* **`mean ± std`** comes from `analyze.py:mean_std`, which uses
  `statistics.stdev` - the **sample** standard deviation (n-1). A single seed
  reports `± 0.0` rather than undefined.
* **`never`** in a table cell means the underlying value was `None` for every
  seed: the target was not reached within the budget (`analyze.py:fmt`).
* **Significance** is a two-sided Mann-Whitney U with **GA as the reference
  arm** (`analyze.py:mwu`), marked `*` when p < 0.05 (`p_str`). It returns
  `n/a` when an arm has fewer than two usable seeds, and exactly `1.0000`
  when both arms are constant and equal.
* **Statistical floor.** With 5 vs 5 seeds and complete separation, the
  smallest reachable two-sided p is ~0.008. A column where every comparison
  reads the same starred value is reporting *separation*, not effect size -
  say so once rather than presenting it as several independent findings.

> **Known inconsistency.** Table cells use the sample std (n-1, via
> `statistics.stdev`) while the shaded bands in the plots use `numpy.std`,
> the population std (n). With 5 seeds the band is therefore ~11% narrower
> than the `±` in the corresponding table. Harmless for reading trends, but
> do not quote a band width as if it were the table's std.

---

## A.2 Plots

### A.2.1 `results/coverage_curves.png` - coverage convergence

**Shows.** Bins covered (y) against stimuli executed (x), one line per arm,
mean across seeds with a ±1 std band.

**Computed by** `analyze.py:section_coverage`, from
`metrics.json:coverage_curve` - a list of `[stimuli_executed,
bins_covered_so_far]` appended once per stimulus in `run_strategy.py`. Arms
are truncated to the shortest seed's budget so all curves share an x-axis.

**Read it for** the *shape*, not the endpoint. Two arms that both finish at
100% can differ by hundreds of stimuli in when they got there; that
difference is what AUC in Table 6.1 quantifies.

**Caveat.** The curve is monotone non-decreasing by construction (coverage is
cumulative), so it can never show a bin being *lost*. A flat line means "no
new bin", not "no activity".

### A.2.2 `results/diversity_per_gen.png` - population diversity

**Shows.** Mean pairwise Hamming diversity of the population (y) per
generation (x).

**Computed by** `ga.population_avg_diversity`, called once per generation in
`engine.py` and stored as `metrics.json:diversity_per_generation`. It averages
`ga.hamming` over all C(n,2) pairs in the population.

**Scale.** `0.0` = every stimulus in the population is identical. `~0.75` =
as scattered as independent random sampling makes it, because two random
`(write, read)` pairs differ in 3 of 4 combinations.

**Read it for** whether an evolutionary arm **collapses** - converges onto one
stimulus it re-breeds forever, which makes later generations wasted budget.
A healthy GA sits *below* the random ceiling (selection is concentrating the
population) but *stable* (mutation keeps replenishing). Read it together with
`generations_to_plateau`: a plateau with high diversity means the search is
still exploring and finding nothing new; a plateau with collapsing diversity
means it stopped exploring.

**Interpreting the three regimes seen on fifo.**

| Pattern | Arms | What it means |
|---|---|---|
| Flat at the ~0.74 ceiling | `cdg`, `cdg_llm`, `pso` | Resampled every generation, no inheritance. High diversity of the trivial kind - the population carries no memory of what worked. |
| Settles below the ceiling, stable | `ga`, `ga_llm` | Selection concentrating without collapse. This is the claim the plot supports. |
| Starts far below, then climbs | `ga_llm` (gen 0) | The LLM's seed stimuli resemble each other - the model produces variations on one deliberate strategy. Mutation reintroduces spread over later generations. |

That last row is the informative one: low gen-0 diversity combined with
immediate full coverage means the LLM is producing *purposeful* stimuli, not
varied ones. It is the mechanism behind the LLM arms' AUC.

### A.2.3 `report/bugs_over_stimuli.png` - defect discovery

**Shows.** Cumulative distinct defect classes (y) against stimuli executed
(x), mean across seeds.

**Computed by** `analyze.py:section_bugs` from
`metrics.json:stimuli_to_each_defect_class`, a map of class name -> the
stimulus index at which it first appeared. The curve is a `searchsorted` of
those indices onto a 1..budget grid, so it is a step function.

**No ±std band, deliberately.** With every arm inside a 3-4 class range the
bands overlapped into a single wash that hid the mean lines; the spread is
reported numerically in `bugs.csv` instead. Each line also carries its own
dash pattern and a progressively thinner stroke, because arms that plateau at
identical values (several sit at exactly 3) otherwise overplot each other
completely - in the shaded version one arm was not merely faint but entirely
invisible.

**Caveat.** Visual separation is not significance. On the fifo dataset one arm
clearly reaches 4 while the rest cluster at 3.0-3.6, yet no pairwise
comparison survives Mann-Whitney at 5 seeds. Caption it accordingly.

### A.2.4 `report/hard_bins_heatmap.png` - per-bin difficulty

**Shows.** Arms (rows) x hard bins (columns); cell colour = mean stimuli to
first hit. **Grey = never hit by that arm** (`cmap.set_bad`, masked NaN).
Colormap is `viridis_r`, so **darker = found sooner**.

**Computed by** `analyze.py:section_categories` from `metrics.json:first_hit`.
"Hard bins" are those categorised `state_aware` or `corner_case` in
`verif/core/strategies/bin_categories.json`; `basic` bins are excluded because
they are reachable by a single transaction and separate nothing.

**Read it for** *which specific bin* drives an arm's advantage. An arm that is
uniformly mid-colour is broadly competent; an arm that is dark on one column
and grey on another has a specific capability or a specific blind spot.

**Caveat.** A column grey for *every* arm is a reachability or budget limit of
the coverage plan, not a ranking signal, and must be labelled as such.

### A.2.5 `report/escalation_bar.png` - natural vs escalated detection

**Shows.** Two bars per arm: mean detections per run in the normal crossover
regime, and in the AFL-havoc regime.

**Computed by** `analyze.py:section_escalation` from the `escalated`,
`detected_naturally` and `detected_after_escalation` flags on each row of
`metrics.json:per_stimulus`.

**"Escalation" means** the engine's `no_bug_patience` switch from crossover
breeding to AFL-style havoc mutation after N generations without a bug. It is
**not** a force-debug or oracle mode - `verif/core` has none.

**Read it for** whether an arm's bug count is honestly earned. An arm with a
high bug count and a low natural-detection rate is leaning on the havoc
regime rather than on its own search.

**Caveat.** When the DUT fails early and often, patience never runs out,
`escalation_rate` is 0.000 for every arm and the figure is empty. That makes
the section **vacuous, not negative** - keep the table and say why.

---

## A.3 Why mean pairwise Hamming diversity

The metric is `ga.hamming`: **the fraction of cycles in which two stimuli
differ in any control field**, averaged over all pairs in the population.

    hamming(a, b) = |{ i : a_i != b_i on control fields }| / n_cycles

Three choices are embedded in that definition, each with a reason.

**1. Why pairwise-mean rather than a population summary (entropy, variance,
distinct-count).** Entropy over an 80x4 integer genome needs a binning scheme
nobody would agree on, and per-field variance is dominated by `data_write`'s
16-bit range regardless of what the control lines do. The mean pairwise
distance needs no binning, is bounded in [0,1], and answers the operational
question directly: *how similar are the members of this population to each
other?* Counting distinct stimuli was rejected because it is a step function -
two populations can both have "10 distinct members" while one is tightly
clustered and the other is spread out.

**2. Why cycle-level Hamming rather than a numeric distance (Euclidean,
Manhattan) over the genome.** A stimulus is a *sequence*, and what matters is
whether the two sequences do the same thing at the same time. Hamming asks
exactly that. A Euclidean distance over the flattened genome would make two
stimuli with `data_write = 0x0000` and `0xFFFF` look maximally far apart
while their FIFO behaviour is identical, and would make an off-by-one in the
timing of a write burst - which changes the reachable coverage completely -
look like a rounding error. Distance in stimulus space is not the quantity of
interest; distance in *behaviour* space is, and control-line timing is its
closest cheap proxy.

**3. Why control fields only.** `hamming` uses `schema.control_fields` when
any exist (`write`, `read` for fifo) and falls back to all fields otherwise.
The FIFO's state trajectory - and therefore every state-aware and corner-case
bin - is determined by the *timing* of writes and reads. `data_write` affects
only `data_read` and two payload bins. Including it would let a population of
identical write-burst sequences with randomised payloads score as maximally
diverse while being behaviourally the same test, exactly hiding the collapse
this metric exists to detect.

**What was not chosen, and why.**

| Alternative | Rejected because |
|---|---|
| Euclidean / Manhattan on the flat genome | Dominated by the 16-bit payload; blind to timing shifts that change behaviour |
| Distinct-stimulus count | Step function; cannot distinguish clustered from spread populations |
| Per-field variance or entropy | Needs an arbitrary binning; not comparable across fields of different widths |
| Coverage-vector distance (which bins each stimulus hits) | Circular - it would make the diversity plot a restatement of the coverage plot, and cannot be computed before a stimulus is run |
| Edit / DTW distance on the sequences | Sequences are fixed-length and cycle-aligned, so alignment buys nothing for the cost |

**Honest limitation to state in the thesis.** Hamming on control fields is a
*syntactic* proxy. Two stimuli can differ in many cycles while producing the
same FIFO occupancy trajectory (a write attempted while full is a no-op but
still counts as a difference). The metric therefore over-estimates
behavioural diversity, and should be read as a collapse detector - "did the
population stop varying" - not as a measure of behavioural coverage.

---

## A.4 Tables, column by column

### A.4.1 `results/summary_table.csv` - the headline table (Table 6.1)

| Column | Meaning |
|---|---|
| `strategy` | Arm name. A `_llm` suffix marks the LLM-assisted variant. |
| `seeds` | Number of runs aggregated into this row. |
| `final_coverage_pct` | Percentage of all coverage bins hit by the end of the budget. |
| `auc` | Normalised area under the coverage curve, 0..1 (`analyze.py:auc`): `trapezoid(y, x) / (x[-1] * total_bins)`, so it stays comparable across arms with different budgets or an early stop. **Rewards reaching bins early**, unlike `final_coverage_pct`. |
| `defect_classes` | Distinct `(failing identifier, checker type)` pairs found. **This is the column to rank arms on.** |
| `cycle_bucketed_signatures` | `core.archive.bug_signature` count - the same pair plus a cycle bucket (`cycle // 8`). Reported for traceability only; it re-counts one defect at every new cycle bucket and so tracks the budget. |
| `first_bug_at` | Stimulus index of the first mismatch of any kind. |

The last two columns exist side by side precisely because they were once
conflated: an earlier version of this table reported the signature count under
the name `distinct_bugs` while the bug section reported defect classes, giving
two numbers ~6x apart under one label and contradictory p-values.

### A.4.2 `results/per_run_table.csv` - per-seed appendix

One row per (strategy, seed). Columns as above, plus:

| Column | Meaning |
|---|---|
| `seed` | RNG seed; the only thing that differs between rows of one arm. |
| `stimuli` | Stimuli actually executed (may be below budget if the run stopped early). |
| `bugs` | Stimuli that produced at least one mismatch - **not** a count of distinct defects. |
| `zero_hit_bins` | How many bins this seed never hit. |

Use it to show spread and to spot a single anomalous seed driving an arm's
mean.

### A.4.3 `results/stats.csv` - significance (Table 6.2)

| Column | Meaning |
|---|---|
| `comparison` | Always `ga_vs_<arm>`; GA is the fixed reference arm. |
| `metric` | One of `auc`, `stimuli_to_80pct`, `first_bug_at`, `defect_classes`, `mean_stimuli_per_defect_class`. |
| `p_value` | Two-sided Mann-Whitney U, `*` when < 0.05, `n/a` when it could not be run. |

`mean_stimuli_per_defect_class` is tested because `first_bug_at` degenerates
to 1.0 for every arm on a DUT that fails on the first stimulus; the per-class
mean still varies and preserves a speed comparison.

### A.4.4 `report/convergence.csv` - Table 6.1's timing half

| Column | Meaning |
|---|---|
| `stimuli_to_50pct` / `_80pct` / `_100pct` | Stimuli executed before coverage first reached that fraction of all bins (`stimuli_to_pct`). `never` if unreached within budget. |
| `final_coverage_pct` | As above. |
| `generations_to_plateau` | First generation after which coverage stays flat for 10 consecutive generations (`plateau_generation`, `window=10`). `never` if it never plateaus. `0.0` means coverage was already complete by the end of generation 0. |
| `auc` | As above. |

### A.4.5 `report/bin_category.csv` - per-category difficulty (Table 6.3)

One row per (arm, category). Categories are defined in
`verif/core/strategies/bin_categories.json`:

| Category | Definition |
|---|---|
| `basic` | Satisfiable by one transaction's own stimulus fields; no dependence on internal state. |
| `state_aware` | Predicate reads the previous response's internal state (`empty`/`full`/`count`), but any occupancy reaching that state will do. |
| `corner_case` | Needs a specific multi-cycle sequence: drive occupancy to a boundary (0, 1, DEPTH-1, DEPTH) and act at exactly that point, or attempt a blocked overflow/underflow. |

| Column | Meaning |
|---|---|
| `coverage_pct` | Mean percentage of that category's bins hit, across seeds. |
| `mean_stimuli_to_first_hit` | Mean over **hit bins only** - bins never hit contribute nothing rather than counting as the budget. An arm that hits one easy bin instantly and misses the rest therefore shows a *low* (flattering) value; always read this column next to `coverage_pct`. |
| `seeds_category_fully_covered` | How many seeds covered every bin in the category. |

### A.4.6 `report/bugs.csv` - defect detection (Table 6.5)

| Column | Meaning |
|---|---|
| `defect_classes` | Distinct `(failing identifier, checker type)` pairs. **Rank on this.** |
| `mismatch_records` | Every individual mismatch record. `compare_responses` emits one per (field, cycle), so one stuck-at output yields up to `n_cycles` records for a single defect. Transparency only. |
| `stimuli_with_a_mismatch` | Stimuli producing at least one record. Saturates at the budget whenever the DUT misbehaves broadly. |
| `cycle_bucketed_signatures` | As in A.4.1. Also saturates. |
| `stimuli_to_first_bug` | First stimulus with any mismatch. |
| `mean_stimuli_per_defect_class` | Mean, over classes, of the stimulus index at which each first appeared. A speed measure that survives when `stimuli_to_first_bug` degenerates. |
| `seeds_with_zero_bugs` | Seeds that found nothing at all. |

**The identifier is not always a signal.** It resolves as
`assertion or bin or field`, so:

| Record type | Identifier | Example class |
|---|---|---|
| DUT-vs-golden output mismatch | the RTL pin | `full\|output_mismatch` |
| Post-assertion failure | the coverage bin | `B6\|post_assert_fail` |
| Simulator abort | the literal `simulation_abort` | `simulation_abort\|dut_simulation_failure` |

Phrase it in the thesis as *"the pair (failing identifier, checker type),
where the identifier is the RTL signal for output mismatches and the coverage
bin for assertion failures"*.

**A simulator abort is a real detection, not harness noise.** GHDL raises a
bound-check failure when the injected fault drives a signal outside its
declared range (`rtl_dir/fifo.vhd`: `count <= count + 2` against
`integer range 0 to f_DEPTH`). It is counted as a defect class *and* reported
separately as `metrics.json:simulation_failures`, because an aborted stimulus
produces no responses and therefore contributes no cycle-level records - an
arm that triggers many aborts will show a *lower* `mismatch_records` while
detecting *more*.

### A.4.7 `report/escalation.csv` - Table 6.7

| Column | Meaning |
|---|---|
| `natural_detection_rate` | Bug-finding stimuli detected in the normal crossover regime, divided by all bug-finding stimuli. `1.000` = nothing depended on havoc. |
| `escalation_rate` | Fraction of all executed stimuli bred during a havoc generation. `0.000` = the regime never triggered. |
| `escalation_success` | Of the escalated stimuli, the fraction that found a bug. `never` when nothing was escalated. |

---

## A.5 Metrics that must not be used for ranking

| Metric | Why not |
|---|---|
| `cycle_bucketed_signatures` | Re-counts one defect per cycle bucket; tracks budget, not defect population. |
| `stimuli_with_a_mismatch` | Saturates at the budget on a broadly-broken DUT. |
| `mismatch_records` | One defect produces up to one record per cycle; also *anti*-correlated with abort-style detections. |
| `bugs_found` | Counts stimuli, not defects. |
| `first_bug_at` | Degenerates to 1.0 for every arm when the DUT fails immediately. |
| `final_coverage_pct` | Degenerates once every arm saturates the coverage plan; use `auc` and the corner-case columns instead. |

## A.6 Artefact -> producing function

| Artefact | Produced by |
|---|---|
| `results/coverage_curves.png` | `analyze.py:section_coverage` |
| `results/diversity_per_gen.png` | `analyze.py:plot_diversity` |
| `results/summary_table.csv`, `per_run_table.csv`, `stats.csv` | `analyze.py:write_tables` |
| `report/convergence.csv` | `analyze.py:section_coverage` |
| `report/bin_category.csv`, `hard_bins_heatmap.png` | `analyze.py:section_categories` |
| `report/bugs.csv`, `bugs_over_stimuli.png` | `analyze.py:section_bugs` |
| `report/escalation.csv`, `escalation_bar.png` | `analyze.py:section_escalation` |
| `results/summary.md` | `analyze.py:main` |
| `metrics.json` (per run) | `scripts/run_strategy.py` |
| corrected defect metrics | `scripts/rescore_runs.py` |
| Cost vs AUC scatter (Plot 6.6) | **not implemented** - data exists in `metrics.json:llm_usage` and `wall_clock_per_generation` |
