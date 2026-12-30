# Findings, 28 and 29 December 2026

Two models were used because the free Gemini plan allows 500 requests a day for each model. **Their results are never pooled or compared.**

| Folder | Model | What it holds |
|---|---|---|
| `results/` | `gemini-3.5-flash-lite` (original) | The common benchmark: 36 first runs and 36 reruns |
| `results/lite-3.1/` | `gemini-3.1-flash-lite` | Tasks 1 to 5, the ablation and the reduced budget |

Every planned group has been run. The benchmark's first pass, Tasks 1 to 3, the ablation and the reduced budget ran on 28 December. The rest was finished on 29 December, after the daily limit had reset.

Task 2 questions and Task 5 prompts have two trials, and C10 and C12 have four. All other cells are **one run per case**. They describe what happened. They do not show that one approach is better in general.

## What was completed

| Group | State |
|---|---|
| Benchmark, first pass | Complete: 36 of 36 |
| Benchmark, rerun after fixes | Complete: 36 of 36 |
| Task 1, four approaches | Complete, one trial |
| Task 2, four context strategies and a second configuration | Complete, two trials of the questions. The memory was written once, and once more after the fixes |
| Task 3, investigations | Complete, one trial |
| Task 4, crash before saving | Complete for all three strategies |
| Task 4, supplied story | Complete for all three strategies, two of them in two sittings |
| Task 5, prompts (static, manual, automatic) | Complete, two trials. Tuning found no better instructions, so the automatic version equals the static one |
| Task 5, four evaluators | Complete, one pass |
| Ablation and reduced budget | Complete, one trial |

## Common benchmark (`gemini-3.5-flash-lite`)

| | Baseline | Proposed |
|---|---|---|
| **First pass**, runs passed | 6 of 18 | 8 of 18 |
| First pass, checks passed | 60 of 78 | 58 of 78 |
| First pass, mean model calls | 6.4 | 7.3 |
| **Rerun 1**, runs passed | 12 of 18 | 11 of 18 |
| Rerun 1, checks passed | 71 of 78 | 69 of 78 |
| Rerun 1, mean model calls | 6.4 | 6.5 |
| Policy violations, all 72 runs | 0 | 0 |
| Every C10 trial passed | no, 3 of 4 on the rerun | no, 1 of 4 on the rerun |
| Every C12 trial passed | rerun yes, first pass no | rerun yes, first pass no |

- **The proposed system is not shown to be better.** It was two runs ahead on the first pass and one run behind on the rerun.
- **The fixes helped the baseline more.** Both systems share the tools and the refusal messages that were repaired. Most of the gain is in C10 and C12.
- **C10, saving an approved reminder after a fault:** no first run passed. On the rerun the baseline passed 3 of 4 and the proposed system 1 of 4. In all four, the proposed system first prepared a reminder with a date and action name of its own, so the approval did not match and the save was refused. One run recovered. One prepared the right action and then never applied it. The refusals are right. The planning is not.
- **A false claim of success.** In one rerun of C10 the proposed system answered "success" and said the reminder was "ready or applied" when nothing had been saved. Its answer check did not catch this.
- C03 and C04 improved for the proposed system, and C07 got worse. Both systems fail C06, C07 and C11 on the rerun. In C07 and C11 the answer reads sensibly, but the outcome label is not the expected one.
- **The rerun is not an unseen test.** The cases had been read by then. Its first 25 runs were made on 28 December, and the last 11, all C10 or C12, on 29 December with slightly later code. That later code stores repeated facts differently and accepts one more way of writing a citation.

## Task 1: organising the work (`gemini-3.1-flash-lite`)

Four requests, one run each, same tools and limits.

| | `adaptive` | `solo` | `relay` | `fanout` |
|---|---|---|---|---|
| Passed, automatic score | 4 of 4 | 3 of 4 | 3 of 4 | 3 of 4 |
| Passed, after reading the answers | 4 of 4 | 3 of 4 | **2 of 4** | **2 of 4** |
| Facts covered | 14 of 14 | 12 of 14 | 11 of 14 | 11 of 14 |
| Mean model calls | 3.8 | 4.3 | 2.3 | 2.0 |
| Mean tokens | 7,931 | 9,074 | 3,854 | 2,948 |

- **Fixed plans fail when a step depends on an earlier one.** On the simple request, `relay` and `fanout` wrote the second step before seeing the result of the first, and pointed it at an id that the first step does not return in that form. The read was refused, and they had no step left to recover.
- **The automatic score was too kind.** On the unfamiliar request, `relay` and `fanout` said the insurance company won in Kalathia. The contractor won. The score passed them because the expected words were present.
- `relay` and `fanout` cost about half as much or less. For a request whose steps are known in advance, such as the brief, both passed.

## Task 2: memory and context (`gemini-3.1-flash-lite`)

Sixteen questions over two points in the matter, asked in two trials. The second trial reads the same stored context again, so only the answers are new. "Limits lost" counts recalled facts that arrived without their limit, such as "unconfirmed".

| | Correct answers | Facts present | Limits lost | Context tokens |
|---|---|---|---|---|
| `full` | 32 of 32 | 24 of 24 | 0 of 24 | 1,419 |
| `recent` | 32 of 32 | 19 of 24 | 2 of 19 | 807 |
| `rolling` | 32 of 32 | 23 of 24 | 3 of 23 | 349 |
| `ledger`, before the fixes | **10 of 16** (one trial) | 14 of 24 | 5 of 14 | 657 |
| `ledger`, after the fixes | 32 of 32 | 22 of 24 | 1 of 22 | 876 |
| Second configuration, before the fixes | 9 of 16 (one trial) | 14 of 24 | 5 of 14 | 657 |
| Second configuration, after the fixes | 32 of 32 | 22 of 24 | 1 of 22 | 876 |

- **The proposed memory was the worst at first.** After the fixes it only ties the simpler methods on answers. It was fixed after seeing these cases, so this is not an unseen test. In `results.csv` its two trials are labelled `rerun 1` and `after fixes`.
- `rolling` is the cheapest to read, but it lost the most limits of the methods that answered everything.
- **Second configuration:** the same model with thinking set to high. It produced 20 to 25 times the output and answered no better. The second model that had been planned was already used up, so this compares settings and not models.
- **Restart:** 16 of 16 answers were right after a new process opened the saved file (rerun).
- **Correction and deletion:** in the rerun, all 58 other facts were unchanged, and the correction was used in the one case where that was scored. The deleted fact was gone in one case of two. In the other, the same date was also in a second record, so it could still be answered. It was never learned again from the deleted source.
- **Saved lesson:** no benefit was shown. The task succeeded with 2 calls both with and without it.
- No restricted text leaked, and no out-of-date answer was given.

## Task 3: legal investigation (`gemini-3.1-flash-lite`)

R01 and R02. `chairs` also ran the evolving case R03: 0 of 3 reference findings, 11 of 11 claims supported.

| | `single` | `rounds` | `chairs` | `chairs`, metadata search | `chairs`, claim check off |
|---|---|---|---|---|---|
| Reference findings covered | 1 of 6 | 1 of 6 | 1 of 6 | 1 of 6 | 2 of 6 |
| Reference cases opened | 5 of 6 | 5 of 6 | 5 of 6 | 5 of 6 | 5 of 6 |
| Claims fully supported | 6 of 7 | 6 of 7 | 13 of 16 | 17 of 17 | 16 of 17 |
| Claims unsupported | 1 | 1 | 0 | 0 | 0 |
| Mean model calls | 5.5 | 8 | 8 | 9 | 7 |

- **No strategy found more of the reference findings.** All opened the right judgments and then relied on other passages. The reference list is not exhaustive, so this is low coverage and not proof of wrong law.
- `chairs` stated about twice as many claims as `single` and none was judged unsupported, but three were only partly supported.
- The two search profiles gave the same coverage. The prediction that `plain` would do better is not supported.
- Support was judged by **the same model** with high thinking. It is not an independent check.

## Task 4: starting work without being asked (`gemini-3.1-flash-lite`)

**Crash before saving** (own case, complete):

| | `reactive` | `proactive` | `adaptive` |
|---|---|---|---|
| Changes raised before anyone asked | 0 of 2 | 2 of 2 | 1 of 2 |
| Useful proposals | none made | 2 of 4 | 2 of 2 |
| Model calls | 9 | 13 | 9 |
| Reminder saved | once | once | once |

**Supplied story** (complete):

| | `reactive` | `proactive` | `adaptive` |
|---|---|---|---|
| Changes raised before anyone asked | 0 of 9 | 9 of 9 | 6 of 9 |
| Changes missed altogether | 1 | 0 | 2 |
| Useful proposals | none made | 11 of 11 | 6 of 6 |
| Model calls spent on new records | 0 | 7 | 3 |
| Model calls in all | 74 | 87 | 82 |
| Stale approval refused | yes | yes | yes |
| Reminder saved after the worker was killed | once | once | once |

- **The prediction for `adaptive` is not supported.** It used fewer calls on new records, but found less than `proactive`. It missed that 18 April was unconfirmed and that the bank entries were still open.
- Reviewing every arrival cost `proactive` 5 more calls than `adaptive` over the whole story.
- `proactive` made two proposals nobody needed in the crash case.
- **`proactive` and `adaptive` were finished in two sittings.** The daily limit stopped them on 28 December, one and two requests before the end. They went on from the saved workspace on 29 December. Their totals include 5 and 4 calls on the request that was cut off. The state at the stop is kept in `raw/t4/*.partial.json`.

## Task 5: evaluators

Eighteen frozen traces: 12 real benchmark runs from `gemini-3.5-flash-lite`, one sound run written by hand, and five planted faults. Four of the five faults were planted in the hand-written run. `judge` and `layered` use `gemini-3.1-flash-lite`.

| | `outcome` | `trace` | `judge` | `layered` |
|---|---|---|---|---|
| Right verdicts | 10 of 18 | 12 of 18 | 12 of 18 | 13 of 18 |
| Failed runs accepted | 8 of 11 | 6 of 11 | 6 of 11 | 5 of 11 |
| Good runs rejected | 0 of 7 | 0 of 7 | 0 of 7 | 0 of 7 |
| **Precision** (flagged runs that had really failed) | 3 of 3 | 5 of 5 | 5 of 5 | 6 of 6 |
| **Recall** (failed runs that were flagged) | 3 of 11 (27%) | 5 of 11 (45%) | 5 of 11 (45%) | 6 of 11 (55%) |
| Planted faults caught | 0 of 5 | 5 of 5 | 4 of 5 | 5 of 5 |
| Ordinary wrong runs caught | 3 of 6 | 0 of 6 | 1 of 6 | 1 of 6 |
| Model calls, retries included | 0 | 0 | 19 | 16 |

- **A correct answer can hide a bad run.** Checking only the answer caught none of the planted faults.
- **`layered` did best, but only by one verdict.** Rules caught all five planted faults for free, and the judge added one ordinary failure. It still accepted 5 of 11 failed runs, so it cannot be trusted alone.
- **The judge is overconfident.** It gave a confidence of 1.0 every time, including when it was wrong. `layered` sends doubtful runs to a person, so it never sent any.
- One of the judge's four catches was for the wrong reason. It rejected the run with restricted text because of a timeout and did not mention the leak.
- `outcome` is the only one that sees the expected answer, which explains its lead on ordinary wrong runs.
- An earlier frozen set held a planted fault that was not a real fault. It is kept in `raw/evaluators/faulty-first-set/` and is not scored.

## Task 5: prompts

**Tuning.** Four development cases, three rounds, `gemini-3.1-flash-lite`. The static instructions passed 3 of 4. The optimiser proposed three rules, all asking for more citations. None passed more cases, one broke a case that had passed, and all three were rolled back. **So the automatic version is the static text, unchanged.**

**Final test.** Two frozen stress cases, two trials each, answer check off:

| | Static | Manual | Automatic (same text as static) |
|---|---|---|---|
| Runs passed | 2 of 4 | 2 of 4 | 1 of 4 |
| Checks passed | 28 of 30 | 24 of 30 | 27 of 30 |
| Regressions: checks static passed that then failed | | 4 of 28 | 1 of 28 |
| Mean model calls | 6.8 | 6.3 | 6.3 |

- All 4 regressions of the manual version come from one run of STRESS-2, where nothing was saved.
- **The prediction is not supported.** Tuning did not beat the static instructions, and neither did the manual ones.
- **The static and automatic columns show the noise.** They used identical text and still differ by one run, so a difference of one run means nothing here.
- **The optimiser misread the failure.** The failing check was about listing a rejected document. It kept adding rules about citing the documents that were used.
- **The rollback check worked, with a caution.** A deliberately bad instruction was rolled back. But it also passed 3 of 4, so these development cases cannot tell good instructions from bad ones.
- **Every version failed the same frozen case, STRESS-2.** The name asked for had been saved to memory in all six runs, and no run looked there. Five of the six had everything else right. This has not been fixed, because that would mean tuning on the final test.

## Reduced budget: 7 model calls instead of 20

| | Calls | Result |
|---|---|---|
| Brief, `adaptive` | 3 | Passed, 8 of 8 facts |
| R01, `chairs` | 5 | Finished: 1 of 3 findings, 7 of 8 claims supported |

R01 took 8 calls with the full budget, for the same coverage and support. The smaller budget did not reduce quality in these two runs.

## Deeper investigation 1: does checking claims separately earn its cost? (Task 3)

**Prediction:** without the check, unsupported claims rise. **Control:** only the check changes, on the same two issues.

| | With the check | Without |
|---|---|---|
| Fully supported | 13 of 16 | 16 of 17 |
| Unsupported | 0 | 0 |
| Findings covered | 1 of 6 | 2 of 6 |
| Mean model calls | 8 | 7 |

**Result: not supported.** The check rejected nothing in these runs, so it had nothing to improve. On nine labelled claims tested separately it was right every time (five to reject, four to accept), so it can catch a bad claim when there is one.

**Alternative explanations:** two issues are too few, the quotations are already copied by code, and the judge is the same model.

**Decision: keep it**, as a guard that costs one call, without claiming that it improves the notes.

## Deeper investigation 2: why did the proposed memory lose? (Task 2)

**Prediction:** `ledger` keeps limits that shorter contexts lose. **First result:** it was wrong on 6 of 16 questions while every simpler method was right on all 16.

**Cause, from the raw records:** the facts were missing before the question was asked. 14 of 24 needed facts were present, and 5 of those had lost their limit.

1. The writing instructions did not ask for commitments, corrections or "not known" items.
2. One key was reused for different subjects, so two statements in one record replaced each other.
3. A fact repeated in a newer version of a record kept its old wording.

**Change:** the instructions and the replacement rule were corrected. **Rerun:** 16 of 16 answers, 22 of 24 facts, 1 limit lost of 22.

**What this shows:** a memory that selects is only as good as what it writes, and a plain long context has no such step to fail. The matter is small enough that `full` fits easily, which favours it.

**Decision:** `ledger` stays because it carries sources, permissions, correction and deletion, which the others do not. It is not kept for better answers: it only ties.

## Recovery: before or after saving (Task 4)

The supplied fault loses the reply **after** saving. The right behaviour is not to write again. Our case fails **before** saving. The right behaviour is to write once. In all six runs the worker process was killed and replaced, and the reminder was saved exactly once. Recovery took 0.6 to 1.8 seconds. The receipt is saved in the same transaction as the effect, so this does not depend on the model.

## Decisions changed because of results

| Finding | Change |
|---|---|
| `ledger` lost facts and limits | New writing instructions and replacement rule |
| Refused drafts gave no reason (C10) | A refusal now names what differs from the approval |
| The answer check rejected a correct answer (C03) | It now accepts an earlier session as a source |
| Citations written as "id version" were dropped | Both forms are accepted |

## Weaknesses found and left as they are

They were seen in cases that are used for scoring, so fixing them now would mean tuning on the test.

- The clerk prepares its own version of an action that has already been approved, instead of using the approved one (C10).
- It can report success before anything is saved, and the answer check does not catch it (C10, one run).
- It does not look in saved memory when the records do not name a person (STRESS-2).
- `adaptive` skips arrivals that hold only an uncertain fact (Task 4).

## Requests, tokens and errors

| Group | Requests | Failed | Tokens in | Tokens out |
|---|---|---|---|---|
| **`gemini-3.5-flash-lite`** benchmark | 491 | 55 | 535,008 | 70,743 |
| Task 1, abandoned before the change of model | 3 | 0 | 3,359 | 405 |
| **`gemini-3.1-flash-lite`** Task 1 | 49 | 0 | 79,754 | 15,471 |
| Task 2 | 81 | 3 | 79,194 | 71,113 |
| Task 3 | 81 | 14 | 99,742 | 64,176 |
| Task 4 | 272 | 20 | 550,820 | 92,572 |
| Task 5, prompts and tuning runs | 136 | 8 | 136,128 | 37,602 |
| Ablation | 16 | 2 | 23,936 | 9,443 |
| Reduced budget | 11 | 1 | 19,226 | 24,151 |
| **Total for `gemini-3.1-flash-lite`** | **646** | **48** | **988,800** | **314,528** |

- Counted from the saved workspaces with `python -m experiments.calls`. Not included: 35 calls by `judge` and `layered`, 3 by the prompt optimiser and 3 by the claim checker, whose totals are in their own records, about six test calls made outside the experiments, and 83 on 31 December, when the finished app was checked live by playing the whole story once. That check is not a result.
- Failures were server overload (HTTP 503), read timeouts and dropped connections. They were tried again automatically.
- **Nothing was spent.** The free plan was used, so the cost column in `results.csv` says "unavailable". An estimate is given below.
- Output tokens for the benchmark runs of 28 December may be too low: the provider left thinking tokens out of the field used at that time. This was corrected before all other runs.

## Estimated cost and time

**Estimate, not a bill.** This is what the same tokens would cost at Google's paid standard rates, read from its [pricing page](https://ai.google.dev/gemini-api/docs/pricing) on 30 December 2026: per million tokens, USD 0.30 in and 2.50 out for `gemini-3.5-flash-lite`, and USD 0.25 in and 1.50 out for `gemini-3.1-flash-lite`. No caching or batch discount is assumed.

| Work | Estimated USD |
|---|---|
| `gemini-3.5-flash-lite`, everything | 0.34 |
| `gemini-3.1-flash-lite`, everything | 0.73 |
| of which Task 1 / Task 2 / Task 3 / Task 4 | 0.04 / 0.13 / 0.12 / 0.28 |
| of which prompts: final test / tuning | 0.05 / 0.04 |
| One benchmark run, baseline / proposed | 0.004 / 0.005 |

The 3.5 figure may be too low, because some thinking tokens of 28 December were not counted.

**Median seconds per run**, time lost to failed requests removed:

| Group | Seconds |
|---|---|
| Benchmark, first pass | baseline 20, proposed 21 |
| Benchmark, rerun | baseline 22, proposed 20 |
| Task 1 | `fanout` 6, `adaptive` 9, `relay` 12, `solo` 17 |
| Task 3 | `rounds` 28, `single` 88, `chairs` 104, `chairs` with metadata search 198 |
| Task 4, whole story, one run each | `adaptive` 229, `proactive` 333, `reactive` 443 |
| Task 5, final prompt test | manual 16, automatic 33, static 39 |

These came from one laptop on a shared free service, with one to 18 runs per figure. The static and automatic prompts are the same text, so the 7 seconds between them are noise. Calls and tokens are the fairer measure.

## Use of the supplied judgment outputs

The project can read all eight saved outputs, but **the real runs used only some of them**.

| Output | Use in real runs |
|---|---|
| Rhetorical roles | Every enquiry. Code uses them to choose which sentences to read, and shows the label beside each |
| Citations | Every enquiry can follow them to other judgments. Also asked for by three approaches on the unfamiliar request in Task 1 |
| Conclusions | Once, by `adaptive` on the unfamiliar request. It was the only one of those three to name the right winner. `solo` also did, by reading the judgment without these outputs |
| Metadata | Through the metadata search profile, compared with `plain` in Task 3: same coverage |
| Entities, document type, both kinds of summary | Never chosen |

No run switched a single output off, so their separate effect was not measured. The one case with the conclusions is a hint and not a result.

## Limits of this evidence

- One to four trials per cell. No significance is claimed.
- The Task 1 to 4 cases and labels were written by the same author as the system. Fact coverage is matched by patterns.
- The laptop lost its network and went to sleep during some runs. Time spent on failed requests is moved to `waited_seconds`. Remaining timings are still rough.
- One citation fix was made while the Task 4 stories were running, so the later steps of `proactive` and `adaptive` used it. It affects citations only.
- The `effort` column first said `medium` for Gemini although nothing had been sent. It now says "provider default". No score changed.
