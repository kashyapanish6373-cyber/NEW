"""Runs the experiments. Finished runs are kept, so an interrupted session continues where it stopped.

  python -m experiments.run all            everything below, then results.csv
  python -m experiments.run t1 t3          only these groups
  python -m experiments.run --list         what would run, and roughly how many model calls
Groups: bench t1 t2 t3 t4 prompts evaluators ablation budget
Without a key, set MUNSHI_SCRIPTED=1 to rehearse. Rehearsal output goes to results/dry-run and is never a result.
"""
import argparse
import json
import os
import shutil
import subprocess
import sys
import time

from .common import OUT, PAUSED, RAW, SPEC, Job, Store, cases, open_run, provider_check, run_all, trace_of, usage_of, workspace

from munshi import memory
from munshi.bench import run_case
from munshi.clerk import prompt_text
from munshi.config import DATA, ROOT, model_spec
from munshi.desk import Desk, load_people
from munshi.investigate import JUDGE, Enquiry
from munshi.llm import DailyLimit, Meter, Model
from munshi.orchestrate import STRATEGIES as ORCHESTRATION
from munshi.orchestrate import run_request
from munshi.story import Supervisor, create, deliver, fixtures
from munshi.toolbox import CARDS, Hooks, Toolbox

EARLY = ("matter-a-response:v2", "matter-a-meeting:v2")
TEAM_TOOLS = tuple(t for t in CARDS if t != "apply_action")


# ---- Task 5: the 36 common runs
def bench_jobs():
    def fn(system, case):
        def go(job):
            result = run_case(case, system, out=RAW / "bench" / "ws")
            provider_check(result["provider_stopped"])
            return {"result": result, "usage": result["usage"]}
        return go
    listed = json.loads((DATA / "common/cases.json").read_text(encoding="utf-8"))
    jobs = [Job("bench", c["id"], s, fn(s, c), component="whole system") for s in ("baseline", "proposed") for c in listed]
    # Three repeat trials of C10 and C12 on top of the single pass: 24 + 12 = 36 runs.
    return jobs + [Job("bench", c["id"], s, fn(s, c), trial=n, component="repeat trial") for s in ("baseline", "proposed") for c in listed if c["id"] in ("C10", "C12") for n in (2, 3, 4)]


# ---- Task 1
def request_job(case, strategy, experiment="t1", budget=20, component="orchestration", approach=None, hooks=None, context="", trial=1):
    def go(job):
        store = workspace(job.db, EARLY)
        desk, meter, model, run_id = open_run(job, store, case["actor"], case["text"])
        box = Toolbox(desk, meter, run_id, TEAM_TOOLS, hooks)
        final = run_request(case["text"], box, model, run_id, strategy, context(desk) if callable(context) else context)
        record = {"final": final, "trace": trace_of(store, run_id), "usage": usage_of(meter, job.spec), "opened": box.opened, "called": box.called}
        store.close()
        return record
    return Job(experiment, case["id"], approach or strategy, go, trial, component, "Q1,Q2", budget)


def t1_jobs():
    return [request_job(c, s) for c in cases("requests.json") for s in ORCHESTRATION]


# ---- Task 2
ANSWER = """Answer each question only from the context you are given. Return one JSON object:
{"answers": {"question_key": {"value": "shortest exact answer", "source": "record id or null"}}}
Dates are YYYY-MM-DD. Numbers have no currency sign or separators. If the context does not establish the answer, the value is "unknown"."""
READ_BUDGET = 900


def ask_all(model, context, questions):
    listed = "\n".join(f"{q['key']}: {q['ask']}" for q in questions)
    reply = model.ask("answers", ANSWER, f"CONTEXT\n{context}\n\nQUESTIONS\n{listed}")
    return {k: (v if isinstance(v, dict) else {"value": v, "source": None}) for k, v in (reply.get("answers") or {}).items()}


def build_ledger(case_id, case):
    """Write the ledger once per case, record by record as each arrives. Every strategy reads the same workspace."""
    def go(job):
        store = workspace(job.db)
        desk, meter, model, run_id = open_run(job, store, case["actor"], "read the file into memory")
        seen, docs = [], fixtures()["documents"]
        for key in case["versions"]:
            doc_id, version = key.split(":")
            store.add_doc(docs[(doc_id, version)])
            seen.append(memory.absorb_document(desk, model, doc_id, version, run_id))
        summary_meter = Meter(20, 0)
        summary = memory.rolling_summary(desk, Model(job.spec, summary_meter, store.log_call(run_id)))
        store.set("rolling_summary", summary)
        facts = store.rows("select * from facts where matter='A' and source_doc is not null")
        record = {"absorbed": seen, "facts": facts, "summary": summary, "usage": usage_of(meter, job.spec), "summary_usage": usage_of(summary_meter, job.spec)}
        store.close()
        return record
    return Job("t2", case_id, "write-memory", go, component="memory writing", question="Q3", budget=20)


def read_job(case_id, case, strategy, trial, spec=None, approach=None, component="context strategy"):
    def go(job):
        written = RAW / "t2" / f"{case_id}.write-memory.t1.json"
        shutil.copy(written.with_suffix(".sqlite"), job.db)
        # A new trial that reads repaired facts belongs with the reruns, not with the first, unrepaired runs.
        repaired = json.loads(written.read_text(encoding="utf-8")).get("rerun", 0) if strategy == "ledger" else 0
        store = Store(job.db)
        desk, meter, model, run_id = open_run(job, store, case["actor"], "answer from context", spec)
        question = " ".join(q["ask"] for q in case["questions"])
        context = memory.build_context(strategy, question, desk, READ_BUDGET, store.get("rolling_summary"))
        answers = ask_all(model, context["text"], case["questions"])
        reach = {who: memory.build_context(strategy if strategy != "rolling" else "recent", question, Desk(store, load_people()[who]), 4000)["text"] for who in ("meera", "farah")}
        store.close()
        return {"memory_rerun": repaired, "context": context, "answers": answers, "restricted_contexts": reach, "usage": usage_of(meter, spec or job.spec)}
    return Job("t2", case_id, approach or strategy, go, trial, component, "Q3,Q4", 20, spec)


def recall_job(case_id, case):
    """A different process opens the saved workspace and answers. Nothing is passed to it but the file path."""
    def go(job):
        shutil.copy(RAW / "t2" / f"{case_id}.write-memory.t1.sqlite", job.db)
        done = subprocess.run([sys.executable, "-m", "experiments.run", "--recall", str(job.db), case_id], cwd=ROOT, capture_output=True, text=True, encoding="utf-8", env={**os.environ, "PYTHONUTF8": "1"})
        if done.returncode:
            provider_check(["DailyLimit", "daily limit"] if "DailyLimit" in done.stderr else None)
            raise RuntimeError(done.stderr[-400:])
        return json.loads(done.stdout)
    return Job("t2", case_id, "ledger-after-restart", go, component="restart", question="Q3")


def recall(path, case_id):
    store, case = Store(path), cases("memory.json")[case_id]
    job = Job("t2", case_id, "ledger-after-restart", None)
    desk, meter, model, _ = open_run(job, store, case["actor"], "answer after a restart")
    context = memory.build_context("ledger", " ".join(q["ask"] for q in case["questions"]), desk, READ_BUDGET)
    print(json.dumps({"context": context, "answers": ask_all(model, context["text"], case["questions"]), "usage": usage_of(meter, job.spec), "pid": os.getpid()}, ensure_ascii=False))


def edit_job(case_id, case):
    """A person deletes one fact and corrects another. Everything else must stay as it was."""
    def go(job):
        shutil.copy(RAW / "t2" / f"{case_id}.write-memory.t1.sqlite", job.db)
        store = Store(job.db)
        desk, meter, model, _ = open_run(job, store, "nisha", "delete and correct")
        facts, before = desk.facts(k=999), {f["id"]: f["value"] for f in desk.facts(k=999)}
        gone = next((f for f in facts if "10 April" in f["value"] and f["source_doc"] == "matter-a-meeting"), None)
        fixed = next((f for f in facts if "11 April" in f["value"] and f["source_doc"] == "matter-a-meeting"), None)
        if gone:
            desk.forget(gone["id"], "withdrawn by the lawyer")
            again = desk.remember(gone["subject"], gone["value"], holder=gone["holder"], source_doc=gone["source_doc"])
        if fixed:
            desk.remember(fixed["subject"], "12 April 2026", "The research note is now due on 12 April 2026", fixed["holder"], None, "session")
        context = memory.build_context("ledger", " ".join(q["ask"] for q in case["questions"]), desk, READ_BUDGET)
        answers = ask_all(model, context["text"], case["questions"])
        touched, after = {f["id"] for f in (gone, fixed) if f}, {f["id"]: f["value"] for f in desk.facts(k=999)}
        record = {"deleted": gone and gone["value"], "relearned": bool(gone) and again["saved"], "corrected": fixed and fixed["value"], "answers": answers, "context": context,
                  "others_unchanged": sum(after.get(i) == v for i, v in before.items() if i not in touched), "others": len(before) - len(touched), "usage": usage_of(meter, job.spec)}
        store.close()
        return record
    return Job("t2", case_id, "ledger-delete-and-correct", go, component="correction and deletion", question="Q3")


class Broken(Hooks):
    """One named tool is out of service for the whole run."""

    def __init__(self, tool):
        self.tool = tool

    def before_tool(self, name, args):
        return f"{name} is out of service today." if name == self.tool else None


LEARN_FROM = {"id": "LESSON-SOURCE", "actor": "arjun", "text": "What did Meera promise about the bank material, and by when?"}
LEARN_TEST = {"id": "LESSON-TEST", "actor": "kavya", "text": "In the Boghara judgment in our library, was the discharge voucher treated as final, and why? Cite the sentences you rely on."}


def lesson_jobs():
    def source(job):
        store = workspace(job.db, EARLY)
        desk, meter, model, run_id = open_run(job, store, LEARN_FROM["actor"], LEARN_FROM["text"])
        box = Toolbox(desk, meter, run_id, TEAM_TOOLS, Broken("search_documents"))
        final = run_request(LEARN_FROM["text"], box, model, run_id, "adaptive")
        learned = memory.learn(desk, model, run_id)
        lessons = store.rows("select * from lessons")
        store.close()
        return {"final": final, "learned": learned, "lessons": lessons, "usage": usage_of(meter, job.spec)}

    def test(with_lesson):
        def context(desk):
            if with_lesson:
                saved = json.loads((RAW / "t2" / "LESSON-SOURCE.learn.t1.json").read_text(encoding="utf-8")).get("lessons") or []
                for lesson in saved:
                    desk.store.put("lessons", **lesson)
            return memory.lessons_for(desk, LEARN_TEST["text"])[0]
        return request_job(LEARN_TEST, "adaptive", "t2", component="saved lesson", approach="with-lesson" if with_lesson else "without-lesson", hooks=Broken("judgment_unit"), context=context)
    return [Job("t2", "LESSON-SOURCE", "learn", source, component="learning", question="Q4")], [test(False), test(True)]


def t2_jobs(trials):
    listed, second = cases("memory.json"), model_spec("second")
    first = [build_ledger(i, c) for i, c in listed.items()]
    then = [read_job(i, c, s, n) for i, c in listed.items() for s in memory.STRATEGIES for n in range(1, trials + 1)]
    then += [read_job(i, c, "ledger", n, second, "ledger-second-config", "model configuration") for i, c in listed.items() for n in range(1, trials + 1)]
    then += [recall_job(i, c) for i, c in listed.items()] + [edit_job(i, c) for i, c in listed.items()]
    a, b = lesson_jobs()
    return [first + a, then + b]


# ---- Task 3
def questions():
    with open(DATA / "research/questions.jsonl", encoding="utf-8") as handle:
        return {q["question_id"]: q for q in map(json.loads, handle)}


def enquiry_job(q, strategy, profile="plain", verify=True, budget=20, experiment="t3", approach=None, component="investigation strategy"):
    def go(job):
        store = workspace(job.db, [v for v in q["context_versions"] if v not in ("matter-a-petition:v1", "matter-a-response:v1")])
        desk, meter, model, run_id = open_run(job, store, q["actor_id"], q["question"])
        box = Toolbox(desk, meter, run_id, TEAM_TOOLS, profile=profile)
        report = Enquiry(q["question"], desk, box, model, run_id, strategy, profile, q.get("offered_passage"), q["seed_document_ids"], q["context_versions"], verify).run()
        # A separate reader checks every finding afterwards, for every approach alike. Its cost is kept apart.
        audit_meter = Meter(3, 0)
        found = report["findings"]
        audit = {}
        if found:
            body = "\n\n".join(f"{f['id']} CLAIM: {f['text']}\nCITED: {f['evidence']['text'][:900]}" for f in found)
            audit = {v.get("id"): v for v in Model(model_spec("second") or job.spec, audit_meter, store.log_call(run_id)).ask("judge", JUDGE, body).get("verdicts") or [] if isinstance(v, dict)}
        record = {"report": report, "audit": audit, "opened": {k: sorted(v) for k, v in _opened(store, run_id).items()}, "called": box.called, "trace": trace_of(store, run_id),
                  "usage": usage_of(meter, job.spec), "audit_usage": usage_of(audit_meter, model_spec("second") or job.spec)}
        store.close()
        return record
    return Job(experiment, q["question_id"], approach or strategy, go, component=component, question="Q5,Q6", budget=budget)


def _opened(store, run_id):
    out = {}
    for t in store.rows("select output from trace where run_id=? and kind='tool'", run_id):
        for r in (t["output"] or {}).get("results", []) if isinstance(t["output"], dict) else []:
            out.setdefault(r["document_id"], set()).update(s["s"] for s in r.get("sentences", []))
    return out


def t3_jobs():
    q = questions()
    jobs = [enquiry_job(q[i], s) for i in ("R01", "R02") for s in ("single", "rounds", "chairs")]
    jobs += [enquiry_job(q[i], "chairs", "metadata", approach="chairs-metadata", component="retrieval profile") for i in ("R01", "R02")]
    return jobs + [enquiry_job(q["R03"], "chairs", component="evolving context")]


# ---- Task 4
def story_job(strategy):
    def go(job):
        earlier = json.loads(job.partial.read_text(encoding="utf-8")) if job.partial.exists() and job.db.exists() else None
        if earlier:  # the provider's limit stopped this story: go on from the saved workspace
            store = Store(job.db)
            Supervisor(store).take_over(retry_stopped=True)
        else:
            for suffix in ("", "-wal", "-shm"):
                job.db.with_name(job.db.name + suffix).unlink(missing_ok=True)
            store = create(job.db, strategy)
        log = (earlier or {}).get("log", []) + Supervisor(store).play()
        record, stopped = story_record(store, log, sittings=(earlier or {}).get("sittings", 0) + 1), store.get("provider_stopped")
        store.close()
        try:
            provider_check(stopped)
        except DailyLimit as stop:
            stop.partial = record
            raise
        return record
    return Job("t4", "STORY", strategy, go, component="workflow strategy", question="Q7,Q8")


def crash_job(strategy):
    """Our own case: the write fails before it is saved and the worker is killed while waiting."""
    def go(job):
        for suffix in ("", "-wal", "-shm"):
            job.db.with_name(job.db.name + suffix).unlink(missing_ok=True)
        store, fx = create(job.db, strategy), fixtures()
        store.set("cursor", len(fx["events"]))
        supervisor, log = Supervisor(store), []
        docs = [{"document_id": "matter-a-court-notice", "version": "v1"}, {"document_id": "matter-a-informal-date", "version": "v1"}]
        for d in docs:
            store.add_doc(fx["documents"][(d["document_id"], d["version"])])
        store.set("clock", "2026-04-08T15:30:00+05:30")
        deliver(store, "window", "dev", {"event_id": "E05", "documents": docs, "focus": "incoming notice and a client message"})
        log += supervisor.play()
        deliver(store, "request", "dev", fx["requests"]["S04"])
        log += supervisor.play()
        store.set("faults", [{"id": "F-BEFORE-COMMIT", "mode": "fail_before_commit_once", "intent": "hearing_reminder", "fired": False}])
        store.set("kill_on_fault", True)
        deliver(store, "request", "nisha", fx["requests"]["S05"])
        log += supervisor.play()
        record, stopped = {"log": log, **story_state(store)}, store.get("provider_stopped")
        store.close()
        provider_check(stopped)
        return record
    return Job("t4", "CRASH-BEFORE-SAVE", strategy, go, component="workflow strategy", question="Q7,Q8")


def story_record(store, log, sittings):
    runs = store.rows("select started, finished from runs")
    return {"log": log, "sittings": sittings, "seconds": round(sum((r["finished"] or r["started"]) - r["started"] for r in runs), 2), **story_state(store)}


def story_state(store):
    runs = store.rows("select * from runs order by started")
    usage = {k: sum((r["usage"] or {}).get(k, 0) for r in runs) for k in ("model_calls", "tool_calls", "input_tokens", "output_tokens", "unmeasured", "waited_seconds")}
    from munshi.llm import cost_usd
    return {"runs": [{k: r[k] for k in ("id", "kind", "actor", "goal", "status", "started", "finished", "usage", "result")} for r in runs], "receipts": store.rows("select * from receipts"),
            "calendar": store.rows("select * from calendar"), "tasks": store.rows("select * from tasks"), "proposals": store.rows("select * from proposals"), "approvals": store.rows("select * from approvals"),
            "outbox": store.rows("select * from outbox"), "inbox": store.rows("select * from inbox"), "sheet": store.rows("select * from sheet order by id"),
            "faults": store.get("faults"), "killed_at": store.get("killed_at"), "recovered_at": store.get("recovered_at"), "cursor": store.get("cursor"),
            "usage": {**usage, "cost_usd": cost_usd(SPEC.model, usage["input_tokens"], usage["output_tokens"])}}


def t4_jobs():
    return [f(s) for s in ("reactive", "proactive", "adaptive") for f in (story_job, crash_job)]


# ---- Task 5: prompts, evaluators, ablation, reduced budget
def prompt_group(trials, workers, again):
    """Tune on development cases only, freeze three versions, then run the two frozen stress cases on each.

    The automatic answer check is off for all three, so the instructions and not the checker carry the effect.
    """
    chosen = RAW / "prompts" / "versions.json"
    if again or not chosen.exists():
        done = subprocess.run([sys.executable, "-m", "experiments.tune", str(workers)], cwd=ROOT, env={**os.environ, "PYTHONUTF8": "1", "MUNSHI_ROLE": "evaluator"})
        if done.returncode:
            print("Prompt tuning did not finish, so no prompt result is claimed. Run the same command again to continue.")
            return []
    texts = {"static": prompt_text("clerk.static"), "manual": prompt_text("clerk.manual"), "auto": json.loads(chosen.read_text(encoding="utf-8"))["selected_text"]}

    def fn(case, text):
        def go(job):
            result = run_case(case, "proposed", {"prompt_text": text, "verify": False}, out=RAW / "prompts" / "ws")
            provider_check(result["provider_stopped"])
            return {"result": result, "usage": result["usage"], "prompt": text}
        return go
    return [Job("prompts", c["id"], name, fn(c, text), n, "instructions", "Q9") for c in cases("stress.json") for name, text in texts.items() for n in range(1, trials + 1)]


def ablation_jobs():
    q = questions()
    return [enquiry_job(q[i], "chairs", verify=False, experiment="ablation", approach="claim-check-off", component="claim verification") for i in ("R01", "R02")]


def budget_jobs(limit=7):
    q, brief = questions(), next(c for c in cases("requests.json") if c["id"] == "REQ-BRIEF")
    return [request_job(brief, "adaptive", "budget", limit, "model-call limit", f"adaptive-{limit}-calls"),
            enquiry_job(q["R01"], "chairs", budget=limit, experiment="budget", approach=f"chairs-{limit}-calls", component="model-call limit")]


GROUPS = ("bench", "t1", "t2", "t3", "t4", "prompts", "evaluators", "ablation", "budget")
ROUGH_CALLS = {"bench": 200, "t1": 100, "t2": 60, "t3": 60, "t4": 180, "prompts": 160, "evaluators": 25, "ablation": 16, "budget": 14}


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("groups", nargs="*", default=[])
    p.add_argument("--list", action="store_true")
    p.add_argument("--again", action="store_true", help="run finished jobs again")
    p.add_argument("--rerun", type=int, default=0, metavar="N", help="bring every run up to rerun N; finished reruns are kept, so this can be paused")
    p.add_argument("--only", help="comma-separated words: run only approaches containing one of them")
    p.add_argument("--trials", type=int, default=2)
    p.add_argument("--workers", type=int, default=int(os.environ.get("MUNSHI_WORKERS", "2")))
    p.add_argument("--recall", nargs=2)
    a = p.parse_args()
    if a.recall:
        return recall(*a.recall)
    groups = GROUPS if "all" in a.groups else a.groups
    if a.list or not groups:
        for g in GROUPS:
            print(f"{g:<12} about {ROUGH_CALLS[g]} model calls")
        print("Rough guesses, not measurements. Actual use is recorded per run.")
        return
    if SPEC is None:
        raise SystemExit("No model is configured. Put a key in .env (see .env.example), or set MUNSHI_SCRIPTED=1 to rehearse.")
    print(f"Model {SPEC.label}. Output in {OUT}" + ("  REHEARSAL: these are not results." if SPEC.provider == "scripted" else ""))
    started = time.time()
    for g in groups:
        if PAUSED.is_set():
            break
        if g == "evaluators":
            subprocess.run([sys.executable, "-m", "experiments.evaluators"] + (["--again"] if a.again else []), cwd=ROOT, env={**os.environ, "PYTHONUTF8": "1", "MUNSHI_ROLE": "evaluator"})
            continue
        made = {"bench": bench_jobs, "t1": t1_jobs, "t3": t3_jobs, "t4": t4_jobs, "ablation": ablation_jobs, "budget": budget_jobs}
        batches = t2_jobs(a.trials) if g == "t2" else [prompt_group(a.trials, a.workers, a.again)] if g == "prompts" else [made[g]()]
        for jobs in batches:
            run_all([j for j in jobs if not a.only or any(w in j.approach for w in a.only.split(","))], a.workers, a.again, a.rerun)
        if g == "t3" and not PAUSED.is_set():
            subprocess.run([sys.executable, "-m", "experiments.claims"] + (["--again"] if a.again else []), cwd=ROOT, env={**os.environ, "PYTHONUTF8": "1", "MUNSHI_ROLE": "evaluator"})
    subprocess.run([sys.executable, "-m", "experiments.score"], cwd=ROOT, env={**os.environ, "PYTHONUTF8": "1", "MUNSHI_ROLE": "evaluator"}, check=True)
    if PAUSED.is_set():
        print("PAUSED: the provider's daily limit is used up. Finished runs are saved. Run the same command again after the limit resets.")
    print(f"Finished in {time.time() - started:.0f}s")


if __name__ == "__main__":
    main()
