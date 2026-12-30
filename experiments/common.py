"""Shared plumbing for the experiments: where output goes, and how a job is saved once and reused."""
import hashlib
import json
import sys
import threading
import time
import traceback
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))

from munshi.config import model_spec, results_folder  # noqa: E402
from munshi.llm import DailyLimit, Meter, Model, ModelUnavailable, cost_usd  # noqa: E402
from munshi.store import Store  # noqa: E402
from munshi.story import create, fixtures  # noqa: E402

SPEC = model_spec()
OUT = results_folder(SPEC)
RAW = OUT / "raw"


def cases(name):
    path = HERE / "cases" / name
    if name == "stress.json":
        want = (HERE / "cases/FROZEN.txt").read_text(encoding="utf-8").split()[-2]
        if hashlib.sha256(path.read_bytes()).hexdigest() != want:
            raise SystemExit("stress.json has changed since it was frozen. Restore it or declare a new frozen set.")
    return json.loads(path.read_text(encoding="utf-8"))


def set_aside(path):
    """Keep the earlier record before the same run is repeated, so no failure is overwritten. Returns how many are kept."""
    n = len(list(path.parent.glob(f"{path.stem}.was*{path.suffix}")))
    if not path.exists():
        return n
    path.replace(path.with_name(f"{path.stem}.was{n}{path.suffix}"))
    for suffix in ("", "-wal", "-shm"):
        saved = Path(f"{path.with_suffix('.sqlite')}{suffix}")
        if saved.exists():
            saved.replace(saved.with_name(f"{path.stem}.was{n}.sqlite{suffix}"))
    return n + 1


def workspace(path, versions=()):
    """A clean story workspace with these extra record versions delivered in the given order."""
    for suffix in ("", "-wal", "-shm"):
        Path(str(path) + suffix).unlink(missing_ok=True)
    store, docs = create(path), fixtures()["documents"]
    for key in versions:
        store.add_doc(docs[tuple(key.split(":"))])
    return store


def usage_of(meter, spec):
    u = meter.snapshot()
    return {**u, "cost_usd": cost_usd(spec.model, u["input_tokens"], u["output_tokens"])}


PAUSED = threading.Event()  # set once the provider's daily allowance is gone


def provider_check(stopped):
    """A run the provider cut short is not evidence about the system, so it is not scored as one."""
    if stopped:
        raise (DailyLimit if stopped[0] == "DailyLimit" else ModelUnavailable)(stopped[1])


class Job:
    """One run of one approach on one case. Its raw record is written once; a finished job is not run again."""

    def __init__(self, experiment, case, approach, fn, trial=1, component="", question="", budget=20, spec=None):
        self.experiment, self.case, self.approach, self.fn, self.trial = experiment, case, approach, fn, trial
        self.component, self.question, self.budget, self.spec = component, question, budget, spec or SPEC
        self.name = f"{case}.{approach}.t{trial}"
        self.path = RAW / experiment / f"{self.name}.json"
        self.db = self.path.with_suffix(".sqlite")

    def run(self, again=False, reruns=0):
        """again: always repeat. reruns: repeat only until the saved record is at least this rerun, so a paused repeat can go on."""
        if self.path.exists() and not again:
            old = json.loads(self.path.read_text(encoding="utf-8"))
            if old.get("model") != self.spec.label:
                raise SystemExit(f"{self.path} was made with {old.get('model')}. Results from different models are never mixed.")
            if not old.get("error") and old.get("rerun", 0) >= reruns:
                return "kept"
        if PAUSED.is_set():
            return "waiting"
        self.path.parent.mkdir(parents=True, exist_ok=True)
        earlier = set_aside(self.path)
        started, record = time.time(), {}
        try:
            record = self.fn(self)
        except DailyLimit as stop:  # not a finished result: the same command picks this run up later
            PAUSED.set()
            if getattr(stop, "partial", None):
                self.save_partial(stop.partial, started, str(stop))
            return "waiting"
        except Exception as problem:  # a failed run is a result: it is saved and counted
            record = {"error": f"{type(problem).__name__}: {problem}", "where": traceback.format_exc()[-1200:]}
        self.path.write_text(json.dumps({**self.meta(started, earlier), **record}, ensure_ascii=False, indent=1, default=str), encoding="utf-8")
        return "error: " + record["error"][:140] if record.get("error") else "done"

    @property
    def partial(self):
        return self.path.with_name(f"{self.name}.partial.json")

    def save_partial(self, record, started, why):
        """What a long run had done before the provider's limit stopped it. Always labelled incomplete."""
        self.partial.write_text(json.dumps({**self.meta(started, 0), **record, "incomplete": why}, ensure_ascii=False, indent=1, default=str), encoding="utf-8")

    def meta(self, started, earlier):
        return {"experiment": self.experiment, "question": self.question, "case": self.case, "approach": self.approach, "component": self.component, "trial": self.trial,
                "model": self.spec.label, "effort": self.spec.effort or "provider default", "effort_sent": bool(self.spec.effort), "temperature": self.spec.temperature, "budget_calls": self.budget, "rerun": earlier,
                "seconds": round(time.time() - started, 2), "started": time.strftime("%Y-%m-%dT%H:%M:%S%z", time.localtime(started))}


def run_all(jobs, workers, again=False, reruns=0):
    done = {"done": 0, "kept": 0, "error": 0, "waiting": 0}

    def one(job):
        t, status = time.time(), job.run(again, reruns)
        done["error" if status.startswith("error") else status] += 1
        print(f"  {job.experiment:<11} {job.name:<44} {status}  {time.time() - t:.1f}s", flush=True)
    with ThreadPoolExecutor(workers) as pool:
        list(pool.map(one, jobs))
    return done


def open_run(job, store, who, goal, spec=None):
    """A desk, meter and model bound to one recorded run."""
    from munshi.desk import Desk, load_people
    desk, meter, spec = Desk(store, load_people()[who]), Meter(job.budget, 40), spec or job.spec
    run_id = store.start_run(job.experiment, job.approach, who, goal, desk.actor.matter)
    return desk, meter, Model(spec, meter, store.log_call(run_id)), run_id


def trace_of(store, run_id):
    return [{"type": t["kind"], "name": t["name"], "status": t["status"], "input": t["input"], "output": t["output"], "needs": t["needs"], "t0": t["t0"], "t1": t["t1"]}
            for t in store.rows("select * from trace where run_id=? order by id", run_id)]


__all__ = ["Store", "Model", "Meter"]
