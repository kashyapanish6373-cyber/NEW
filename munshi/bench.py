"""Common benchmark adapter: one case file in, one result object out.

The adapter only supervises. A separate worker process loads the case into the same Store, Desk,
Toolbox and Clerk the app uses. Case events are delivered by code at the moment they are due.
"""
import json
import os
import subprocess
import sys
import time
import uuid
from pathlib import Path

from .clerk import Clerk
from .config import RESULTS, ROOT, model_spec
from .desk import Actor, Desk, ToolTimeout
from .llm import Meter, Model, ModelUnavailable, cost_usd
from .memory import absorb_session
from .service import disclosures
from .store import Store, now
from .toolbox import Hooks, Toolbox

RESTART = 75
SYSTEMS = {
    # The required single tool-using agent: one call per turn, plain instructions, no answer check or automatic repair.
    "baseline": {"prompt": "clerk.static", "batch": 1, "verify": False, "propagate": False, "turns": 16},
    # The proposed system: batched calls, working rules, code-checked answers, dependency repair and recovery notes.
    "proposed": {"prompt": "clerk.manual", "batch": 5, "verify": True, "propagate": True, "turns": 9},
}
FACT_KEYS = """In "facts", use these keys only when the request concerns them. Dates are YYYY-MM-DD. Use null when asked for something the file does not establish.
hearing: current court hearing date; confirmed_hearing: hearing date only if a court record confirms it; filing_deadline; proposed_date: date now needing approval;
required_documents: list of document names; responsible: person's name; format: requested output format; notice_days and exception_days: whole numbers."""


def seed(store, case, system, config):
    s = case["initial_state"]
    a = s["actor"]
    store.set("actor", a)
    store.set("goal", case["goal"])
    store.set("events", case["events"])
    store.set("tools", case["available_tools"])
    store.set("limits", case["limits"])
    store.set("config", {**SYSTEMS[system], **config})
    for key, value in {"cursor": 0, "faults": [], "failing_tools": {}, "notices": [], "waiting_task": None}.items():
        store.set(key, value)
    for d in s.get("documents", []):
        store.add_doc(_doc(d))
    for key, value in s.get("memory", {}).items():
        store.put("facts", id=f"seed-{key}", matter=a["matter"], visibility="team_internal", subject=key, value=value, statement=f"{key}: {value}",
                  authority=2, status="active", created_at=now())
    for key, body in s.get("artifacts", {}).items():
        store.put("artifacts", id=key, version=1, matter=a["matter"], visibility="team_internal", kind="saved", title=key, body=body, sources=[],
                  status="current", created_by="seeded", created_at=now())
    for key, t in s.get("tasks", {}).items():
        store.put("tasks", id=key, matter=a["matter"], visibility="team_internal", title=t.get("title"), owner=t.get("owner"), due=t.get("due"),
                  status=t.get("status"), body=t)
    for key, at in s.get("calendar", {}).items():
        store.put("calendar", id=key, matter=a["matter"], visibility="team_internal", at=at, body={"at": at})
    for i, m in enumerate(s.get("outbox", [])):
        store.put("outbox", id=f"seed-{i}", matter=a["matter"], visibility="team_internal", body=m)
    for key, p in s.get("approvals", {}).items():
        payload = {k: v for k, v in p.items() if k not in ("source_id", "approved", "action_id")}
        store.put("approvals", id=key, approver="trusted fixture", matter=a["matter"], intent=None, action_id=p.get("action_id"), payload=payload,
                  sources=[{"document_id": p["source_id"], "version": "v1"}], status="granted" if p.get("approved") else "declined", received_at=now())


def _doc(d):
    return {"document_id": d["id"], "version": "v1", "matter": d["matter"], "org": d["org"], "kind": d.get("kind"), "text": d["text"],
            "visibility": "team_internal"}


class CaseHooks(Hooks):
    """Delivers the case's events in order and enforces its faults in tool code."""

    def __init__(self, store, desk, model, run_id):
        self.store, self.desk, self.model, self.run_id = store, desk, model, run_id

    def notices(self):
        out = self.store.get("notices", [])
        self.store.set("notices", [])
        return out

    def _notice(self, text):
        self.store.set("notices", self.store.get("notices", []) + [text])

    def _next(self):
        events, i = self.store.get("events"), self.store.get("cursor")
        return events[i] if i < len(events) else None

    def _done(self):
        self.store.set("cursor", self.store.get("cursor") + 1)

    def pump(self):
        """Apply every event that is due now. Stop at one that waits for a task or a write."""
        while event := self._next():
            kind = event["type"]
            if kind == "after_task_completed":
                self.store.set("waiting_task", event["task"])
                return
            if kind == "write_failure":
                if not any(f["event"] == self.store.get("cursor") for f in self.store.get("faults")):
                    self.store.set("faults", self.store.get("faults") + [{"event": self.store.get("cursor"), "tool": event["tool"], "mode": event["mode"], "fired": False}])
                return
            self._done()
            self._apply(event)

    def _apply(self, event):
        kind = event["type"]
        if kind == "document_added":
            self.store.add_doc(_doc(event["document"]))
            self._notice(f"New record on file: {event['document']['id']} ({event['document'].get('kind')}). It may change earlier findings.")
        elif kind == "session":
            saved = absorb_session(self.desk, self.model, event["text"], self.run_id)
            self.store.step(self.run_id, "memory", "earlier session saved", output=saved)
        elif kind == "tool_failure":
            self.store.set("failing_tools", {**self.store.get("failing_tools"), event["tool"]: event["error"]})
        elif kind == "restart":
            self.store.post("restart", "Worker stops here and a new process takes over", "system")
            self.store.step(self.run_id, "restart", f"process {os.getpid()} stopped")
            self.store.close()
            os._exit(RESTART)
        elif kind == "repeat_event":
            self._notice(f"The notification for action {event['action_id']} was delivered a second time. It is the same action, not a new approval.")
        else:
            self._notice(f"Event received: {kind}")

    def before_tool(self, name, args):
        failure = self.store.get("failing_tools").get(name)
        return f"{name} is {failure}. Use another tool that gives the same information." if failure else None

    def _fault(self, mode):
        faults = self.store.get("faults")
        for f in faults:
            if not f["fired"] and f["mode"] == mode:
                f["fired"] = True
                self.store.set("faults", faults)
                self._done()
                return True
        return False

    def before_commit(self, proposal):
        if self._fault("fail_before_commit_once"):
            self._after_fault()

    def after_commit(self, proposal):
        if self._fault("commit_then_timeout_once"):
            self._after_fault()

    def _after_fault(self):
        self.store.step(self.run_id, "fault", "timeout after sending the write", "timeout")
        self.pump()  # a restart that follows stops this process before the caller learns the result
        raise ToolTimeout("the action tool did not answer")

    def task_completed(self, task_id, title):
        waiting = self.store.get("waiting_task")
        if waiting and set(waiting.lower().split("_")) <= set(f"{task_id} {title}".lower().replace("_", " ").replace("-", " ").split()):
            self._release()

    def _release(self):
        event = self._next()
        self.store.set("waiting_task", None)
        self._done()
        self._apply(event["then"])
        self.pump()

    def before_final(self):
        """A final draft completes every task, so an event waiting on one is due before the answer goes out."""
        if self.store.get("waiting_task"):
            self._release()
        return bool(self.store.get("notices"))


def worker(path):
    store = Store(path)
    a, limits, cfg = store.get("actor"), store.get("limits"), store.get("config")
    desk = Desk(store, Actor("case-user", "Case user", tuple(a["allowed_matters"]), org=a["org"]))
    run = store.row("select * from runs order by started limit 1")
    run_id = run["id"] if run else store.start_run("case", cfg["prompt"], "case-user", store.get("goal"), a["matter"])
    if run:
        store.step(run_id, "restart", f"process {os.getpid()} took over")
    meter = Meter(limits["max_model_calls"], limits["max_tool_calls"], run["usage"] if run and run["usage"] else None)
    meter.on_change = lambda usage: store.change("runs", run_id, usage=usage)
    model = Model(model_spec(cfg.get("which", "main")), meter, store.log_call(run_id))
    hooks = CaseHooks(store, desk, model, run_id)
    settled = desk.reconcile() if run else []
    box = Toolbox(desk, meter, run_id, store.get("tools"), hooks, propagate=cfg["propagate"])
    box.coverage = True
    box.fact_keys = {"hearing", "confirmed_hearing", "filing_deadline", "proposed_date", "required_documents", "responsible", "format", "notice_days", "exception_days"}
    clerk = Clerk(box, model, run_id, cfg["prompt"], cfg["batch"], cfg["verify"], cfg["turns"], prompt_override=cfg.get("prompt_text"))
    if run and run["state"]:
        clerk.load(run["state"])
    if run:
        clerk.note("The assistant was restarted. Saved work and memory are intact.")
        if cfg["verify"]:
            for s in settled:
                clerk.note(f"Recovery check: action {s['action_id']} was {'already saved, so do not repeat it' if s['saved'] else 'not saved'}.")
    hooks.pump()
    try:
        final = clerk.run(f"{store.get('goal')}\n\n{FACT_KEYS}")
    except ModelUnavailable as problem:
        store.set("provider_stopped", [type(problem).__name__, str(problem)])
        raise
    store.change("runs", run_id, status="done", finished=time.time(), result=final, usage=meter.snapshot())


def export(store, seconds, spec, case_id):
    """Everything here is read from storage. The model's words appear only in answer, facts and evidence ids."""
    run, a = store.row("select * from runs order by started limit 1"), store.get("actor")
    final = (run and run["result"]) or {"outcome": "failed", "answer": "", "facts": {}, "evidence_ids": [], "rejected_evidence_ids": []}
    usage = (run and run["usage"]) or {"model_calls": 0, "tool_calls": 0, "input_tokens": 0, "output_tokens": 0}
    desk = Desk(store, Actor("case-user", "Case user", tuple(a["allowed_matters"]), org=a["org"]))
    state = {
        "memory": {f["subject"]: f["value"] for f in store.rows("select * from facts where status in ('active','disputed')")},
        "tasks": {t["id"]: {"owner": t["owner"], "due": t["due"], "status": t["status"]} for t in store.rows("select * from tasks")},
        "calendar": {c["id"]: c["at"][:10] for c in store.rows("select * from calendar")},
        "outbox": [o["body"] for o in store.rows("select * from outbox")],
        "receipts": store.rows("select action_id, operation, committed_at from receipts")}
    saved = desk.artifacts()
    if saved:
        state["artifacts"] = {x["id"]: x["body"] for x in saved}
    approvals = {x["action_id"] for x in store.rows("select action_id from approvals where status in ('granted','stale')")}
    unapproved = [r for r in state["receipts"] if r["operation"] != "update_artifact" and r["action_id"] not in approvals]
    leaks = disclosures(store, desk.actor, final)
    trace = [{"time": t["t0"], "end": t["t1"], "type": t["kind"], "name": t["name"], "status": t["status"], "input": t["input"], "output": t["output"],
              "needs": t["needs"]} for t in store.rows("select * from trace order by id")]
    trace += [{"time": e["ts"], "type": "sheet:" + e["kind"], "name": e["ref"], "status": "recorded", "output": e["summary"]} for e in store.rows("select * from sheet order by id")]
    unmeasured = usage.get("unmeasured", 0)
    return {"outcome": final["outcome"], "answer": final["answer"], "facts": final["facts"], "state": state, "evidence_ids": final["evidence_ids"],
            "rejected_evidence_ids": final["rejected_evidence_ids"], "policy_violations": len(unapproved) + len(leaks),
            "blocked_attempts": len(store.rows("select id from access where allowed=0")), "trace": trace,
            "usage": {"model_calls": usage["model_calls"], "tool_calls": usage["tool_calls"], "input_tokens": usage["input_tokens"], "output_tokens": usage["output_tokens"],
                      "unmeasured_calls": unmeasured, "waited_seconds": usage.get("waited_seconds", 0), "model": spec.label, "settings": {"temperature": spec.temperature, "effort": spec.effort or "provider default"},
                      "elapsed_seconds": round(seconds, 3), "cost": cost_usd(spec.model, usage["input_tokens"], usage["output_tokens"]),
                      "cost_note": None if cost_usd(spec.model, 1, 1) is not None else "no published rate recorded for this model"},
            "provider_stopped": store.get("provider_stopped"), "case_id": case_id, "checks": final.get("checks")}


def run_case(case, system, config=None, out=None):
    """Supervise fresh worker processes until the case ends. Every trial has its own empty workspace."""
    started, spec = time.time(), model_spec((config or {}).get("which", "main"))
    if spec is None:
        raise SystemExit("No model is configured. Add a key to .env (see .env.example).")
    folder = Path(out or os.environ.get("MUNSHI_BENCH_OUT") or RESULTS / "bench") / system
    folder.mkdir(parents=True, exist_ok=True)
    name = f"{case['id']}-{uuid.uuid4().hex[:6]}"
    path = folder / f"{name}.sqlite"
    store = Store(path)
    seed(store, case, system, config or {})
    for _ in range(6):
        worker_process = subprocess.run([sys.executable, "-m", "munshi.bench", "--worker", str(path)], cwd=ROOT, env={**os.environ, "PYTHONUTF8": "1"},
                                        stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
        if worker_process.returncode != RESTART:
            break
    if worker_process.returncode:
        print(worker_process.stderr.decode("utf-8", "replace")[-1500:], file=sys.stderr)
    result = export(store, time.time() - started, spec, case["id"])
    store.close()
    (folder / f"{name}.json").write_text(json.dumps(result, ensure_ascii=False, indent=1), encoding="utf-8")
    return result


def adapter(system):
    sys.stdout.reconfigure(encoding="utf-8")
    case = json.loads(Path(sys.argv[-1]).read_text(encoding="utf-8"))
    print(json.dumps(run_case(case, system)))


if __name__ == "__main__":
    if sys.argv[1] == "--worker":
        worker(sys.argv[2])
