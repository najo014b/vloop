# FIFO LLM + GA Verification Project

This project verifies a VHDL FIFO design using a coverage-driven loop made of:

- `pydantic_ai` LLM stimulus generation
- a Python FIFO software/reference model
- a VHDL DUT simulated with cocotb + GHDL
- DUT-vs-software-model scoreboard comparison
- coverage and fitness scoring
- a genetic algorithm loop with selection, crossover, mutation, and feedback to the LLM

The goal is to generate meaningful FIFO stimulus, execute the same stimulus on both the software model and the VHDL DUT, detect mismatches, and improve future stimulus using coverage feedback.

## High-Level Flow

The implemented flow follows this structure:

```text
Fixed coverage plan
  -> pydantic_ai LLM stimulus generation
  -> generate initial population N
  -> for each stimulus candidate:
       execute Python software model
       execute VHDL DUT with cocotb/GHDL
       collect coverage
       collect DUT/SW mismatches
       calculate fitness
  -> selection / crossover / mutation
  -> feedback missed bins to LLM
  -> create new population
  -> termination check
```

Termination happens when the target coverage score is reached and DUT/SW mismatches are zero, or when the generation limit is reached.

## Repository Layout

```text
README.md
requirements.txt
.env.example

rtl_dir/
  fifo.vhd                 VHDL FIFO DUT
  coverplan.py             Coverage bin definitions and fitness score

software_model/
  software_model.py        Python FIFO reference model

verif/
  main.py                  Main LLM + GA + DUT/SW loop
  targeter.py              pydantic_ai LLM stimulus generator
  models.py                Main Pydantic data models
  stimulus_schema.py       Additional stimulus schema
  scoreboard.py            DUT vs software model comparison
  llm_generator.py         Alternate pydantic_ai stimulus helper

testbench/
  test_fifo_cocotb.py      cocotb testbench
  test_fifo_runner.py      pytest/cocotb-test runner
  Makefile                 Make-based runner kept for compatibility

output/
  runs/                    Main LLM/GA experiment runs
  cocotb/                  Latest standalone cocotb run
  cocotb_archive/          Archived standalone cocotb runs
  cocotb_build/            Temporary simulator build files
```

## Environment

The intended conda environment is `lenv`.

```powershell
conda activate lenv
python -m pip install -r requirements.txt
```

Required Python packages are listed in `requirements.txt`, including:

- `pydantic-ai`
- `openai`
- `anthropic`
- `python-dotenv`
- `cocotb`
- `cocotb-test`
- `pytest`

External tools are also required:

- GHDL
- Make

On this Windows setup, these were installed using `winget`. Verify:

```powershell
where ghdl
where make
ghdl --version
make --version
```

If they are not found after installation, close and reopen VS Code or the terminal so PATH is refreshed.

## LLM Key Setup

Create a `.env` file in the project root. Do not commit this file.

Example:

```text
OPENAI_API_KEY=your_actual_key_here
PYDANTIC_AI_MODEL=google:gemini-2.5-flash
```

You can store keys for multiple providers:

```text
OPENAI_API_KEY=...
ANTHROPIC_API_KEY=...
PYDANTIC_AI_MODEL=google:gemini-2.5-flash
```

Use a different model for one run with `--model`:

```powershell
python verif\main.py --model google:gemini-2.5-flash-mini
python verif\main.py --model anthropic:claude-3-5-sonnet-latest
```

`pydantic_ai` chooses the provider from the model prefix, such as `openai:` or `anthropic:`.

## Main Run Command

Small smoke test:

```powershell
conda activate lenv
python verif\main.py --population-size 2 --generations 3 --run-name smoke_001
```

Normal experiment:

```powershell
python verif\main.py --population-size 6 --generations 100 --run-name flow_run_001
```

Software-model-only mode:

```powershell
python verif\main.py --dut-mode off --population-size 2 --generations 3
```

## Main Arguments

```text
--model MODEL
    pydantic_ai model name. Overrides PYDANTIC_AI_MODEL.

--population-size N
    Number of stimulus candidates per generation.
    This is the N in "population = N" from the flow diagram.

--generations N
    Maximum number of GA generations.

--target-score N
    Stop when coverage score reaches this value and DUT mismatches are zero.

--mutation-rate F
    Probability of mutating each transaction in a GA child.

--seed N
    Random seed for reproducible crossover/mutation.

--run-name NAME
    Name of the output folder under output/runs/.

--fifo-depth N
    FIFO depth used by the software model. Default is 32 to match the VHDL generic.

--dut-mode all|off
    all: run every candidate on the VHDL DUT using cocotb.
    off: run software model only.
```

`--population-size 6` is not a fixed reference value. It is just a practical starting value. Larger populations explore more candidates but run slower because each candidate can invoke cocotb/GHDL.

## Data Models

The main data models are in `verif/models.py`.

`FIFOTransaction` contains the input stimulus for one cycle:

```text
cycle
syn_reset
wr_en
rd_en
wr_data
```

`FIFOStimulus` contains:

```text
stimulus_id
target_bins
transactions
```

`FIFOResponse` contains observed or expected outputs:

```text
cycle
count
empty
full
data_read
source
```

Note: the VHDL DUT does not expose internal `count`. The software model has `count`; DUT output dumps include only real DUT pins.

## LLM Stimulus Generation

LLM stimulus generation is handled by `verif/targeter.py`.

It uses:

```python
pydantic_ai.Agent(..., output_type=GeneratedFIFOStimulus)
```

The LLM must return structured output matching the schema. There is no fake fallback stimulus in the LLM path. If credentials are missing or the model cannot run, the program fails instead of inventing data.

The prompt asks for:

- exactly 50 transactions
- cycles 0 to 49
- reset at cycle 0
- write-only cycles
- read-only cycles
- simultaneous read/write cycles
- idle cycles
- corner values such as `0x0000` and `0x00FF`
- focus on missed coverage bins when feedback is available

## Genetic Algorithm Behavior

The GA loop is in `verif/main.py`.

For each generation:

1. Evaluate every candidate in the population.
2. Run software model.
3. Run VHDL DUT if `--dut-mode all`.
4. Collect coverage hits.
5. Collect DUT/SW mismatches.
6. Calculate fitness.
7. Rank population by fitness.
8. Preserve elite candidates.
9. Create children using crossover.
10. Mutate children.
11. Replace one candidate with a focused LLM-generated stimulus for missed bins.
12. Check termination.

Fitness is based on coverage score with a penalty for DUT mismatches.

## DUT Execution

The DUT flow uses:

```text
testbench/test_fifo_runner.py
  -> cocotb_test.simulator.run(...)
  -> testbench/test_fifo_cocotb.py
  -> rtl_dir/fifo.vhd
```

The same stimulus file is loaded by cocotb and applied cycle by cycle to the DUT.

The testbench drives:

```text
syn_reset
write
read
data_write
```

It observes:

```text
empty
full
data_read
```

The testbench waits for:

```python
await RisingEdge(dut.syn_clock)
await ReadOnly()
```

This is important because VHDL registered outputs settle after the clock edge in later simulation phases.

## Software Model

The Python reference model is in `software_model/software_model.py`.

It models FIFO behavior with:

- synchronous reset
- bounded depth
- write when not full
- read when not empty
- simultaneous read/write preserving count when both operations are valid

The default depth used by `main.py` is 32 to match `fifo.vhd`.

## Scoreboard

The scoreboard is in `verif/scoreboard.py`.

It compares DUT responses against software model responses for:

- `cycle`
- `empty`
- `full`
- `data_read`

When a mismatch occurs, `mismatches.json` includes:

- mismatch type
- cycle
- DUT value
- software model expected value
- exact stimulus transaction that caused the mismatch

Example:

```json
{
  "type": "data_read_mismatch",
  "cycle": 16,
  "dut": 5,
  "sw": 6,
  "stimulus": {
    "cycle": 16,
    "syn_reset": 0,
    "wr_en": 0,
    "rd_en": 1,
    "wr_data": 0,
    "wr_data_hex": "0x0000"
  }
}
```

Here `dut` is the VHDL DUT observed value and `sw` is the software model expected value.

## Coverage

Coverage is defined in `rtl_dir/coverplan.py`.

The bins currently track FIFO situations such as:

- write when empty
- read when full
- near-full write
- single-entry read
- simultaneous read/write
- write while full
- read while empty
- full state
- near-full state
- single-entry state
- write data `0x00`
- write data `0xFF`

Coverage output is saved as:

```text
coverage_hits.json
```

## Main Output Folders

Each `verif/main.py` run creates:

```text
output/runs/<run_name>/
```

Important files:

```text
stim_001.json
    Best final stimulus selected by GA.

sw_responses.json
    Software model responses for the best stimulus.

dut_responses.json
    DUT output pins observed by cocotb for the best stimulus.

mismatches.json
    DUT/SW mismatch records only.

coverage_hits.json
    Coverage bin results for the best stimulus.

generation_log.json
    Per-generation population ranking, score, fitness, mismatches, and DUT result paths.

run_config.json
    Model, population size, generations, seed, FIFO depth, best score, and other run settings.

stim_001_sv.txt
    SystemVerilog-style stimulus signal table.

dut/genXXX/<stimulus_id>/
    Per-candidate cocotb output folders created during the GA loop.
```

The latest main run path is stored in:

```text
output/latest_run.txt
```

## Standalone Cocotb Output

Standalone cocotb runs write latest readable results to:

```text
output/cocotb/
```

Files:

```text
input_stimulus.json
    Exact input stimulus used by this cocotb run.

stim_001.json
    Stimulus copied into the result folder.

dut_responses.json
    DUT observed output pins.

sw_responses.json
    Software model expected responses.

mismatches.json
    Only mismatching fields. Empty list means pass.

coverage_hits.json
    Coverage bin hit map.

combined_trace.json
    Cycle-by-cycle stimulus + DUT output + software expected + mismatches.
```

Before each standalone cocotb run, the previous readable files in `output/cocotb/` are moved to:

```text
output/cocotb_archive/<timestamp>/
```

The latest standalone cocotb folder is recorded in:

```text
output/latest_cocotb_run.txt
```

## Combined Trace

`combined_trace.json` is the easiest file to read when debugging.

Each cycle contains:

- input stimulus
- DUT outputs
- software expected outputs
- mismatches for that cycle

Example:

```json
{
  "cycle": 1,
  "stimulus": {
    "syn_reset": 0,
    "wr_en": 1,
    "rd_en": 0,
    "wr_data": 1,
    "wr_data_hex": "0x0001"
  },
  "dut_outputs": {
    "cycle": 1,
    "empty": 0,
    "full": 0,
    "data_read": 0,
    "source": "dut",
    "note": "DUT internal count is not exposed by fifo.vhd"
  },
  "sw_expected": {
    "cycle": 1,
    "count": 1,
    "empty": 0,
    "full": 0,
    "data_read": 0,
    "source": "model"
  },
  "mismatches": []
}
```

## Standalone DUT/SW Check

Run the most recent generated stimulus:

```powershell
python -m pytest testbench\test_fifo_runner.py -q
```

Run a specific stimulus:

```powershell
$env:STIMULUS_JSON="C:\Users\narsi\Desktop\proje\v\output\cocotb\stim_001.json"
python -m pytest testbench\test_fifo_runner.py -q
```

## Simulator Build Folder

`output/cocotb_build/` is created by cocotb/GHDL. It contains temporary simulator build files and XML result files.

This folder can be deleted. It will be regenerated.

## Current FIFO Notes

The VHDL FIFO is in `rtl_dir/fifo.vhd`.

A previous bug was found in simultaneous read/write count handling. The old VHDL could assign `count` twice in one clock, causing the read assignment to override the write assignment. The fixed behavior is:

```text
write only      -> count + 1
read only       -> count - 1
read and write  -> count unchanged
```

The Python software model was aligned with the same FIFO semantics.

Current standalone cocotb result after the fix:

```text
mismatches.json = []
```

## Common Commands

Check help:

```powershell
python verif\main.py --help
```

Small full-flow run:

```powershell
python verif\main.py --population-size 2 --generations 3 --run-name first_loop
```

Normal full-flow run:

```powershell
python verif\main.py --population-size 6 --generations 100 --run-name flow_run_001
```

Software-only run:

```powershell
python verif\main.py --dut-mode off --population-size 2 --generations 3
```

Standalone cocotb check:

```powershell
python -m pytest testbench\test_fifo_runner.py -q
```

Compile-check Python files:

```powershell
python -m py_compile verif\main.py testbench\test_fifo_runner.py testbench\test_fifo_cocotb.py
```

## Troubleshooting

Missing LLM key:

```text
Missing credentials
```

Fix: create `.env` with the correct provider key.

GHDL not found:

```text
where ghdl
```

If not found, install GHDL and reopen the terminal.

Make not found:

```text
where make
```

If not found, install Make and reopen the terminal.

No stimulus found:

```text
Stimulus file not found
```

Fix: run `verif/main.py` first or set `STIMULUS_JSON`.

Cocotb mismatch:

Check:

```text
output/cocotb/mismatches.json
output/cocotb/combined_trace.json
```

`combined_trace.json` shows the exact input and output values for each cycle.

## Notes

- `.env` should remain private.
- `output/cocotb_build/` is temporary simulator data.
- `output/cocotb_archive/` stores previous standalone cocotb experiment results.
- `output/runs/` stores main LLM/GA experiment results.
- The DUT does not expose internal `count`; the software model does.
