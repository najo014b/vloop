# Appendix - Stimulus Generation Schema

Reference for the transaction schema that constrains every stimulus the
framework produces, and for the five DUT schemas instantiated from it.
Written for the thesis appendix; every claim cites the file it came from.

---

## A.1 The transaction model

A **stimulus** is an ordered sequence of *n* **transactions**. One
transaction is the set of values driven onto the DUT's input ports for one
clock cycle, so a stimulus is a complete *n*-cycle test sequence. The value
of *n* is fixed per DUT by `num_transactions` in its `dut.json` and never
varies within a run, which is what makes stimuli directly comparable and
crossover well defined.

    stimulus = [ txn_0, txn_1, ..., txn_{n-1} ]
    txn_i    = { "cycle": i, field_1: v_1, ..., field_m: v_m }

Every transaction carries its own `cycle` index, so a stimulus is
self-describing and can be replayed independently of the generator that
produced it.

## A.2 Field kinds

Each drivable input port becomes one `Field` (`verif/core/schema.py:26-40`).
Fields are typed, and the type determines how the search treats them
(`FieldKind`, `verif/core/schema.py:19-24`):

| Kind | Meaning | Treatment |
|---|---|---|
| `RESET` | Reset line | Forced high at cycle 0 by convention; declared `mutable=False`, so the GA never perturbs it |
| `CONTROL` | 1-bit enable / mode line | Mutable; drives the five structural seeding modes of `ga.pattern_stimulus` |
| `DATA` | Multi-bit payload | Mutable; receives corner-value emphasis during generation and mutation |

When a schema is inferred from RTL rather than declared by hand,
classification is purely structural (`schema.py:119-124`): a port the RTL
parser flags as a reset becomes `RESET`, any other 1-bit port becomes
`CONTROL`, and anything wider becomes `DATA`.

A `Field` is `(name, low, high, kind, mutable, explicit_corners)`. Bounds
are inclusive, and `clamp()` coerces any out-of-range value back into
`[low, high]`, so no operator can produce an unrepresentable stimulus.

## A.3 The reset convention

`apply_reset_convention` (`verif/core/schema.py:112-117`) forces the reset
field to `reset_value_at_cycle0` (default 1) at cycle 0 of every stimulus,
and leaves it untouched thereafter. It is applied by every generation path -
random, pattern, mutation and normalisation alike - so **every stimulus in
every arm begins from a known reset state**. Combined with `mutable=False`
on reset fields, this makes the DUT's starting state invariant across the
whole experiment, removing it as a source of variance between arms.

## A.4 Corner values

`Field.corners()` (`verif/core/schema.py:39-56`) returns the boundary values
worth forcing for a field. They are the vocabulary that both random
generation and pattern seeding draw from, and are computed rather than
enumerated by hand.

For a `DATA` field wider than one bit the set is:

| Component | Value | Rationale |
|---|---|---|
| Minimum | `low` | Range boundary |
| Maximum | `high` | Range boundary |
| Midpoint | `(low + high) // 2` | Sign boundary for two's-complement payloads |
| Walking one | `1` | Least significant bit alone |
| Half scale | `high >> 1` | Largest positive value under a signed reading |
| Gray edge | `high ^ (high >> 1)` | Adjacent-code transition |
| Alternating | `0x5555...`, `0xAAAA...` | Tiled nibble patterns, masked to `high` (`_alt_pattern`) |
| Hinted | `explicit_corners` | Protocol-specific values declared by the DUT package |

`CONTROL` and `RESET` fields, and any field where `high <= low`, reduce to
`{low, high}` plus hints. Duplicates are removed and the result sorted, so a
16-bit data field yields seven distinct corners and an 8-bit field yields
seven as well (the alternating patterns collapse differently per width).

Worked example, `data_in` of the `fir` DUT, `low=0`, `high=65535`:

    [0, 1, 21845, 32767, 32768, 43690, 65535]
     |  |    |      |      |      |      |
     |  |    |      |      |      |      +-- maximum
     |  |    |      |      |      +--------- 0xAAAA alternating
     |  |    |      |      +---------------- 0x8000, most negative signed
     |  |    |      +----------------------- 0x7FFF, most positive signed
     |  |    +------------------------------ 0x5555 alternating
     |  +----------------------------------- walking one
     +-------------------------------------- minimum

## A.5 Mandatory values

A DUT package may declare `MANDATORY_VALUES` in its `model.py`: field values
that any LLM-generated stimulus is *required* to contain. `StimulusValidator`
(`verif/core/generator.py:42-120`) rejects a generated sequence when

* the transaction count differs from the DUT's `num_transactions`, or
* any field value falls outside `[low, high]`, or
* a declared mandatory value is absent from the sequence.

A rejected sequence is replaced by a locally generated one, and the
substitution is counted as a `local_backfill` in `metrics.json:llm_validity`,
so the fraction of LLM output that was actually usable is measurable rather
than assumed. Mandatory values are declared for the corner cases the
coverage plan is written in terms of - for `fir` these are `0x0000`,
`0x7FFF` and `0x8000`, the zero sample and the two extremes of the signed
16-bit range.

---

## A.6 Instantiated schemas

Bounds are inclusive and stated as raw wire values: the RTL reinterprets
several of these ports as signed, but the cocotb driver samples
`std_logic_vector` as unsigned, so the stimulus and the response are both
raw bit patterns.

### A.6.1 `fifo` - toplevel `fifo_overflow`, n = 80

| Field | Kind | Range | Mutable | Corners |
|---|---|---|---|---|
| `syn_reset` | RESET | 0..1 | No | 0, 1 |
| `write` | CONTROL | 0..1 | Yes | 0, 1 |
| `read` | CONTROL | 0..1 | Yes | 0, 1 |
| `data_write` | DATA | 0..65535 | Yes | 0, 1, 255, 21845, 32767, 32768, 43690, 65280, 65535 |

Mandatory values: `data_write` must include 0 and 255.

### A.6.2 `fir` - toplevel `fir_taploss`, n = 48

| Field | Kind | Range | Mutable | Corners |
|---|---|---|---|---|
| `reset` | RESET | 0..1 | No | 0, 1 |
| `data_in` | DATA | 0..65535 | Yes | 0, 1, 21845, 32767, 32768, 43690, 65535 |

Mandatory values: `data_in` must include 0, 32767 and 32768.

**Note.** `fir` declares no `CONTROL` field. This is the only schema of the
five with that property, and it has a direct consequence for seeding -
see A.7.

### A.6.3 `gaussian_filter` - toplevel `g_filter_cgat`, n = 50

| Field | Kind | Range | Mutable | Corners |
|---|---|---|---|---|
| `rst` | RESET | 0..1 | No | 0, 1 |
| `valid_in` | CONTROL | 0..1 | Yes | 0, 1 |
| `pixel_in` | DATA | 0..255 | Yes | 0, 1, 85, 127, 128, 170, 255 |

Mandatory values: `pixel_in` must include 0 and 255.

### A.6.4 `fifo_uart` - toplevel `f_uart_wfsm`, n = 64

| Field | Kind | Range | Mutable | Corners |
|---|---|---|---|---|
| `rst` | RESET | 0..1 | No | 0, 1 |
| `write` | CONTROL | 0..1 | Yes | 0, 1 |
| `data_write` | DATA | 0..255 | Yes | 0, 1, 85, 127, 128, 170, 255 |

Mandatory values: `data_write` must include 0 and 255.

### A.6.5 `spI_fsm` - toplevel `SPC_FSM_stuck`, n = 50

| Field | Kind | Range | Mutable | Corners |
|---|---|---|---|---|
| `rst` | RESET | 0..1 | No | 0, 1 |
| `req` | CONTROL | 0..1 | Yes | 0, 1 |
| `ready` | CONTROL | 0..1 | Yes | 0, 1 |
| `data_in` | DATA | 0..255 | Yes | 0, 1, 85, 127, 128, 170, 255 |

Mandatory values: `data_in` must include 0 and 255.

---

## A.7 Generation paths

Three paths produce stimuli, all constrained by the same schema.

### Random (`ga.random_stimulus`, `verif/core/ga.py:43-95`)

Per field, per cycle: a `DATA` field takes a value drawn from `corners()`
with probability 0.5 and a uniform draw from `[low, high]` otherwise;
`CONTROL` and `RESET` fields take a uniform draw over their range. The reset
convention is then applied. Corner emphasis is therefore built into the
"random" baseline - it is not naive uniform sampling.

### Pattern (`ga.pattern_stimulus`, `verif/core/ga.py:566-635`)

A deterministic structural stimulus selected by `variant % 5`:

| Mode | Control-field behaviour |
|---|---|
| 0 | All control fields held high for every cycle after 0 |
| 1 | One control field raised per cycle, round-robin |
| 2 | All control fields high on even cycles |
| 3 | All control fields high for the first half of the sequence |
| 4 | All control fields randomised |

Data fields are independent of the mode: each cycles through its corner list
as `corners[(cycle + field_index) % len(corners)]`.

**All five branches are nested inside `if cycle > 0 and controls:`.** A
schema with no `CONTROL` field never enters them, so the mode selector has
no effect and the random generator is never consulted. For `fir` this makes
every pattern-seeded stimulus in a population identical and invariant across
random seeds. This is the reason the `--seed-mode` flag exists; see
`docs/experiment_configurations.md`.

### LLM (`core/generator.py`)

`LLMStimulusGenerator` prompts a model through `pydantic_ai`, constrained to
the DUT's declared field schema, with the target bins selected by
`BinSelector` from the coverage still outstanding. Output passes through
`StimulusValidator` (A.5); anything rejected is replaced by a local pattern
stimulus and counted as a backfill.

---

## A.8 Schema-preserving operators

Every operator produces a schema-valid stimulus by construction, so no
repair pass is needed:

| Operator | Effect | Location |
|---|---|---|
| `crossover` | Single-point splice: `a[:point] + b[point:]`, cut index drawn uniformly | `ga.py:148-155` |
| `mutate` | Per-field, per-cycle perturbation with probability `mutation_rate`; immutable fields skipped | `ga.py` |
| `havoc_mutate` | *k* stacked random operators, *k* drawn from a geometric distribution over `1..afl_max_k` with weights `0.5^i` | `ga.py:516-545` |
| `normalize` | Clamps every field into range, renumbers cycles, reapplies the reset convention | `ga.py:98-125` |

Because crossover splices at a transaction boundary and both parents have
the same length *n*, offspring length is invariant - which is what keeps the
per-arm stimulus budget exactly equal.

## A.9 Diversity metric

`hamming(schema, a, b)` (`ga.py:648-670`) is the fraction of cycles in which
two stimuli differ. It compares `schema.control_fields` when the schema has
any, and all fields otherwise. `population_avg_diversity` (`ga.py:697-720`)
averages this over all unordered pairs in a population, giving the value
recorded per generation as `metrics.json:diversity_per_generation`.

**Caveat for cross-DUT comparison.** Because the metric restricts itself to
control fields where they exist, two `fifo` stimuli with identical
`write`/`read` sequences but entirely different `data_write` payloads score
0.0 diversity, whereas for `fir` - which has no control fields - the metric
falls back to all fields and does account for the payload. Diversity values
are therefore comparable between arms on the same DUT, but not between DUTs.

---

## A.10 Random and LLM generation compared

Both paths emit stimuli against the same schema of A.6, and both are
filtered by the same range and length rules. They differ in what decides
each value.

| | Random (`ga.random_stimulus`) | LLM (`LLMStimulusGenerator`) |
|---|---|---|
| Decides each value | Pseudo-random draw (MT19937) | Language model, prompted |
| Knows the coverage plan | No | Yes - bin descriptions are in the prompt |
| Knows which bins are unhit | No | Yes - `BinSelector` chooses the targets |
| Knows design parameters | No | Yes, when the DUT declares constants |
| Corner emphasis | 50% of `DATA` draws come from `corners()` | Requested in prose; enforced by mandatory values |
| Cost per population | Negligible | One API request, billed in tokens |
| Reproducible from a seed | Yes, exactly | No - sampling is nondeterministic |
| Failure mode | None; always schema-valid | Rejected output replaced by a local pattern stimulus |

Per-field rule for the random path (`ga.random_transaction`,
`verif/core/ga.py:43-75`):

    DATA field     ->  50%: rng.choice(field.corners())
                       50%: rng.randint(field.low, field.high)
    CONTROL/RESET  ->  rng.randint(field.low, field.high)
    then apply_reset_convention(txn, cycle)

The random baseline is therefore *corner-aware*, not naive uniform
sampling. This matters when interpreting results: the control arm is
already biased toward boundary values, so an LLM arm that merely reaches
corners is not doing anything the baseline cannot.

---

## A.11 The LLM prompt

Two prompts are sent per request. The **system prompt** describes the DUT
and never changes within a run; the **user prompt** carries the batch size
and the bins currently being chased, and changes every generation.

### What the system prompt says, in plain words

1. **Which DUT this is** - its name.
2. **What can be driven** - every input field, its kind, and its legal
   range.
3. **What the design's parameters are** - only when the DUT declares
   constants, so bins written as "count == DEPTH" name a number the model
   can actually count to. Of the five DUTs only `fifo` declares any
   (`DEPTH = 32`, `WIDTH = 16`).
4. **What counts as success** - every coverage bin, with its plain-English
   description taken from `BIN_DESCRIPTIONS` in the DUT's `coverage.py`.
5. **The hard rules** - return exactly *n* transactions numbered 0..*n*-1,
   assert reset at cycle 0, include the mandatory values, and never exceed
   a field's range.
6. **The style guidance** - mix active and idle cycles, include boundary
   values and back-to-back activity, return structured data only.
7. **A burst hint** - added only for DUTs with constants: reaching a
   counter threshold costs one transaction per step, so spend a contiguous
   run of transactions on it rather than alternating. Without this the
   generic "include idle behaviour" instruction pulls against depth-style
   bins.

### What the user prompt says

How many stimuli to generate, how many transactions each must contain, and
which bins to aim at this time. The target list comes from `BinSelector`,
which rotates across the bins still uncovered, so successive generations
chase different targets rather than re-requesting the whole plan.

### Verbatim example - `fifo_uart`

System prompt as actually generated:

```text
DUT: fifo_uart

Input fields:
- rst: reset, range 0..1
- write: control, range 0..1
- data_write: data, range 0..255

Coverage bins:
- C1: write while FIFO empty
- C2: write while FIFO full (overflow attempt, must be blocked)
- C3: FIFO observed full
- C4: FIFO observed empty (after activity)
- C5: FIFO partially filled (neither empty nor full)
- C6: back-to-back write into a non-empty FIFO
- C7: write data 0x00
- C8: write data 0xFF
- C9: reset asserted while FIFO not empty (mid-stream flush)
- C10: idle cycle (no write) while FIFO holds data

Return exactly 64 transactions.
Cycles must be 0..63.
- rst=1 at cycle 0
- data_write must include: 0, 255
- Never exceed field ranges.
- Include active and idle behavior.
- Include boundary and back-to-back activity.
- Return structured data only.
```

User prompt for one generation targeting three outstanding bins:

```text
Generate 5 diverse stimuli. Each stimulus must contain 64 transactions.
Target coverage bins: C2, C6, C9
```

### Why the prompt is built this way

The model is never shown the RTL, the golden model, or any previously
generated stimulus. It receives only the interface, the coverage
vocabulary, and the current targets. Two consequences follow, and both
belong in the evaluation:

* The comparison against the local baselines stays fair - no arm is given
  the reference implementation.
* Any coverage the LLM reaches is attributable to reasoning about the bin
  descriptions, not to having seen the design. This makes the quality of
  `BIN_DESCRIPTIONS` a variable in its own right: a DUT with terse bin
  descriptions gives the model less to work with, independent of the
  model's ability.

### Output handling

The response is parsed into transactions, passed through `ga.normalize`
(clamping, cycle renumbering, reset convention), then through
`StimulusValidator` (A.5). Accepted stimuli are tagged with provenance
`{"operation": "llm", "model": <model name>}`; rejected ones are replaced
by a local pattern stimulus and counted in
`metrics.json:llm_validity.local_backfills`. The accepted fraction is
reported as `valid_fraction`, which is the measure of how much of the paid
output was actually usable.
