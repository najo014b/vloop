# LLM + GA Hardware Verification Framework

A DUT-agnostic, coverage-driven verification framework combining:

- `pydantic_ai` LLM stimulus generation, constrained to each DUT's declared field schema
- a generic genetic algorithm (selection, crossover, mutation, stagnation-triggered escalation)
- VHDL/Verilog DUT simulation via a single generic cocotb driver + GHDL
- a Python (or external C/C++/SystemC) golden reference model per DUT
- DUT-vs-golden scoreboard comparison, coverage bin tracking, and trace-wide assertions
- optional golden-free "assertion mode" for DUTs with no reference model

The engine, GA operators, scoreboard, and cocotb driver name no specific DUT or signal. A new DUT is onboarded by adding a small plugin package under `verif/duts/` — everything else (schema inference, stimulus generation, GA evolution, cocotb driving, scoring) is reused unchanged. Four DUTs currently ship with the framework: `fifo`, `fifo_uart`, `gaussian_filter`, `spc_fsm`.

## High-Level Flow

```text
Load DUT package (RTL + golden model + coverage bins)
  -> infer/read transaction schema
  -> generate initial population N (LLM or local patterns)
  -> for each stimulus candidate:
       run golden model (or DUT trace, in assertion mode)
       run VHDL/Verilog DUT via cocotb/GHDL (optional, --dut-mode all)
       evaluate coverage bins + trace-wide assertions
       compare DUT vs golden responses
       compute fitness = coverage_score - 0.25 * mismatches
  -> rank, elitism, crossover, mutation -> next population
  -> stagnation check -> escalate with bin-targeted corner stimuli
  -> termination check
```

Termination: all coverage bins hit **and** zero mismatches, or the generation limit is reached.

## Repository Layout

```text
README.md
requirements.txt
run_sc                        run cheatsheet (conda)
.env.example

rtl_dir/                      RTL sources for all DUTs
  fifo.vhd
  gaussian_filter.vhd
  SPC_FSM.vhd
  FIFO_UART/                  FIFO.vhd, UART_TX.vhd, TOP_WRAPPER.vhd

verif/
  run_generic.py              CLI entry point - run any DUT through the engine
  rtl_parser.py                parses RTL ports (used for schema/signal auto-derivation)
  bin_tracker.py               cross-run/cross-generation per-bin hit stats (BinSuccessTracker, BinSelector)

  core/                        DUT-agnostic engine - names no specific DUT or signal
    adapter.py                 DUTAdapter dataclass + load_adapter() plugin loader
    schema.py                  TransactionSchema / Field / FieldKind
    ga.py                      crossover, mutation, structural patterns, diversity/Hamming distance
    generator.py                LLMStimulusGenerator - schema-driven pydantic-ai stimulus generation
    engine.py                  GenericEngine - main GA loop, stagnation escalation
    scoreboard.py               DUT-vs-golden comparison, coverage evaluation, assertion evaluation
    golden_backends.py          SubprocessGoldenModel - external C/C++/SystemC golden models

  duts/                        one plugin package per DUT
    fifo/                      model.py, coverage.py, dut.json
    fifo_uart/                 model.py, coverage.py, dut.json
    gaussian_filter/           model.py, coverage.py, dut.json
    spc_fsm/                   model.py, coverage.py, dut.json

testbench/
  generic_cocotb.py            single DUT-agnostic cocotb driver, driven by a field->signal map
  generic_runner.py            pytest/cocotb-test subprocess entry point
  Makefile

examples/
  golden_models/               example external golden models (C/C++/SystemC) per DUT

output/
  runs/                        legacy single-DUT run outputs
  generic_runs/                 run_generic.py outputs, one folder per run: <dut>_<timestamp>/
  <dut>_coverplan.json          human-readable coverage bin definitions per DUT
  bin_success_rates.json        cross-run per-bin hit/clean-hit success rates
  cocotb_build/                 temporary GHDL/cocotb build files (safe to delete, regenerated)
```

## The DUT Plugin Contract

A DUT is a directory discovered by convention under `verif/duts/<name>/`:

```text
<dut_dir>/
    rtl/                  (1) RTL sources (.vhd/.vhdl/.v/.sv) - or point rtl_dir elsewhere in the manifest
    model.py               (2) defines GOLDEN: GoldenModel, or build_golden()  - OPTIONAL, see below
    coverage.py             (3) defines BINS: dict[str, predicate]  - REQUIRED, non-empty
                                 optional POST_ASSERTIONS, ASSERTIONS, BIN_DESCRIPTIONS, MANDATORY_VALUES
    dut.json | dut.toml     optional manifest: overrides + signal map
```

`testbench.py` is not needed per DUT - `testbench/generic_cocotb.py` drives every DUT identically from the manifest's field->signal map.

Anything the manifest omits is auto-derived:

- transaction schema -> parsed from RTL input ports (`rtl_parser.py`)
- toplevel / DUT name -> from the RTL entity/module
- clock port -> name heuristic
- signal map (field -> pin) -> identity (field name == RTL port name)

Omitting `GOLDEN` from `model.py` entirely runs the DUT in **golden-free "assertion mode"**: there is no reference model, the DUT trace is the observed behaviour, and coverage bins + trace-wide `ASSERTIONS` are the sole oracle. `run_generic.py` forces `--dut-mode all` automatically in this case, since the RTL must run.

Escape hatch: a package's `model.py` can define `build_adapter(rtl_dir, manifest)` to construct the `DUTAdapter` fully by hand, bypassing all auto-wiring.

### Shipped DUTs

| DUT | Toplevel | Bins | Notes |
|---|---|---|---|
| `fifo` | `fifo` | 12 | golden-referenced |
| `fifo_uart` | `f_uart_wfsm` | - | golden-referenced, custom signal map |
| `gaussian_filter` | `g_filter_cgat` | 12 | golden-referenced, streaming pixel pipeline |
| `spc_fsm` | `SPC_FSM_stuck` | 12 | golden-referenced FSM |

## Environment

The intended conda environment is `lenv`.

```powershell
conda activate lenv
python -m pip install -r requirements.txt
```

Required Python packages are listed in `requirements.txt`, including `pydantic`, `pydantic-ai`, `openai`, `anthropic`, `python-dotenv`, `cocotb`, `cocotb-test`, `pytest`.

External tools also required: **GHDL** and **Make**. On this Windows setup these were installed using `winget`. Verify:

```powershell
where ghdl
where make
ghdl --version
make --version
```

If they are not found after installation, close and reopen VS Code or the terminal so PATH is refreshed.

## LLM Key Setup

Create a `.env` file in the project root (never commit it):

```text
OPENAI_API_KEY=your_actual_key_here
ANTHROPIC_API_KEY=...
PYDANTIC_AI_MODEL=google:gemini-2.5-flash
```

`pydantic_ai` chooses the provider from the model prefix (`openai:`, `anthropic:`, `google:`, ...). Override per run with `--model`.

## Running

Entry point is `verif/run_generic.py`. Pick a DUT with `--dut` (a name under `verif/duts/`, or a path).

```powershell
# Zero API calls, model-only smoke test
python verif/run_generic.py --dut fifo --run-locally --dut-mode off --population-size 50 --generations 200

# Zero API calls, with real GHDL RTL simulation
python verif/run_generic.py --dut fifo --run-locally --dut-mode all --population-size 50 --generations 50

# LLM-driven generation + RTL simulation
python verif/run_generic.py --dut fifo --use-llm --dut-mode all --population-size 50 --generations 100

# Any other shipped DUT works identically
python verif/run_generic.py --dut spc_fsm --use-llm --dut-mode all
python verif/run_generic.py --dut gaussian_filter --run-locally --dut-mode all
```

See `run_sc` for a running cheatsheet.

### Key Arguments

```text
--dut NAME|PATH        DUT package under verif/duts/, or a path (required)
--population-size N     candidates per generation (default 50)
--generations N         max GA generations (default 200)
--mutation-rate F        per-transaction mutation probability (default 0.08)
--diversity-threshold F  (default 0.08)
--stagnation-patience N generations without improvement before escalation (default 5)
--seed N                 RNG seed
--dut-mode off|all      off = golden model only; all = also run RTL via cocotb/GHDL
--use-llm                LLM-generated/escalated stimuli; falls back to local patterns if unavailable
--run-locally            zero API calls - every stimulus from local structural patterns
--model MODEL            pydantic-ai model name, overrides PYDANTIC_AI_MODEL
--golden-format python|c|cpp|systemc   language of the golden model (needs --golden-cmd if non-python)
--golden-cmd CMD         command to launch an external golden-model executable
--golden-persistent      keep one external golden-model process alive across stimuli
--run-name NAME          output folder name under output/generic_runs/
```

## Stimulus Generation (`verif/core/generator.py`)

The LLM output type is built dynamically from the DUT's `TransactionSchema` via `pydantic.create_model`, so the LLM is structurally constrained to the DUT's exact fields and bit-width ranges - it cannot emit an invalid field or out-of-range value. Up to 10 stimuli are requested per API call. Every returned stimulus is re-validated (`StimulusValidator`) before entering the population; anything invalid is rejected and backfilled with a local structural pattern, so the LLM can never corrupt a run.

Two tiers of coverage-bin exposure in the prompt:

- **System prompt** (fixed once per run): drivable fields + ranges, reset convention, mandatory values, and the *full* bin catalog - each bin's ID plus its one-line `BIN_DESCRIPTIONS` string from `coverage.py` (the bin's predicate lambda itself is never shown to the LLM, only this human-readable hint)
- **User prompt** (per generation batch): a *filtered subset* of those bin IDs - `_target_bins()` picks bins still below the 0.6 clean-hit-rate threshold (`BinSuccessTracker.active_bins`), then `BinSelector.select()` round-robins a batch (default 4) of those into the "targeting these coverage bins: ..." instruction, with any bins forced by stagnation escalation (`focus_bins`) pinned first

## Genetic Algorithm (`verif/core/ga.py`, `engine.py`)

Operators read the schema instead of naming a port, so the same code mutates a FIFO, a UART BFM, a filter pipeline, or an FSM without changes:

- **crossover**: single-point split across the transaction sequence
- **mutation**: per-transaction point mutation (control toggle / data-corner jump / idle) plus structural operators - random mid-stream reset injection and correlated control-line burst injection
- **pattern_stimulus**: 5 deterministic structural variants used for local seeding and stagnation-escalation corners, at zero API cost
- diversity measured via Hamming distance over control fields

Each generation: evaluate -> rank by fitness -> keep top 25% as elites -> fill the rest via fitness+diversity-weighted crossover/mutation (rejecting children too similar to existing next-gen members) -> if `stagnation_patience` generations pass without improvement, overwrite the weakest slots with stimuli targeted at still-missed bins.

## Evaluation (`verif/core/scoreboard.py`)

- `compare_responses`: field-by-field DUT-vs-golden diff over the golden model's declared output fields, per cycle
- `evaluate_coverage`: runs each bin's predicate over `(transaction, previous_response)`, first-hit-only, plus any paired `POST_ASSERTIONS`
- `evaluate_assertions`: runs trace-wide `ASSERTIONS` on every cycle - the sole oracle in golden-free mode
- `fitness_score(hits) = count(bins hit)`; engine fitness = `fitness_score - 0.25 * min(mismatches, total_bins)`

## Output

Each run writes to `output/generic_runs/<dut>_<timestamp>/` (or `--run-name`):

```text
best_stimulus.json      best stimulus found (transactions + target bins)
coverage_hits.json       per-bin hit map for the best stimulus
mismatches.json          mismatch/violation records for the best stimulus
generation_log.json      per-generation best score, fitness, mismatch count, diversity, escalation flag
bin_success_rates.json   per-run bin hit/clean-hit stats
dut/genXXX/<stimulus_id>/  per-candidate cocotb artifacts (candidate_stimulus.json, dut_responses.json, pytest logs)
```

Cross-run bin statistics accumulate in `output/bin_success_rates.json` (`BinSuccessTracker`): a bin's `success_rate` is `clean_hits / total_hits`, where a "clean" hit means that stimulus produced zero mismatches anywhere. Bins at or above the success threshold (default 0.6) are excluded from future LLM prompts so generation effort focuses on problem bins.

## Coverage Plans

`coverage.py`'s `BINS` (predicates) and `BIN_DESCRIPTIONS` (LLM-facing hint strings) are the only coverage data the engine and generator actually read at runtime - there is no code that exports or derives one from the other.

`output/<dut>_coverplan.json` files are a separate, hand-authored design doc per DUT - one entry per bin with `id`, `description`, `pre_cond`, `operation`, `post_assert`, and `bug_class` (e.g. `off_by_one_full`, `overflow_not_blocked`, `saturation_overflow`, `ack_state_hang`, `reset_ignored`). Bin IDs and intent line up with the corresponding `coverage.py`, but the wording isn't identical and nothing in the codebase loads these JSON files - treat them as planning/documentation artifacts, not a build output.

## Simulator Build Folder

`output/cocotb_build/` is created by cocotb/GHDL. It contains temporary simulator build files and XML result files. Safe to delete; it regenerates on the next run.

## Troubleshooting

Missing LLM key -> create `.env` with the correct provider key.

`where ghdl` / `where make` return nothing -> install and reopen the terminal so PATH refreshes.

`cocotb produced no dut_responses.json` -> check `dut/genXXX/<stimulus_id>/pytest_stdout.txt` and `pytest_stderr.txt` in the run folder for the GHDL/cocotb error.

Golden-free DUT run with `--dut-mode off` -> the CLI will force `--dut-mode all` automatically and print why; there is no reference model to score against otherwise.
