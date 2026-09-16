# Strategy Comparison Experiment

Controlled comparison of stimulus-search strategies against the existing GA.
**Only the search step differs between arms.** The coverage plan, generation-0
seeding, dual-model execution, fitness, `BinSuccessTracker`, the AFL-havoc
switch and termination are all reused from `verif/core` unchanged.

Nothing under `verif/core` was modified. The experiment is additive:
`verif/core/strategy.py`, `verif/core/strategies/`, `scripts/`, `tests/`.
The production CLI (`verif/run_generic.py`) is untouched and still runs the
engine's own loop.

## Install

```bash
pip install -r requirements-experiment.txt
```

### Known limitation: the PyVSC backend does not install on Windows

`pyvsc` hard-imports `pyboolector` at module load
(`vsc/model/constraint_model.py`), and `pyboolector`:

* publishes **no binary wheel for win_amd64** at any version
  (`pip download pyboolector --only-binary=:all:` → `from versions: none`);
* fails to build from source regardless of toolchain — its sdist is missing
  `CMakeLists.txt`, so `setup.py` raises `FileNotFoundError` even with
  `cmake` installed.

The CDG **arm still runs** on Windows. `cdg_strategy.py` catches the
`ImportError` and falls back to an equivalent built-in sampler, recording
which backend actually executed as `self.backend`. That value is propagated
into `metrics.json` as `strategy_backend` and into the generated
`summary.md` as a "Backend note", so a run can never be silently mistaken
for a PyVSC-backed one.

**Every CDG run in this repository — all 68, across `cdg`, `cdg_llm` and
`cdg_random` — recorded `strategy_backend: "builtin"`.** No result here was
produced by PyVSC constraint solving, and none may be described as such.
For a genuinely PyVSC-backed arm, run under WSL/Linux where `pyboolector`
ships manylinux wheels, and re-run the whole arm rather than topping up:
mixing backends across sweeps confounds the backend with whatever the sweep
is meant to compare.

## Run

```bash
# tests
pytest tests/test_strategies.py -v

# one arm, one seed
python scripts/run_strategy.py --strategy pso --seed 0 \
       --population-size 5 --generations 10

# full sweep (strategies x seeds), then analysis
python scripts/run_experiment.py --strategies random ga pso cdg \
       --seeds 5 --population-size 5 --generations 100

# re-analyse an existing experiment
python scripts/analyze.py output/experiments/<exp_dir>
```

`run_experiment.py --resume <exp_dir>` skips any (strategy, seed) pair whose
`metrics.json` already exists.

Add `--dut-mode all` to run the RTL through cocotb as well as the golden
model. It is far slower; the default `off` scoreboards against the golden
model only.

## Equal budget

Every arm executes exactly `population_size x generations` stimuli. This is
asserted twice in `run_strategy.py`: once per generation (a strategy must
return exactly `population_size` stimuli) and once at the end
(`executed == expected`). Python, numpy and pyswarms are all seeded from
`--seed`. (`pyvsc` is not — it is never imported on this platform; the CDG
arm's built-in sampler draws from the seeded `rng` passed to `propose()`.)

## The arms

| arm | what it does |
|---|---|
| `random` | `ga.random_stimulus()` N times per generation. Ignores fitness and coverage. The control. |
| `ga` | Imports `ga.crossover` / `ga.mutate` / `ga.havoc_mutate`. Tournament selection + elitism. |
| `pso` | pyswarms. BinaryPSO over flag fields, GlobalBestPSO over integer fields, cost = `-fitness`. |
| `cdg` | Coverage-directed resampling biased toward unhit bins, regenerated fresh each generation. Ignores fitness by design. PyVSC is the intended backend; every run here used the equivalent built-in sampler (see "Known limitation" above). |

### Why `ga_strategy.py` implements its own selection

`verif/core/ga.py` exposes no selection function — `GenericEngine.breed_population`
picks parents inline with `rng.sample` over (seeds + archive elites), which
cannot be imported. Crossover and mutation *are* imported; only parent
selection is local. This is the one place the GA arm is not a direct import,
and it is noted in that file's docstring.

## Genome encoding (`verif/core/strategies/encoding.py`)

Read from the schema at runtime, not hardcoded. For the fifo DUT:

| field | range | block |
|---|---|---|
| `syn_reset` | 0..1 | binary |
| `write` | 0..1 | binary |
| `read` | 0..1 | binary |
| `data_write` | 0..65535 | continuous (round + clip) |

With `num_transactions = 80`: **240 binary dimensions, 80 continuous**.

`syn_reset` is encoded despite being declared `mutable=False`. That flag only
stops the GA's mutation operators touching the field; `ga.random_stimulus`
still emits mid-stream resets, and reset-mid-transaction is itself one of the
behaviours under test. Reconstructing it from the schema loses information
and breaks `decode(encode(s)) == s` — which the test suite asserts. What the
schema *does* own is the cycle-0 reset value, which `decode` re-pins so a
search can never emit a stimulus the validator would reject.

## Bin categories

`verif/core/strategies/bin_categories.json` classifies every bin, derived
from the predicates in `verif/duts/fifo/coverage.py`, not from bin names:

* **basic** (B5, B11, B12) — satisfiable by one transaction's own stimulus
  fields; no state dependence.
* **state_aware** (B1, B7, B10) — reads internal state (`empty`/`full`/`count`),
  but the state is reachable without a constructed sequence (empty is the
  post-reset state; `count==1` follows from one write).
* **corner_case** (B2, B3, B4, B6, B8, B9) — needs a specific multi-cycle
  sequence: driving occupancy to a boundary (`DEPTH-1`, `DEPTH`) and acting
  exactly there, or an overflow/underflow attempt that must be blocked.

## Escalation semantics — read this before citing the fourth section

**There is no force-debug mechanism in `verif/core`.** Grepping
`force|debug|escalat` across `verif/core/*.py` returns exactly one hit:
`schema.py`'s "Force the reset field on at cycle 0", which is unrelated.
`verif/run_generic.py`'s `--use-llm` help text mentions "escalate", but that
behaviour is not implemented.

What core *does* have is the `no_bug_patience` switch from crossover breeding
to AFL havoc-mutation generations (`afl_scheduled` / `afl_started` events).
The experiment records that switch:

```
escalated                 stimulus bred during an AFL-havoc generation
detected_naturally        found a mismatch while NOT escalated
detected_after_escalation found a mismatch while escalated
```

`metrics.json` carries
`"escalation_semantics": "afl_havoc_switch (no force-debug mode in core)"`,
and the report section is titled **"Natural Detection vs. AFL-Havoc
Escalation Rate"** rather than "Force-Debug", so the distinction survives
into the write-up.

If `escalation_rate` is 0.000 for every arm, the patience threshold was never
reached — bugs were found often enough that the havoc regime never fired.
That makes the section vacuous, not negative.

## Output layout

```
output/experiments/<exp_YYYYMMDD_HHMMSS>/
  config.json
  runs/<strategy>/seed_<k>/
    gen000_status.json ...   metrics.json   final_report.json   run.log
    live_events.jsonl        bin_success_rates.json
  results/
    per_run_table.csv  summary_table.csv  stats.csv
    coverage_curves.png  diversity_per_gen.png  summary.md
    report/
      convergence.csv  bin_category.csv  hard_bins_heatmap.png
      bugs.csv  bugs_over_stimuli.png  escalation.csv  escalation_bar.png
```

Every script prints the absolute path it wrote to.

## Sanity warnings

`analyze.py` prints these and appends them to `summary.md`:

* **random beats PSO on AUC** → the PSO encoding or the velocity/position
  update is likely wrong; an informed search should not lose to unguided
  sampling.
* **CDG fastest coverage but fewer distinct bugs** → expected trade-off, noted
  rather than flagged as a defect. CDG steers on coverage and ignores fitness.
* **PSO diversity below 10% of generation 0** → swarm stagnation; later
  generations re-evaluate near-identical stimuli.

## Interpreting the numbers

* **AUC** integrates coverage over the whole budget, so it rewards reaching
  bins *early*. Two arms can share a final coverage figure and differ sharply
  on AUC.
* **`total bugs`** counts stimuli that produced any mismatch, so it scales with
  how often an arm re-triggers the same defect. **`distinct`** deduplicates by
  the archive's bug signature. Judge arms on distinct bugs and
  time-to-first-bug.
* A category at 0% across *every* arm is a reachability limit of the stimulus
  budget, not a ranking signal between arms.

All GA-vs-other comparisons use two-sided Mann-Whitney U
(`scipy.stats.mannwhitneyu`) over per-seed values. With few seeds the test has
little power — 3 seeds per arm cannot produce p < 0.05 for most comparisons,
so use 5+ seeds for any claim you intend to publish.
