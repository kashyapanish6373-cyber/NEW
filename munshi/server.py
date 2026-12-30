"""The web app. It reads through the same permission checks as the agent and never writes case data itself.

python -m munshi.server   then open http://127.0.0.1:8790
Every request, approval and story step goes into the inbox and is handled by a worker process, so
killing a worker mid-write behaves the same here as in the tests.
"""
import json
import os
import threading
import time
from contextlib import asynccontextmanager
from pathlib import Path

import uvicorn
from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field
from starlette.middleware.trustedhost import TrustedHostMiddleware

from . import memory
from .config import RESULTS, RUNTIME, model_spec
from .desk import OPERATIONS, Blocked, Desk, anchors, load_people, plain
from .library import ROLE_HINT, library
from .service import STRATEGIES
from .store import now
from .store import clear
from .story import Supervisor, create, deliver, fixtures

WEB = Path(__file__).resolve().parent / "web"
WORKSPACE = RUNTIME / "case-file.sqlite"
SAVED = os.environ.get("MUNSHI_SAVED_RUN", "")  # set by start.ps1 -Saved: a copy of a finished run, to look at only
MATTERS = {"A": "Aster Components v Horizon Assemblies", "B": "Malabar Trading and Coastal Devices"}


class Conductor:
    """One background thread that hands inbox items and story steps to worker processes, in order."""

    def __init__(self):
        self.lock, self.wake = threading.RLock(), threading.Event()
        self.steps, self.busy, self.stopping, self.problem = 0, "", False, ""
        self.open("adaptive", fresh=False)

    def open(self, strategy, fresh=True):
        with self.lock:
            if fresh:
                if getattr(self, "store", None):
                    self.store.close()
                clear(WORKSPACE)
            self.store = create(WORKSPACE, strategy)
            self.supervisor, self.steps, self.problem = Supervisor(self.store), 0, ""
            self.supervisor.take_over()

    def ask_for(self, steps):
        self.steps, self.problem = steps, ""
        self.wake.set()

    def pending(self):
        return self.store.row("select * from inbox where status='pending' order by id limit 1")

    def loop(self):
        while not self.stopping:
            item = None if self.steps else self.pending()
            if not (self.steps or item):
                self.wake.wait(0.4)
                self.wake.clear()
                continue
            with self.lock:
                try:
                    self.busy = "story" if self.steps else "request"
                    if self.steps:
                        done = self.supervisor.advance()
                        self.steps = 0 if done is None or "stuck" in done or done.get("status") == "failed" else self.steps - (1 if "event" in done and not self.pending() or "item" in done else 0)
                        if done and "stuck" in done:
                            self.problem = f"The story is waiting: {_waiting(done['waiting_for'])}"
                    else:
                        self.supervisor.work(item)
                except Exception as problem:  # keep the app usable and say what happened
                    self.steps, self.problem = 0, f"{type(problem).__name__}: {problem}"
                finally:
                    self.busy = ""


def _waiting(trigger):
    if trigger["type"] == "proposal_ready":
        return "it needs a hearing reminder proposal based on the latest notice before Nisha can approve it. Ask Dev to prepare one, or start again."
    return "an earlier step did not leave the saved work this one builds on. Look at the last reply, then try again."


conductor = None


@asynccontextmanager
async def lifespan(app):
    global conductor
    conductor = Conductor()
    threading.Thread(target=conductor.loop, daemon=True).start()
    yield
    conductor.stopping = True


app = FastAPI(title="Munshi", lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)
app.add_middleware(TrustedHostMiddleware, allowed_hosts=["127.0.0.1", "localhost", "testserver"])


@app.exception_handler(Blocked)
async def blocked(_, problem):
    return JSONResponse({"detail": str(problem)}, status_code=403)


@app.middleware("http")
async def headers(request, call_next):
    if SAVED and request.method != "GET":
        return JSONResponse({"detail": "This is a saved run, shown for reading only. Start Munshi without -Saved to work on the matter."}, status_code=409)
    response = await call_next(request)
    response.headers["Content-Security-Policy"] = "default-src 'self'; style-src 'self' 'unsafe-inline'; frame-ancestors 'none'"
    response.headers["X-Content-Type-Options"] = "nosniff"
    if request.url.path.startswith("/api"):
        response.headers["Cache-Control"] = "no-store"
    return response


def desk_for(actor):
    people = load_people()
    if actor not in people:
        raise HTTPException(404, "No such person at this desk.")
    return Desk(conductor.store, people[actor])


# ---- reading
@app.get("/api/people")
def people():
    spec = model_spec()
    return {"people": [{"id": p.id, "name": p.name, "role": p.role, "matter": p.matter, "title": MATTERS.get(p.matter, p.matter), "approves": p.may_approve, "external": p.visibility == ("matter_shared",)} for p in load_people().values()],
            "model": spec.label if spec else None, "scripted": bool(spec and spec.provider == "scripted"), "saved": SAVED, "operations": OPERATIONS, "strategies": STRATEGIES}


@app.get("/api/pulse")
def pulse():
    s = conductor.store
    row = s.row("select (select ifnull(max(id),0) from sheet) a, (select ifnull(max(id),0) from trace) b, (select ifnull(max(id),0) from calls) c, (select count(*) from inbox where status in ('pending','working')) d")
    working = s.row("select id, actor, kind from inbox where status='working'")
    run = s.row("select id, usage from runs where status='running' order by started desc limit 1")
    return {"rev": f"{s.get('strategy')}-{row['a']}-{row['b']}-{row['c']}-{row['d']}-{conductor.steps > 0}", "waiting": row["d"], "playing": conductor.steps > 0, "problem": conductor.problem,
            "working": working and {"actor": working["actor"], "kind": working["kind"], "run": run and run["id"], "calls": ((run and run["usage"]) or {}).get("model_calls", 0)}}


@app.get("/api/file/{actor}")
def case_file(actor):
    """Everything this person may see, in one read."""
    d, s = desk_for(actor), conductor.store
    replay, me = conductor.supervisor.replay, d.actor
    event = replay.next()
    runs = {r["id"]: r for r in d.visible("runs", "1=1 order by started")}
    internal = "team_internal" in me.visibility
    docs = [{k: x[k] for k in ("document_id", "version", "kind", "current", "supersedes", "delivered_at", "visibility")} for x in d.documents()]
    return {
        "clock": s.get("clock"), "strategy": s.get("strategy"),
        "story": {"cursor": replay.cursor, "of": len(replay.fx["events"]), "next": event and _event(event, replay.fx)} if internal and me.matter == "A" else None,
        "sheet": d.visible("sheet", "1=1 order by id" if internal else "kind!='memory' order by id"),
        "runs": {i: {"kind": r["kind"], "actor": r["actor"], "status": r["status"], "usage": r["usage"], "seconds": round(r["finished"] - r["started"], 1) if r["finished"] else None, "result": r["result"], "goal": r["goal"], "strategy": r["strategy"]} for i, r in runs.items()},
        "documents": docs, "artifacts": d.artifacts(), "tasks": d.visible("tasks"), "calendar": d.visible("calendar"),
        "proposals": d.visible("proposals", "1=1 order by updated_at desc"), "approvals": d.visible("approvals", "1=1 order by received_at desc") if internal else [],
        "receipts": [r for r in s.rows("select * from receipts") if s.row("select matter from proposals where id=?", r["action_id"])["matter"] == me.matter] if internal else [],
        "facts": d.visible("facts", "1=1 order by created_at") if internal else [], "lessons": d.visible("lessons", "1=1 order by created_at desc") if internal else []}


def _event(event, fx):
    titles = {"add_documents": "New records arrive", "deliver_request": "Next request", "redeliver_request": "The same message arrives again", "tool_fault": "The calendar tool loses its reply after saving", "worker_restart": "The worker is replaced"}
    out = {"id": event["event_id"], "type": event["type"], "title": titles.get(event["type"], event["type"])}
    if event.get("request_id"):
        r = fx["requests"][event["request_id"]]
        out.update(actor=r["actor_id"], text=r["text"], approval=bool(r.get("approval_record")))
    if event.get("documents"):
        out["documents"] = [f"{d['document_id']} {d['version']}" for d in event["documents"]]
    return out


@app.get("/api/run/{actor}/{run_id}")
def run_detail(actor, run_id):
    d = desk_for(actor)
    run = next(iter(d.visible("runs", "id=?", run_id)), None)
    if not run:
        raise HTTPException(404, "That record is not available to you.")
    internal = "team_internal" in d.actor.visibility
    steps = d.store.rows("select id,kind,name,status,input,output,needs,t0,t1 from trace where run_id=? order by id", run_id) if internal else []
    calls = d.store.rows("select id,role,model,input_tokens,output_tokens,ms,error,ts from calls where run_id=? order by id", run_id) if internal else []
    return {"run": {k: run[k] for k in ("id", "kind", "strategy", "actor", "goal", "status", "started", "finished", "usage", "result")}, "steps": steps, "calls": calls}


@app.get("/api/call/{actor}/{call_id}")
def call_detail(actor, call_id: int):
    d = desk_for(actor)
    call = d.store.row("select * from calls where id=?", call_id)
    if not call or "team_internal" not in d.actor.visibility or not d.visible("runs", "id=?", call["run_id"]):
        raise HTTPException(404, "That record is not available to you.")
    return {k: call[k] for k in ("role", "model", "system", "user", "output")}


@app.get("/api/document/{actor}/{document_id}")
def document(actor, document_id, version: str | None = None):
    d = desk_for(actor)
    doc = d.document(document_id, version)
    versions = [x["version"] for x in d.documents() if x["document_id"] == document_id]
    other = next((v for v in reversed(versions) if v != doc["version"]), None)
    changed = []
    if other:
        a, b = dict(anchors(doc["text"])), dict(anchors(d.document(document_id, other)["text"]))
        changed = [k for k in a if " ".join(a[k].split()) != " ".join(b.get(k, "").split()) and k != "TOP"]
    return {**{k: doc[k] for k in ("document_id", "version", "kind", "current", "supersedes")}, "versions": versions, "compared_with": other, "changed": changed,
            "pieces": [{"at": a, "text": plain(t)} for a, t in anchors(doc["text"])]}


@app.get("/api/judgment/{document_id}")
def judgment(document_id, at: str = ""):
    lib = library()
    if document_id not in lib.judgments:
        raise HTTPException(404, "That judgment is not in the library.")
    j, ids = lib.judgments[document_id], [int(x) for x in at.split(",") if x.strip().isdigit()]
    rows = lib.passage(document_id, ids or list(range(1, 9)), 2 if ids else 0)
    links = [x for x in lib.follow(document_id)][:12]
    return {"document_id": document_id, "title": j["title"], "date": j["decision_date"], "cited": ids, "sentences": [{"s": r["s"], "role": ROLE_HINT.get(r["role"], r["role"]), "text": plain(r["text"])} for r in rows],
            "citations": [{"cites": x["cites"], "document_id": x["document_id"]} for x in links]}


@app.get("/api/library")
def search_library(q: str, profile: str = "plain"):
    if len(q.strip()) < 3:
        return {"method": "", "results": []}
    hits, method = library().search(q[:300], profile if profile in ("plain", "metadata") else "plain", 6)
    return {"method": method, "results": [{"document_id": h["document_id"], "title": h["title"], "date": h["date"], "at": h["sentences"][:4], "text": " ".join(plain(r["text"]) for r in library().passage(h["document_id"], h["sentences"][:2]))[:420]} for h in hits]}


@app.get("/api/context/{actor}")
def context(actor, q: str, strategy: str = "ledger", budget: int = 900):
    """What a model would be shown under each memory strategy. No model is called."""
    d = desk_for(actor)
    if strategy == "rolling":
        return {"text": "", "tokens": 0, "original": 0, "note": "The rolling summary is written by a model, so it is only available in the Lab results."}
    if strategy not in memory.STRATEGIES:
        raise HTTPException(400, "Unknown strategy.")
    made = memory.build_context(strategy, q[:500], d, max(100, min(budget, 6000)))
    return {k: made[k] for k in ("text", "tokens", "original")}


@app.get("/api/lab")
def lab():
    """One set per model, never pooled. A rehearsal is shown only when there is nothing else, and says so."""
    def read(path):
        return {"folder": path.parent.relative_to(RESULTS.parent).as_posix(), "written": time.strftime("%d %b %Y, %H:%M", time.localtime(path.stat().st_mtime)),
                **json.loads(path.read_text(encoding="utf-8"))}
    dry = RESULTS / "dry-run" / "summary.json"
    real = [read(p) for p in [RESULTS / "summary.json", *sorted(RESULTS.glob("*/summary.json"))] if p.exists() and p != dry]
    return {"rehearsal": not real and dry.exists(), "sets": real or ([read(dry)] if dry.exists() else [])}


# ---- acting
class Ask(BaseModel):
    text: str = Field(min_length=2, max_length=4000)
    kind: str | None = None


class Decision(BaseModel):
    proposal_id: str
    approve: bool


class Edit(BaseModel):
    fact_id: str
    value: str | None = Field(default=None, max_length=300)
    reason: str = Field(min_length=3, max_length=300)


class Story(BaseModel):
    steps: int = Field(ge=0, le=200)


class Reset(BaseModel):
    strategy: str


def ready():
    if model_spec() is None:
        raise HTTPException(409, "No model is set up yet. Add a key to the .env file in the project folder, then start Munshi again.")


@app.post("/api/ask/{actor}")
def ask(actor, body: Ask):
    ready()
    desk_for(actor)
    item = {"text": body.text.strip()}
    if body.kind in ("brief", "investigation", "question"):
        item["kind_hint"] = body.kind
    deliver(conductor.store, "request", actor, item)
    conductor.wake.set()
    return {"ok": True}


@app.post("/api/decide/{actor}")
def decide(actor, body: Decision):
    d = desk_for(actor)
    if not d.actor.may_approve:
        raise HTTPException(403, "Only the approving lawyer can decide this.")
    p = next(iter(d.visible("proposals", "id=? and status in ('awaiting','approved','clarify')", body.proposal_id)), None)
    if not p:
        raise HTTPException(409, "This proposal has changed or is already settled. Look at the latest version.")
    if not body.approve:
        with d.store.tx():
            d.store.change("proposals", p["id"], status="cancelled", updated_at=now())
            d.store.post("declined", f"{d.actor.name} declined: {p['reason'] or p['operation']}", actor, p["id"], matter=p["matter"])
        return {"ok": True}
    if p["operation"] == "ask":
        raise HTTPException(409, "This is a question, not an action. Answer it in the message box.")
    event = conductor.supervisor.replay.next()
    if event and p["intent"] == "hearing_reminder" and _event(event, conductor.supervisor.replay.fx).get("approval"):
        raise HTTPException(409, "In the supplied story, Nisha's written approval arrives with the next step. Use Next step.")
    record = {"approval_id": f"AP-{p['id']}-{int(time.time())}", "approver_id": actor, "intent_id": p["intent"], "action_id": p["id"], "source_versions": p["sources"],
              "payload": {"operation": p["operation"], "matter": p["matter"], **p["payload"]}}
    deliver(d.store, "request", actor, {"text": "I approve exactly this action and these source versions.", "approval_record": record})
    conductor.wake.set()
    return {"ok": True}


@app.post("/api/fact/{actor}")
def edit_fact(actor, body: Edit):
    """A person deletes a fact, or corrects it when a new value is given."""
    d = desk_for(actor)
    if "team_internal" not in d.actor.visibility:
        raise HTTPException(403, "Only the legal team can change the case memory.")
    fact = next(iter(d.visible("facts", "id=? and status in ('active','disputed')", body.fact_id)), None)
    if not fact:
        raise HTTPException(409, "That fact has already changed.")
    if body.value:
        # A person's correction carries the authority of the fact it replaces, and says who made it.
        made = d.remember(fact["subject"], body.value.strip(), f"{fact['subject'].replace('_', ' ')}: {body.value.strip()} (corrected by {d.actor.name}: {body.reason})", fact["holder"], None, "session", authority=fact["authority"])  # internal: the reason is the team's own
        if not made["saved"]:
            raise HTTPException(409, made["why"])
        return made
    return d.forget(body.fact_id, body.reason)


@app.post("/api/story")
def story(body: Story):
    if body.steps:
        ready()
    conductor.ask_for(body.steps)
    return {"ok": True}


@app.post("/api/reset")
def reset(body: Reset):
    if body.strategy not in STRATEGIES:
        raise HTTPException(400, "Unknown workflow strategy.")
    if conductor.busy:
        raise HTTPException(409, "Work is still running. Stop the story and wait for the current step to finish.")
    conductor.open(body.strategy)
    return {"ok": True}


@app.get("/")
def home():
    return FileResponse(WEB / "index.html")


app.mount("/", StaticFiles(directory=WEB), name="web")


def main():
    uvicorn.run(app, host="127.0.0.1", port=int(os.environ.get("MUNSHI_PORT", "8790")), log_level="warning")


if __name__ == "__main__":
    main()
