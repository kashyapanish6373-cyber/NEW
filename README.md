# Munshi, a clerk for a legal matter

Munshi keeps one legal file in order. It reads the records, remembers sourced facts, researches a point in 230 supplied judgments, notices changes, and prepares actions for a person to approve. The web app, the story replay and the benchmark adapter all run the same code.

**The rule behind the design:** the model proposes, code disposes. A model never supplies a quotation, an offset, a permission or a claim that something was saved. Code does, and code checks the answer before anyone sees it.

> **Status, 29 December 2026.** The app, the tests and every planned experiment are finished. The benchmark ran on `gemini-3.5-flash-lite` (36 first runs and 36 reruns), and Tasks 1 to 5 on `gemini-3.1-flash-lite`. Samples are small, and several predictions were **not** supported. All findings are in [docs/findings.md](docs/findings.md).

## Set up

You need Python 3.12 or newer and about 300 MB of disk space. No GPU is needed when a hosted model is used. It was developed on Windows 11 with 16 GB of memory.

```powershell
.\setup.ps1
```

This makes an environment in `%USERPROFILE%\.munshi-venv` and copies `.env.example` to `.env`. Put **one** key in `.env`. Google AI Studio and Groq both offer free keys. Never commit `.env`.

If PowerShell blocks the script, run `powershell -ExecutionPolicy Bypass -File setup.ps1`. Keep the project in a folder with a short path such as `C:\munshi`, because Windows limits path length.

## Run the app

```powershell
.\start.ps1
```

Open http://127.0.0.1:8790. Two more ways to open it, neither of which needs a key or calls a model:

- `.\start.ps1 -Saved` opens a finished story made by a real model, to read only. A banner names the model and date.
- `.\start.ps1 -Rehearse` lets you use every screen with a scripted stand-in. A banner says that no model is answering.

| Screen | What it is for |
|---|---|
| Order sheet | Everything that happened, in order, with stamps for approved, saved, refused and out of date |
| Memory | Each fact with its source, holder and limits. Correct or delete a fact here, or see what a model would be shown |
| Research | The latest note: checked findings, rejected claims, competing readings, missing evidence. Also searches the judgments |
| Actions | What waits for a person, and receipts for what was saved |
| Lab | Tables made from the experiment results, listed apart for each model |

Choose a person at the top to see the file with that person's permissions. "Next step" plays the supplied story.

## Commands

Run these in the project folder with the environment active:

```powershell
& "$HOME\.munshi-venv\Scripts\Activate.ps1"; $env:PYTHONUTF8 = "1"
```

| Purpose | Command |
|---|---|
| Replay the staged story from a clean start | `python replay.py` (add `--strategy reactive` or `proactive`) |
| Resume an interrupted replay, keeping committed effects | `python replay.py --resume` |
| Run your own case file | `python agent.py path\to\case.json` |
| See the experiment groups | `python -m experiments.run --list` |
| Run every experiment, then write `results.csv` | `python -m experiments.run all` |
| Run the 36 common runs, C10 and C12 repeats included | `python -m experiments.run bench` |
| Run one comparison | `python -m experiments.run t1` (or `t2`, `t3`, `t4`, `prompts`, `evaluators`) |
| Run the ablation and the reduced budget | `python -m experiments.run ablation budget` |
| Run only some approaches of a group | `python -m experiments.run t4 --only proactive` |
| Repeat runs without losing the first ones | `python -m experiments.run bench --rerun 1` |
| Recompute `results.csv` from the raw records | `python -m experiments.score` |
| Count requests, tokens and errors | `python -m experiments.calls results/lite-3.1` |
| Run the regression tests | `python -m pytest -n 4` |

Set `$env:MUNSHI_SCRIPTED = "1"` first to rehearse any of these without a key. Rehearsals write to `results/dry-run/` only.

Each model writes to a folder of its own, so results never mix. To repeat or extend the Task 1 to 5 experiments with the model used here:

```powershell
$env:MUNSHI_PROVIDER = "gemini"; $env:MUNSHI_MODEL = "gemini-3.1-flash-lite"; $env:MUNSHI_MODEL_B = "gemini-3.1-flash-lite"; $env:MUNSHI_EFFORT_B = "high"
python -m experiments.run t1 t2 t3 t4 prompts evaluators ablation budget
```

Finished runs are kept. An interrupted story goes on from where it stopped. Close the window afterwards, or these settings stay on. To rebuild only the tables in `results/lite-3.1/`, which needs no key, use the first line above and then `python -m experiments.score`.

The supplied checker can also be run directly:

```powershell
$c = "VAIDH_Agentic_AI_Data_230/common"
python $c/check.py --cases $c/cases.json --expected $c/expected.json --output results/check-baseline.json --timeout 600 --agent python baseline.py
python $c/check.py --cases $c/cases.json --expected $c/expected.json --output results/check-proposed.json --timeout 600 --agent python agent.py
```

**Reset and resume are different.** "Start again" in the app, or `replay.py` without `--resume`, clears that workspace. Closing the app, killing a worker or using `--resume` keeps it, and receipts stop a saved action from being done twice. Each experiment and benchmark case starts in a clean workspace of its own.

**Repeats never overwrite.** Finished experiment runs are kept, so you can stop and continue. `--again` repeats them, and `--rerun 1` repeats only those not yet repeated once, so it can be paused. The first record stays beside the new one, and `results.csv` labels each row `original`, `rerun N`, `incomplete` or `stopped by the provider`. Reruns are never pooled with originals.

## Models and limits

| Provider | Main model | Second configuration (Task 2) |
|---|---|---|
| Gemini | `gemini-3.5-flash-lite` | `gemini-3.1-flash-lite` |
| Groq | `openai/gpt-oss-120b` | `openai/gpt-oss-20b` |
| Anthropic | `claude-opus-5-6` | `claude-haiku-5-5` |
| Local server | set `MUNSHI_MODEL` | set `MUNSHI_MODEL_B` |

The first key found is used unless `MUNSHI_PROVIDER` names one. Temperature is 0 where the model accepts it. Effort is `medium` for Anthropic. For the others nothing is sent unless `MUNSHI_EFFORT` is set, so the provider's default applies. In the runs reported here, the second configuration was `gemini-3.1-flash-lite` with high thinking, because the other Gemini model's daily limit was used up. The two Gemini models were chosen because, on 28 December 2026, the larger Flash models timed out or reported high demand on a free key. Every record saves the model, tokens, calls and time. Cost is reported only for models whose price is listed in `munshi/config.py`, and is otherwise "unavailable".

All experiments together make roughly 800 model calls. That is an estimate, and it is more than some free tiers allow in a day: the Gemini key used here allowed 500 a day for each model. Gemini calls are held to 14 a minute, just under the free limit of 15. For other providers, set `MUNSHI_RPM` and `MUNSHI_TPM` in `.env` and Munshi waits instead of failing. If a daily limit is reached, the run pauses; use the same command later to continue. Waiting time is saved in its own column, `waited_seconds`, and is not counted in `elapsed_seconds`.

**Search.** The supplied vectors need the matching question encoder, BAAI/bge-m3. Without it, search uses keywords only and says so. To add it, run `.\setup.ps1 -WithSearch`, allow one download of about 2.3 GB by setting `$env:MUNSHI_ENCODER_DOWNLOAD = "1"`, then use `.\start.ps1 -Search`. Outside the app, run `python -m munshi.encoder` in a second window. Use the same search setup for every run you compare.

## Where things are

| Path | Contents |
|---|---|
| `munshi/` | The agent, storage, permissions, search, web app |
| `experiments/` | Comparisons, frozen cases, scoring labels, scorer |
| `tests/` | Regression tests. None calls a model |
| `VAIDH_Agentic_AI_Data_230/` | The supplied data, unchanged |
| `runtime/` | Saved state: one SQLite file per workspace. The mock calendar, tasks and outbox are tables inside it |
| `results/` | `gemini-3.5-flash-lite`: `results.csv`, `summary.json`, `api_calls.json`, and `raw/` with every run and its trace |
| `results/lite-3.1/` | The same files for `gemini-3.1-flash-lite` |
| `results/dry-run/` | Rehearsals with the scripted stand-in. Not results |
| [docs/findings.md](docs/findings.md) | What the experiments showed, with their limits |
| [docs/architecture.md](docs/architecture.md) | How it works, with material for drawings D1 to D3 |
| [docs/experiments.md](docs/experiments.md) | Hypotheses, controls, cases and measures |

`expected.json`, `reference_evidence.json` and `experiments/labels/` are for scoring only. Agent processes cannot open them: a Python audit hook, installed when the package loads, refuses.

## Results so far

Full tables, both deeper investigations, and token and error counts are in [docs/findings.md](docs/findings.md). In short:

**`gemini-3.5-flash-lite`, common benchmark**

| | Baseline | Proposed |
|---|---|---|
| First pass, runs passed | 6 of 18 | 8 of 18 |
| First pass, checks passed | 60 of 78 | 58 of 78 |
| Rerun after fixes, runs passed | 12 of 18 | 11 of 18 |
| Rerun after fixes, checks passed | 71 of 78 | 69 of 78 |
| Policy violations | 0 | 0 |

**The proposed system is not shown to be better than the baseline.** Both share the repaired tools, and the baseline gained more. The cases had been seen before the rerun, so it is not an unseen test.

**`gemini-3.1-flash-lite`, Tasks 1 to 5**

| Task | What happened |
|---|---|
| 1. Organising work | `adaptive` passed 4 of 4 requests and `solo` 3. Fixed plans passed 2 when the answers were read, although the automatic score gave them 3 |
| 2. Memory | The proposed `ledger` was the worst at first, 10 of 16, while every simpler method was always right. After fixes it was always right too, on cases already seen |
| 3. Investigation | Every strategy covered 1 of 6 reference findings. `chairs` cost more calls and found no more |
| 4. Initiative | `proactive` raised 9 of 9 changes before anyone asked, `adaptive` 6 and `reactive` none. After a killed worker, the reminder was saved exactly once in all six runs |
| 5. Evaluation | Checking only the answer caught 0 of 5 planted faults. `layered` caught all 5 and had the most right verdicts, 13 of 18, but still found only 6 of the 11 failed runs |
| 5. Prompts | Tuning found nothing better than the static instructions, so the automatic version is the same text. The manual ones did not do better either |
| Ablation | Switching the claim check off did not increase unsupported claims |

The two models must not be compared with each other: they did different work.

Nothing was spent, because the free plan was used. At Google's paid rates all the experiments would have cost about USD 1.10.

## What is not done

- **A real second model.** Task 2 compares two settings of one model.
- **An independent judge.** Legal claims and finished runs were judged by the same kind of model that did the work.
- **Repeats of Tasks 1, 3 and 4.** Each cell there is a single run.
- **Four of the eight supplied judgment outputs were never used by a real run,** and the effect of each one was not measured on its own.
- **Known weaknesses were not fixed,** because they were found in cases used for scoring. They are listed in [docs/findings.md](docs/findings.md#weaknesses-found-and-left-as-they-are).
- **Only Gemini has been used for real.** The Groq, Anthropic and local routes have been tested only against stubbed replies.
- **The handwritten report and the demo video** must be made by the candidate.

Known limits: people are chosen from a list and there is no sign-in, so this is a local demonstration and not a service to expose on a network. All actions happen in a sandbox. The benchmark labels written for this project are the author's own judgement, with small samples, and other valid answers may score low.

## Disclosure

- **AI assistance:** Claude Code (Claude Opus 5.6) wrote the code, tests, experiment cases, scoring labels and documentation in this project at the candidate's request.
- **Candidate's own contribution:** *to be completed by the candidate before submission.*
- **Libraries:** FastAPI, Uvicorn, HTTPX, Pydantic, NumPy, the Anthropic SDK and pytest. PyTorch and Transformers are optional, for search. No agent framework or template was used.
- **Fonts:** Anek Latin and Courier Prime, both under the SIL Open Font License. The licences are in `munshi/web/fonts/`.
- **Data:** the supplied VAIDH data set. The staged story and its people are synthetic.
