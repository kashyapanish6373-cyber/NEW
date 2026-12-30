# Experiments

Each experiment changes one mechanism and fixes the rest. Cases and labels were written before any real-model run. `experiments/cases/` holds the inputs, `experiments/labels/` holds the scoring labels, and `experiments/score.py` recomputes every number from the raw records.

This file holds the plan. **Results, including what was not finished, are in [findings.md](findings.md).** The hypotheses were written before the runs and have not been changed to fit them.

| Group | Changes | Fixed | Cases | Hypothesis |
|---|---|---|---|---|
| `bench` | Baseline or proposed system | Model, data, call limits | C01 to C12, plus three more trials of C10 and C12 for each system: 36 runs | The proposed system passes more checks after faults and corrections, and little changes on simple cases |
| `t1` | How the work is organised | Tools, model, checks, 20 calls | Four requests: simple, brief, unfamiliar, open-ended | `adaptive` matches `solo` on quality with fewer model calls. `relay` and `fanout` do worse when a later step depends on an earlier result |
| `t2` | Context strategy | Model, history, questions | Early and late in the matter, two trials each | `recent` loses old facts, `rolling` loses limits, `full` costs the most tokens |
| `t2`, second configuration | Planned: a second model. Run: the same model with high thinking | `ledger` memory | Same | A smaller model answers from a good context almost as well (**not tested**) |
| `t2`, lifecycle | Restart, correction, deletion, saved lesson | Everything else | Same, plus one new request | Unrelated facts do not change, and a deleted fact does not return |
| `t3` | Investigation strategy | Model, 20 calls, verification | R01 and R02. R03 for evolving context | `chairs` finds more limiting evidence, at a higher cost than `single` |
| `t3`, profile | `plain` or `metadata` search | `chairs` | R01 and R02 | `plain` is better for legal points |
| `t4` | Reactive, proactive, adaptive | Events, faults, model | The supplied story, and our crash before saving | `adaptive` finds what `proactive` finds with fewer model calls |
| `prompts` | Static, manual and automatic instructions | System, model, answer check off | Two frozen stress cases, two trials each | Tuned rules beat static ones on development cases, and part of the gain survives on frozen cases |
| `evaluators` | The evaluator | The same frozen traces | Successful, failed and deceptively successful runs | `outcome` misses faults hidden behind a right answer |
| `ablation` | Claim check off | `chairs` | R01 and R02 | Unsupported claims rise |
| `budget` | 7 model calls, not 20 | Approach | The brief, and R01 | Quality drops, but the run still finishes and says what is missing |

## What differed from the plan

| Plan | What happened |
|---|---|
| One main model | The benchmark used `gemini-3.5-flash-lite`. Its daily limit was then used up, so Tasks 1 to 5 used `gemini-3.1-flash-lite`. The two are kept in separate folders |
| Two trials for `t2` | Two trials of the questions. The memory they read was written once, and once more after the fixes |
| Each `t4` story in one go | `proactive` and `adaptive` were stopped by the daily limit and finished the next day from their saved workspaces |
| New traces for the evaluators | The traces come from the finished benchmark runs, which saved calls |
| One code version for the benchmark rerun | The last 11 of the 36 reruns used slightly later code than the first 25 |
| An independent judge of legal claims | The same model with high thinking |

## Outcome of each hypothesis

| Group | Outcome |
|---|---|
| `bench` | Not supported: two runs ahead on the first pass, one run behind on the rerun |
| `t1` | Partly: `adaptive` used fewer calls than `solo` and passed one more request. The fixed plans failed where a step depended on another |
| `t2` | Mixed: `recent` lost facts, `rolling` lost limits and `full` cost the most. `ledger` was worst until it was fixed |
| `t2`, lifecycle | Supported for unrelated facts. The deleted fact stayed answerable in one case of two, from a second record |
| `t3` | Not supported: equal coverage at a higher cost |
| `t3`, profile | Not supported: equal coverage |
| `t4` | Not supported: `adaptive` found less than `proactive` |
| `evaluators` | Supported for `outcome`: it caught none of five planted faults. `layered` had the most right verdicts, by one |
| `ablation` | Not supported: unsupported claims did not rise |
| `budget` | Not supported: quality did not drop in these two runs |
| `prompts` | Not supported: tuning found no better instructions, and the manual ones did not beat the static ones |

## Deeper investigations

Two questions from different tasks were planned. The first is written up in findings.md. The second was run too, but the failure of `ledger` in Task 2 turned out to be more instructive, so that is written up as the second investigation and recovery is reported more briefly:

1. **Does checking claims separately earn its cost? (Task 3)** Compare `t3` `chairs` with `ablation`, together with the claim checker's own errors on nine labelled claims.
2. **Does recovery depend on where the failure happens? (Task 4)** The supplied story loses the reply *after* saving. `CRASH-BEFORE-SAVE` is our own case and fails *before* saving. The right behaviour is opposite: do not write again, and write once.

## When running more

1. Read `results/results.csv` and open at least one raw record for each surprising number.
2. Record the failures too. A stronger baseline or a negative result is a valid finding.
3. Change one design decision because of a finding, or say why it stays.
4. If you fix something and run it again, use `--rerun 1`. The original stays, and the new rows are labelled `rerun`.
5. Do not tune on `stress.json`. Its checksum is in `FROZEN.txt`, and the runner stops if the file changes.

## Limits of the design

- Samples are small, often one or two runs per cell. Report counts with every percentage and do not claim significance.
- Fact coverage is scored by patterns, so a correct answer in unexpected words can be marked wrong. Read the answers.
- The five hidden faults given to the evaluators were planted by us. They show what each evaluator can catch, not how common such faults are.
- `reference_evidence.json` is not exhaustive. A finding outside it is not necessarily wrong.
