# Experiment Configurations

Reference for the strategy-comparison sweeps: what each (seeding, search)
configuration actually does, and what role it plays in the evaluation.
Intended as the source for Table 5.3 of the thesis.

Every claim below was read out of the code; the file and line are cited so it
can be re-checked after any refactor.

---

## The two axes

Seeding and search are independent. **Seeding** decides where generation 0
comes from; **search** decides every generation after it. `--seed-mode`
selects the first, `--strategy` the second.

### Axis 1 - Seeding (generation 0 only, unless `--llm-every-gen`)

| Mode | Method | Coverage-directed? | Varies with `--seed`? | Backend |
|---|---|---|---|---|
| `pattern` | `ga.pattern_stimulus`, five structural modes via `variant % 5` | **Tagging only** - `_rotate_target_bins` attaches `target_bins` metadata but never shapes stimulus content | Only through `mode 4`, which requires CONTROL fields - **no** for `fir` | `verif/core/ga.py` |
| `random` | `ga.random_stimulus` - per field, 50% a declared corner, 50% uniform in range | No | Yes, fully | `verif/core/ga.py` |
| LLM | `LLMStimulusGenerator.generate_population`, prompt targeted by `BinSelector` at still-unhit bins | **Yes** - shapes content toward uncovered bins | Yes (sampling nondeterminism) | pydantic-ai |

`--seed-mode` is a no-op under `--use-llm`: the generator owns seeding there
(guarded by `generator is None` in `scripts/run_strategy.py`). Sweep C is
therefore one sweep, not two.

### Axis 2 - Search (generations 1..N)

| Arm | Search mechanism | Uses fitness? | Uses coverage feedback? | Backend |
|---|---|---|---|---|
| `random` | `ga.random_stimulus()` x N | No | No | `core/ga.py` |
| `ga` | Elitism + tournament selection + `crossover` + `mutate` | Yes | **No** | `core/ga.py` |
| `pso` | BinaryPSO (flag fields) + GlobalBestPSO (integer fields), cost = -fitness | Yes | **No** | pyswarms |
| `cdg` | Coverage-biased resampling, weights biased toward unhit bins | No, by design | **Yes** | built-in sampler (PyVSC unavailable) |

`cdg`'s backend is the built-in sampler in every run recorded here; PyVSC
cannot be installed on Windows. See `docs/strategy_comparison.md`.

One caveat on "Uses coverage feedback" for `cdg`: `_bias_for`
(`verif/core/strategies/cdg_strategy.py:106-142`) derives its field
probabilities by keyword-matching the unhit bins' *description strings*
(`full`, `overflow`, `empty`, `underflow`) and applies them to control
fields named `write` and `read`. For a DUT whose control fields carry other
names the lookup falls back to an unbiased 0.5, so the biasing is fully
active on the FIFO DUTs and degrades toward undirected sampling elsewhere —
on `fir`, which has no CONTROL fields at all, it cannot act.

---

## Per-configuration detail

### Sweep A - `--seed-mode pattern` (no LLM)

| Configuration | Search mechanism | Uses fitness? | Uses coverage feedback? | Backend | Role |
|---|---|---|---|---|---|
| `pattern` + `random` | `ga.random_stimulus()` x N each generation | No | No | `core/ga.py` | Control - lower bound; discards the degenerate seed at gen 1 |
| `pattern` + `ga` | Elitism + tournament + `crossover` + `mutate` | Yes (binary bug-presence) | No | `core/ga.py` | Proposed method, **handicapped**: five identical parents on `fir` make crossover inert |
| `pattern` + `pso` | BinaryPSO + GlobalBestPSO, cost = -fitness | Yes (binary bug-presence) | No | pyswarms | Metaheuristic baseline, **handicapped**: swarm initialised at a single point |
| `pattern` + `cdg` | Coverage-biased resampling toward unhit bins | No, by design | **Yes** (in search) | built-in sampler | CRV baseline; near seeding-invariant, so it doubles as an internal control on the seeding axis |

### Sweep B - `--seed-mode random` (no LLM)

| Configuration | Search mechanism | Uses fitness? | Uses coverage feedback? | Backend | Role |
|---|---|---|---|---|---|
| `random` + `random` | `ga.random_stimulus()` x N each generation | No | No | `core/ga.py` | **Cleanest control** - seeding and search are the same process |
| `random` + `ga` | Elitism + tournament + `crossover` + `mutate` | Yes (binary bug-presence) | No | `core/ga.py` | **Proposed method, fair start - the headline number** |
| `random` + `pso` | BinaryPSO + GlobalBestPSO, cost = -fitness | Yes (binary bug-presence) | No | pyswarms | Metaheuristic baseline, fair start |
| `random` + `cdg` | Coverage-biased resampling toward unhit bins | No, by design | **Yes** (in search) | built-in sampler | CRV baseline, unchanged from Sweep A |

### Sweep C - `--use-llm` (seeding owned by the LLM)

| Configuration | Search mechanism | Uses fitness? | Uses coverage feedback? | Backend | Role |
|---|---|---|---|---|---|
| LLM + `random` | `ga.random_stimulus()` x N each generation | No | **Yes** (seeding only) | pydantic-ai + `core/ga.py` | **Sharpest diagnostic** - isolates the LLM's contribution with no search on top |
| LLM + `ga` | Elitism + tournament + `crossover` + `mutate` | Yes (binary bug-presence) | **Yes** (seeding only) | pydantic-ai + `core/ga.py` | **Full proposed system** |
| LLM + `pso` | BinaryPSO + GlobalBestPSO, cost = -fitness | Yes (binary bug-presence) | **Yes** (seeding only) | pydantic-ai + pyswarms | Metaheuristic + LLM seeding |
| LLM + `cdg` | Coverage-biased resampling toward unhit bins | No, by design | **Yes** (seeding **and** search) | pydantic-ai + built-in sampler | CRV + LLM seeding - largely discards the seeds |

---

## Three properties the tables depend on

These are architectural facts about the framework, not incidental details.
Each one is worth stating explicitly in the thesis; an examiner will find
them otherwise.

### 1. "Uses fitness" always means bug-presence, never coverage

`compute_fitness` returns `1.0 if eval_result.get("mismatches") else 0.0`
(`verif/core/qd.py:17-24`). There is no coverage term. The README's
`fitness = coverage_score - 0.25 * mismatches` describes something the code
does not do.

Consequence: on a mutant DUT under `--dut-mode all`, where nearly every
stimulus mismatches, fitness saturates at 1.0. Tournament selection then
picks close to uniformly at random and elitism preserves an arbitrary
member, so the GA degenerates toward mutation-only search. The existing
`output/experiments/adhoc/ga/seed_0/metrics.json` shows this directly:
fitness 1.0 on 11 of 12 stimuli.

### 2. Coverage never reaches the search except in `cdg`

`strategy.propose()` receives a `coverage` dict, but `ga_strategy` and
`pso_strategy` accept the parameter and never reference it in the body.
Only `cdg_strategy` reads it (`verif/core/strategies/cdg_strategy.py:155`).

Consequence: in Sweeps A and B the `ga` and `pso` configurations have **no
coverage feedback anywhere in the pipeline** - the `pattern` seeder only
tags stimuli with `target_bins`, it does not shape their content. Coverage-
directed behaviour enters this framework through *seeding*, not *search*.

### 3. `pattern` seeding is degenerate for schemas with no CONTROL fields

Every mode branch in `ga.pattern_stimulus` sits inside
`if cycle > 0 and controls:` (`verif/core/ga.py:566-635`). A schema with no
`FieldKind.CONTROL` field never enters it, so `variant % 5` has no effect and
`rng` is never consulted.

Measured on `fir` (population 5, 48 transactions):

| Seeding | Distinct stimuli | Mean pairwise diversity | Unique `data_in` values | Corners hit |
|---|---|---|---|---|
| `pattern` | **1** | **0.000** | 7 | 7/7 |
| `random` | 5 | 0.981 | ~120 | 7/7 |

Identical at seed 0 and seed 4 under `pattern`; different under `random`.
Per-DUT:

| DUT | CONTROL fields | Gen-0 identical across seeds? |
|---|---|---|
| `fifo` | `write`, `read` | No |
| `fir` | *(none)* | **Yes** |
| `gaussian_filter` | `valid_in` | No |

Consequence for `fir` under `pattern`: crossover recombines a stimulus with
itself, and the five `--seeds` share an identical starting population, so
they are not independent replications - which is what the error bars and the
Mann-Whitney test assume.

---

## Recommended configuration

Use `--seed-mode random` for the headline results, uniformly across all
DUTs, and keep `pattern` as an ablation row.

* `pattern` breaks independence of seeds and disables crossover on `fir`.
* Applying one seeding mode across every DUT keeps the cross-DUT generality
  table comparable; mixing modes per DUT would confound DUT with seeding.
* It does not bias the arm comparison: seeding is shared machinery, applied
  identically to every arm, so only the search step differs either way.
* What is given up: for DUTs *with* CONTROL fields, `pattern`'s structural
  modes construct deliberate multi-cycle sequences that random driving
  reaches only by chance. That is why it is kept as an ablation rather than
  deleted - the A-vs-B delta per DUT is itself a finding: structured seeding
  helps control-driven DUTs and does nothing for data-driven ones.

Record the choice in the setup table as an explicit parameter
(`seed_mode = random`). It is stored in each run's `metrics.json` and in the
sweep's `config.json`.

---

## Which comparisons are valid

| Comparison | Variables changed | Answers |
|---|---|---|
| B: `ga` vs `random` | search only | Does evolutionary search beat undirected sampling? |
| B: `ga` vs `pso` / `cdg` | search only | Does it beat established alternatives? |
| A vs B, same arm | seeding only | How sensitive is each arm to generation-0 seeding? |
| **B vs C, same arm** | LLM only | **The fair LLM test** - both start from diverse populations |
| A vs C, same arm | seeding *and* LLM | Confounded - do not attribute this gap to the LLM alone |

`cdg` should land in nearly the same place across all three sweeps, since it
regenerates from its constraint solver each generation. If it does not,
something other than seeding is varying and it is a bug to investigate
before trusting the rest of the numbers.

---

## Commands

Smoke test each configuration first (about two minutes each):

```powershell
python scripts/run_strategy.py --strategy ga --seed 0 --population-size 5 --generations 2 `
  --dut duts/fir --dut-mode all --seed-mode random `
  --golden-format vhdl --golden-rtl-dir "verif/duts/fir/fir_VHDL_golden"
```

Sweep A - local, `pattern` seeding (ablation):

```powershell
python scripts/run_experiment.py `
  --strategies random ga pso cdg `
  --seeds 5 --population-size 5 --generations 20 `
  --dut duts/fir --dut-mode all --seed-mode pattern `
  --golden-format vhdl --golden-rtl-dir "verif/duts/fir/fir_VHDL_golden"
```

Sweep B - local, `random` seeding (headline):

```powershell
python scripts/run_experiment.py `
  --strategies random ga pso cdg `
  --seeds 5 --population-size 5 --generations 20 `
  --dut duts/fir --dut-mode all --seed-mode random `
  --golden-format vhdl --golden-rtl-dir "verif/duts/fir/fir_VHDL_golden"
```

Sweep C - LLM seeding:

```powershell
python scripts/run_experiment.py `
  --strategies random ga pso cdg `
  --seeds 5 --population-size 5 --generations 20 `
  --dut duts/fir --dut-mode all `
  --golden-format vhdl --golden-rtl-dir "verif/duts/fir/fir_VHDL_golden" `
  --use-llm --model "openai:alias-code"
```

Analyse each sweep separately:

```powershell
python scripts/analyze.py output/experiments/<exp_dir>
```

Practical notes:

* Each sweep is 20 runs at roughly 14 minutes each (about 41.7 s/generation
  measured under `--dut-mode all` with the VHDL golden) - **approximately
  4.5 hours per sweep**. Use `--seeds 2` for a first pass, then rerun at 5
  for the numbers that go in the thesis.
* Resume an interrupted sweep with `--resume output/experiments/<exp_dir>`;
  it skips any (strategy, seed) pair that already has a `metrics.json`.
* Confirm Sweep C actually used the LLM: `llm_generation_calls` must be
  greater than 0 in its `metrics.json`. If the generator fails to construct,
  `run_strategy.py` prints `[!] LLM generator unavailable ... local seeds`
  and silently continues locally, producing a duplicate of Sweep A.
* Check `seed_mode` in each `metrics.json` to confirm which sweep a results
  directory belongs to.
* `pso` produced no `metrics.json` in `exp_20260904_075106` while `cdg` did;
  check the arm still runs before committing hours to a sweep.

---

## Known limitation: escalation is inert in the experiment harness

`run_strategy.py` tracks `mode`, `no_bug_streak` and `escalated` and writes
them into `metrics.json`, but never passes them to `strategy.propose()`,
whose signature has no `mode` parameter. `ga_strategy` reaches
`ga.havoc_mutate` only in the degenerate `len(population) < 2` branch
(`verif/core/strategies/ga_strategy.py:123-127`).

So in these sweeps `escalated` is a **label on the generation, not a
behaviour change**, and `no_bug_patience` has no effect on the search. This
is why the escalation section of `analyze.py` reports `escalation_rate
0.000` and `escalation_success never`.

The production engine does honour it: `breed_population(seeds, gen,
self.mode)` gates havoc on the mode (`verif/core/engine.py:1188-1190` and
`:1063`). Either wire `mode` through `propose()`, or measure escalation only
via `verif/run_generic.py` and say so in the thesis.
