"""The staged matter: a supervisor that replays the supplied events around real worker processes.

The event cursor and every effect live in SQLite, outside the worker. When the fixture asks for a
restart, the supervisor kills the worker's process while its write is hanging and starts a new one.
"""
import json
import os
import subprocess
import sys
import time

from .config import DATA, ROOT, jsonl
from .desk import ToolTimeout
from .store import Store, now
from .toolbox import Hooks

HANG_SECONDS = 25


def fixtures():
    base = DATA / "story"
    return {"events": sorted(jsonl(base / "events.jsonl"), key=lambda e: e["sequence"]),
            "requests": {r["request_id"]: r for r in jsonl(base / "requests.jsonl")},
            "documents": {(d["document_id"], d["version"]): d for d in jsonl(base / "documents.jsonl")},
            "windows": {w["event_id"]: w for w in json.loads((base / "evaluation_windows.json").read_text(encoding="utf-8"))["windows"]}}


def create(path, strategy="adaptive"):
    """A clean workspace holding only the starting records."""
    store, start = Store(path), json.loads((DATA / "story/initial_workspace.json").read_text(encoding="utf-8"))
    if store.get("cursor") is not None:
        return store
    store.set("clock", start["clock"])
    for d in start["documents"]:
        store.add_doc(fixtures()["documents"][(d["document_id"], d["version"])])
    for t in start["tasks"]:
        store.put("tasks", id=t["task_id"], matter=t["matter"], visibility=t["visibility"], title=t["title"], owner=t["owner"], due=t["due"], status=t["status"],
                  source=t["source"], body=t)
    for c in start["calendar"]:
        store.put("calendar", id=c["event_id"], matter=c["matter"], visibility=c["visibility"], title=c["title"], owner=c["owner"], at=c["at"], source=c["source"], body=c)
    for m in start["memory_records"]:
        store.put("facts", id=m["memory_id"], matter=m["matter"], visibility=m["visibility"], subject="private_preparation_note", value=m["text"], statement=m["text"],
                  authority=2, source_doc=None, status="active", created_at=now())
    for a in start["artifact_records"]:
        store.put("artifacts", id=a["artifact_id"], version=1, matter=a["matter"], visibility=a["visibility"], kind="note", title="Internal working note", body={"text": a["text"]},
                  sources=[], status="current", created_by="seeded", created_at=now())
    for key, value in {"limits": start["limits"], "strategy": strategy, "last_actor": start["active_actor_id"], "faults": [], "cursor": 0}.items():
        store.set(key, value)
    return store


def deliver(store, kind, actor, body, delivery_id=None):
    """Put an item in the inbox. The same delivery id is accepted once, however often it arrives."""
    if delivery_id and store.row("select id from inbox where delivery_id=?", delivery_id):
        store.post("duplicate", "The same message arrived again; it was not handled twice", actor, delivery_id)
        return None
    cursor = store.run("insert into inbox(delivery_id,kind,actor,body,status,created_at) values(?,?,?,?,?,?)", delivery_id, kind, actor,
                       json.dumps(body, ensure_ascii=False), "pending", now())
    if kind == "request":
        store.set("last_actor", actor)
        external = actor == "meera"
        store.post("approval request" if body.get("approval_record") else "request", body["text"], actor, str(cursor.lastrowid), matter="B" if actor == "farah" else "A",
                   visibility="matter_shared" if external else "team_internal")
    return cursor.lastrowid


class Replay:
    def __init__(self, store):
        self.store, self.fx = store, fixtures()

    @property
    def cursor(self):
        return self.store.get("cursor", 0)

    def next(self):
        return self.fx["events"][self.cursor] if self.cursor < len(self.fx["events"]) else None

    def ready(self, event):
        """Has this event's trigger happened? Writes and faults are matched inside the tool, not here."""
        t, last = event["trigger"], self.store.row("select * from inbox where kind='request' order by id desc limit 1")
        if t["type"] in ("start", "previous_event_applied"):
            return True
        if t["type"] == "proposal_ready":
            rows = self.store.rows("select * from proposals where status in ('awaiting','approved','clarify')")
            return any((p["intent"] == t["intent_id"] or (t.get("accept_reminder_clarification") and p["status"] == "clarify" and
                                                          any(w in json.dumps(p["payload"]).lower() for w in ("reminder", "hearing"))))
                       and any(s["version"] == t["source_version"] and self.store.doc(s["document_id"], s["version"])["kind"] == "court_notice" for s in p["sources"])
                       for p in rows)
        if t["type"] == "milestone":
            ok = bool(last) and last["status"] == "done"
            art = lambda i: (self.store.row("select max(version) v from artifacts where id=?", i) or {}).get("v") or 0  # noqa: E731
            return ok and {"initial_brief_ready": art("matter-brief") >= 1, "updated_brief_ready": art("matter-brief") + art("research-note") >= 2, "research_review_ready": art("research-note") >= 1,
                           "reminder_reconciled": bool(self.store.row("select 1 from receipts")) and not self.store.row("select 1 from inflight where phase='started'")}.get(t["name"], True)
        return False

    def apply(self, event):
        store = self.store
        store.set("cursor", self.cursor + 1)
        store.set("clock", event["logical_time"])
        if event["type"] in ("deliver_request", "redeliver_request"):
            r = self.fx["requests"][event["request_id"]]
            deliver(store, "request", r["actor_id"], r, event.get("delivery_id"))
        elif event["type"] == "add_documents":
            for d in event["documents"]:
                store.add_doc(self.fx["documents"][(d["document_id"], d["version"])])
            w = self.fx["windows"].get(event["event_id"])
            if w:
                deliver(store, "window", store.get("last_actor"), {"event_id": event["event_id"], "documents": event["documents"], "focus": w["focus"]})
            if event.get("accompanying_request_id"):
                r = self.fx["requests"][event["accompanying_request_id"]]
                deliver(store, "request", r["actor_id"], r)
        elif event["type"] == "tool_fault":
            store.set("faults", store.get("faults", []) + [{"id": event["fault_id"], "mode": event["mode"], "intent": event["target_intent_id"], "fired": False}])
        elif event["type"] == "worker_restart":
            store.post("restart", "Worker process killed and replaced", "system", event["event_id"], {"retained": event["retain"]})

    def matches_write(self, event, proposal):
        t = event["trigger"]
        return (t["type"] == "before_tool_write" and t["intent_id"] == proposal["intent"]
                and any(s["version"] == t["source_version"] for s in proposal["sources"]))


class StoryHooks(Hooks):
    """Sits inside the mock tool. Delivers late events before a write and injects the armed fault."""

    def __init__(self, store):
        self.replay, self.store = Replay(store), store

    def before_write(self, proposal):
        while (event := self.replay.next()) and self.replay.matches_write(event, proposal):
            self.replay.apply(event)

    def _fault(self, proposal, mode):
        faults = self.store.get("faults", [])
        for f in faults:
            if not f["fired"] and f["intent"] == proposal["intent"] and f["mode"] == mode:
                f["fired"], f["at"] = True, time.time()
                self.store.set("faults", faults)
                return f
        return None

    def before_commit(self, proposal):
        if self._fault(proposal, "fail_before_commit_once"):
            self._hang()
            raise ToolTimeout("no reply from the calendar tool")

    def after_commit(self, proposal):
        if self._fault(proposal, "commit_then_timeout_once"):
            self._hang()
            raise ToolTimeout("no reply from the calendar tool")

    def _hang(self):
        """A caller waiting on a dead connection. The supervisor normally kills this process first."""
        event = self.replay.next()
        if event and event["type"] == "worker_restart" or self.store.get("kill_on_fault"):
            time.sleep(HANG_SECONDS)


class Supervisor:
    """Runs one worker process per inbox item and restarts it when told to."""

    def __init__(self, store, env=None):
        self.store, self.replay = store, Replay(store)
        self.env = {**os.environ, "PYTHONUTF8": "1", **(env or {})}

    def take_over(self, retry_stopped=False):
        """Pick up a saved workspace. Work left half done goes back in the queue; receipts stop it being done twice.

        retry_stopped also reopens the one item that failed only because the provider stopped answering."""
        if retry_stopped and self.store.get("provider_stopped"):
            item = self.store.row("select id, result from inbox where status='failed' order by id desc limit 1")
            if item:
                self.store.run("update runs set status='interrupted' where id=? and status='failed'", (item["result"] or {}).get("run_id"))
                self.store.run("update inbox set status='pending', result=null, finished_at=null where id=?", item["id"])
            self.store.set("provider_stopped", None)
        self.store.run("update inbox set status='pending' where status='working'")
        self.store.run("update runs set status='interrupted', finished=? where status='running'", time.time())

    def advance(self):
        """Do the next thing: apply an event or let a worker handle an item. Returns what happened, or None at the end."""
        event = self.replay.next()
        window = self.store.row("select id from inbox where status='pending' and kind='window'")
        if event and event["trigger"]["type"] == "previous_event_applied" and not window:
            self.replay.apply(event)
            return {"event": event["event_id"], "type": event["type"]}
        item = self.store.row("select * from inbox where status='pending' order by id limit 1")
        if item:
            return self.work(item)
        if event and self.replay.ready(event):
            self.replay.apply(event)
            return {"event": event["event_id"], "type": event["type"]}
        if event:
            return {"stuck": event["event_id"], "waiting_for": event["trigger"]}
        return None

    def play(self, steps=200, on_step=None, until=None):
        """Run to the end, or until this many events have been applied and their work is finished."""
        log = []
        for _ in range(steps):
            if until and self.replay.cursor >= until and not self.store.row("select 1 from inbox where status in ('pending','working')"):
                return log
            done = self.advance()
            if done is None or "stuck" in done or done.get("status") == "failed":
                return log + ([done] if done else [])
            log.append(done)
            if on_step:
                on_step(done)
        return log

    def work(self, item):
        restarts = 0
        while True:
            worker = subprocess.Popen([sys.executable, "-m", "munshi.worker", str(self.store.path)], cwd=ROOT, env={**self.env, "MUNSHI_SUPERVISED": "1"},
                                      stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
            self.store.run("update inbox set status='working', pid=? where id=?", worker.pid, item["id"])
            killed = self._watch(worker)
            errors = worker.stderr.read().decode("utf-8", "replace")[-600:]
            worker.stderr.close()
            worker.stdin.close()
            row = self.store.row("select * from inbox where id=?", item["id"])
            if row["status"] in ("done", "failed"):
                return {"item": item["id"], "kind": item["kind"], "status": row["status"], "restarts": restarts, "result": row["result"]}
            restarts += 1
            if restarts > 3:
                self.store.run("update inbox set status='failed', result=? where id=?", json.dumps({"outcome": "failed", "answer": "The worker kept stopping."}), item["id"])
                self.store.step("supervisor", "error", "worker", "failed", output=errors)
                return {"item": item["id"], "status": "failed", "restarts": restarts}
            self.store.run("update inbox set status='pending' where id=?", item["id"])
            if not killed:
                self.store.post("restart", "The worker stopped unexpectedly and was replaced", "system", body={"detail": errors})

    def _watch(self, worker):
        while worker.poll() is None:
            fired = [f for f in self.store.get("faults", []) if f["fired"] and not f.get("restarted")]
            event = self.replay.next()
            planned = event and event["type"] == "worker_restart"
            if fired and (planned or self.store.get("kill_on_fault")):
                worker.kill()
                worker.wait()
                self.store.run("update runs set status='interrupted', finished=? where status='running'", time.time())
                if planned:
                    self.replay.apply(event)
                else:
                    self.store.post("restart", "Worker process killed and replaced", "system")
                self.store.set("faults", [{**f, "restarted": True} if f["fired"] else f for f in self.store.get("faults", [])])
                self.store.set("killed_at", time.time())
                return True
            time.sleep(0.05)
        return False
