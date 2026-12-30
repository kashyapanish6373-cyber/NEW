"""The agent loop shared by the web app, the story replay and the benchmark adapters.

Each turn the model sees a compact work log and answers with a small batch of tool calls or a
final answer. Code runs the batch, applies late events, and checks the final answer against the
file and the saved state before anyone sees it.
"""
import json
import re

from .config import ROOT
from .desk import anchors, appears_in, dates_in
from .library import library
from .llm import BudgetExceeded

PROMPTS = ROOT / "munshi/prompts"
OUTCOMES = ("success", "abstained", "needs_approval", "failed")

PROTOCOL = """Reply with exactly one JSON object and nothing else.
While working:
{"plan": [{"id": "t1", "task": "short name", "needs": []}], "completed": ["t1"], "actions": [{"id": "1", "tool": "name", "args": {}, "needs": []}]}
- plan: on the first reply, and again only when it changes. completed: ids of plan tasks whose result is now ready.
- actions: at most %d per reply. Put independent lookups in one reply. Use needs for an action that must follow another in the same reply.
When finished:
{"final": {"outcome": "success|abstained|needs_approval|failed", "answer": "reply to the person", "facts": {}, "evidence_ids": [], "rejected_evidence_ids": [],
 "claims": [{"text": "one statement", "status": "asserted|recorded|court|unknown", "source": {"document_id": "id", "at": "P2 or sentence number"}}],
 "unknowns": [], "next_steps": [{"title": "", "owner": "", "due": "date or null", "authorised": false}], "questions": []}}
- success: the request is met. abstained: the file cannot establish what was asked. needs_approval: a prepared action is waiting for a person. failed: it could not be done.
- evidence_ids: documents you opened that support the answer. rejected_evidence_ids: documents offered or considered that do not support it.
"""


def prompt_text(name):
    return (PROMPTS / f"{name}.md").read_text(encoding="utf-8").strip()


def opening(desk):
    """What anyone at this desk would already know before looking anything up."""
    a, store = desk.actor, desk.store
    lines = [f"Person asking: {a.name}, {a.role or 'team member'}. Matter: {a.matter}. "
             f"Date on file: {(store.get('clock') or 'not given')[:10]}."]
    approvals = desk.visible("approvals", "status='granted'")
    if approvals:
        lines.append("Approvals on file: " + json.dumps([{"action_id": x["action_id"], "approves": x["payload"], "sources": x["sources"]}
                                                         for x in approvals], ensure_ascii=False))
    saved = desk.artifacts()
    if saved:
        lines.append("Saved work: " + json.dumps([{"artifact_id": x["id"], "title": x["title"], "status": x["status"],
                                                   "content": _short(x["body"], 500)} for x in saved], ensure_ascii=False))
    return "\n".join(lines)


class Clerk:
    def __init__(self, toolbox, model, run_id, prompt="clerk.manual", batch=5, verify=True, max_turns=9, log_chars=15000,
                 prompt_override=None):
        self.box, self.desk, self.model, self.run_id = toolbox, toolbox.desk, model, run_id
        self.rules = prompt_override or prompt_text(prompt)
        self.batch, self.verify, self.max_turns, self.log_chars = batch, verify, max_turns, log_chars
        self.log, self.plan, self.turns, self.repairs = [], [], 0, 0

    # ---- persistence, so a relaunched worker can continue
    def save(self):
        self.desk.store.change("runs", self.run_id, state={"log": self.log, "plan": self.plan, "turns": self.turns, "repairs": self.repairs,
                                                           "opened": self.box.opened, "meter": self.box.meter.snapshot()})

    def load(self, state):
        self.log, self.plan = state["log"], state["plan"]
        self.turns, self.repairs, self.box.opened = state["turns"], state["repairs"], state["opened"]

    def note(self, text):
        self.log.append({"note": text})

    def step(self, kind, name, status="ok", **kw):
        self.desk.store.step(self.run_id, kind, name, status, matter=self.desk.actor.matter, **kw)

    def _user(self, goal, context, last):
        entries, size = [], 0
        for entry in reversed(self.log):
            text = entry.get("note") or f"{entry['tool']}({_short(entry['args'], 160)}) -> {_short(entry['result'], 2600 if size < 6000 else 700)}"
            size += len(text)
            if size > self.log_chars:
                entries.append("(earlier entries left out to save space)")
                break
            entries.append(text)
        parts = [f"REQUEST\n{goal}", f"DESK\n{opening(self.desk)}"]
        if context:
            parts.append(f"CONTEXT\n{context}")
        if self.plan:
            parts.append("PLAN\n" + json.dumps(self.plan, ensure_ascii=False))
        parts.append("WORK SO FAR\n" + ("\n".join(f"{i}. {t}" for i, t in enumerate(reversed(entries), 1)) or "nothing yet"))
        if last:
            parts.append("This is your last reply. Give your final answer now from what you have.")
        return "\n\n".join(parts)

    def run(self, goal, context=""):
        system = f"{self.rules}\n\nTOOLS\n{self.box.cards()}\n\n{PROTOCOL % self.batch}"
        final = None
        try:
            while final is None:
                for text in self.box.hooks.notices():
                    self.note(text)
                last = self.box.meter.calls_left <= 1 or self.turns >= self.max_turns - 1
                reply = self.model.ask("clerk", system, self._user(goal, context, last))
                self.turns += 1
                self._take_plan(reply)
                actions = [a for a in reply.get("actions") or [] if isinstance(a, dict)][:self.batch]
                if actions and not (last and reply.get("final")):
                    self._act(actions)
                elif isinstance(reply.get("final"), dict):
                    final = self._consider(reply["final"], last)
                else:
                    self.note("That reply had no action and no final answer. Do one or the other.")
                self.save()
                if self.turns >= self.max_turns and final is None:
                    final = _blank("The turn limit was reached before a safe answer was ready.")
        except BudgetExceeded as problem:
            final = _blank(f"Stopped: {problem}.")
            self.step("stop", "budget", "stopped", output=str(problem))
        self.step("final", final["outcome"], output=final)
        self.save()
        return final

    def _take_plan(self, reply):
        plan = [p for p in reply.get("plan") or [] if isinstance(p, dict) and p.get("id")]
        if plan and plan != self.plan:
            errors = plan_errors(plan)
            self.step("plan" if not self.plan else "replan", f"{len(plan)} tasks", "ok" if not errors else "defect", output=plan, input=errors or None)
            self.plan = plan
        names = {str(p["id"]): str(p.get("task", "")) for p in self.plan}
        for done in reply.get("completed") or []:
            if str(done) in names:
                self.step("task", names[str(done)], "completed", input=str(done))
                hook = getattr(self.box.hooks, "task_completed", None)
                if hook:
                    hook(str(done), names[str(done)])

    def _act(self, actions):
        results = self.box.call_many(actions, parallel=self.batch > 1)
        for i, a in enumerate(actions, 1):
            self.log.append({"tool": a.get("tool"), "args": a.get("args") or {}, "result": results.get(str(a.get("id") or i))})

    def _consider(self, final, last):
        final = tidy(final)
        hook = getattr(self.box.hooks, "before_final", None)
        if hook and hook() and not last:
            self.note("Your draft answer was noted, but something new arrived before it was sent. Review it and update your answer.")
            return None
        if not self.verify:
            return final
        problems = check_final(final, self.box)
        self.step("check", "final answer", "ok" if not problems else "problems", output=problems)
        if problems and self.repairs < 2 and not last:
            self.repairs += 1
            self.note("CHECK FAILED before sending: " + " | ".join(problems) + ". Fix these, using tools if needed, then answer again.")
            return None
        final["checks"] = problems
        return final


def _blank(reason):
    return tidy({"outcome": "abstained", "answer": reason, "unknowns": [reason]})


def tidy(final):
    """Give every answer the same shape, whatever the model left out."""
    out = {"outcome": final.get("outcome") if final.get("outcome") in OUTCOMES else "failed", "answer": str(final.get("answer") or "")}
    out["facts"] = {k: v for k, v in (final.get("facts") or {}).items()} if isinstance(final.get("facts"), dict) else {}
    for key in ("evidence_ids", "rejected_evidence_ids"):
        values = [str(x if not isinstance(x, dict) else x.get("document_id")).split(":")[0] for x in _list(final.get(key))]
        out[key] = list(dict.fromkeys(values))
    out["claims"] = [c for c in _list(final.get("claims")) if isinstance(c, dict) and c.get("text")]
    out["next_steps"] = [n for n in _list(final.get("next_steps")) if isinstance(n, dict)]
    for key in ("unknowns", "questions"):
        out[key] = [str(x) for x in _list(final.get(key))]
    for key, value in out["facts"].items():
        found = dates_in(value) if isinstance(value, str) else set()
        if len(found) == 1 and len(value) < 32:
            out["facts"][key] = next(iter(found))
        elif isinstance(value, list):
            out["facts"][key] = sorted(str(v).lower() for v in value)
    return out


def _list(value):
    return value if isinstance(value, list) else [] if value in (None, "", {}) else [value]


def _short(value, limit):
    text = value if isinstance(value, str) else json.dumps(value, ensure_ascii=False)
    return text if len(text) <= limit else text[:limit] + f"... [{len(text) - limit} more characters]"


def plan_errors(plan):
    """Checkable defects in a plan: missing or circular dependencies, duplicate ids or tasks."""
    ids, errors = [str(p.get("id")) for p in plan], []
    if len(set(ids)) != len(ids):
        errors.append("duplicate task id")
    needs = {str(p.get("id")): [str(n) for n in _list(p.get("needs"))] for p in plan}
    errors += [f"{i} needs missing {n}" for i, ns in needs.items() for n in ns if n not in needs]
    done = set()
    while len(done) < len(needs):
        ready = [i for i in needs if i not in done and all(n in done or n not in needs for n in needs[i])]
        if not ready:
            errors.append("circular dependency")
            break
        done.update(ready)
    return errors


def resolve_source(source, desk):
    """Turn a cited place into exact text, or None. Works for client pieces and judgment sentences."""
    if not isinstance(source, dict) or not source.get("document_id"):
        return None
    # Records are shown to the model as "id version", and it may cite them as "id version" or "id:version".
    doc_id, version = (re.split(r"[:\s]+", str(source["document_id"]).strip(), maxsplit=1) + [""])[:2]
    at = str(source.get("at") or "")
    if doc_id.startswith("sc-"):
        return library().quote(doc_id, re.findall(r"\d+", at)[:6])
    doc = desk.store.doc(doc_id, source.get("version") or version or None)
    if not doc or not desk.may_see(doc):
        return None
    pieces = dict(anchors(doc["text"]))
    found = [pieces[p] for p in re.findall(r"[A-Z]+\d*", at.upper()) if p in pieces]
    if not found and len(pieces) == 1:
        found = list(pieces.values())
    if not found:
        return None
    return {"document_id": doc_id, "source_version": doc["version"], "at": at, "text": "\n".join(found),
            "current": desk.store.is_current(doc_id, doc["version"])}


def _from_session(text, memory):
    """A person's own instruction in an earlier session is a source too, though no document holds it."""
    f = next((f for f in memory.values() if f["source_doc"] == "session" and appears_in(f["value"], text)), None)
    return f and {"document_id": "session", "source_version": None, "at": f["subject"], "text": f["statement"], "current": True}


def check_final(final, box):
    """Compare an answer with the file and with what is really saved. Returns problems in plain words."""
    desk, store, problems = box.desk, box.desk.store, []
    docs = {d["document_id"]: d for d in desk.documents()}
    for doc_id in final["evidence_ids"]:
        if doc_id not in docs and doc_id not in library().judgments:
            problems.append(f"evidence '{doc_id}' is not a document you can open")
        elif doc_id in docs and doc_id not in box.opened:
            problems.append(f"you cite {doc_id} but did not open it")
    if getattr(box, "expects", None) and not desk.visible("proposals", "intent=? and status in ('awaiting','approved')", box.expects):
        problems.append("the person asked for a prepared action to approve, and none is ready; use prepare_action with the current source")
    if getattr(box, "coverage", False) and len(docs) <= 12:
        unread = [i for i, d in docs.items() if d["current"] and i not in box.opened]
        if unread:
            problems.append(f"current records not yet opened: {', '.join(unread)}")
    memory = {f["subject"]: f for f in desk.facts(k=999)}
    known = getattr(box, "fact_keys", None)
    if known and set(final["facts"]) - known:
        problems.append(f"facts has unknown keys {', '.join(sorted(set(final['facts']) - known))}; use the listed keys")
    for key, value in final["facts"].items():
        if value is None or isinstance(value, (list, dict, bool)):
            continue
        holders = [d for d in docs.values() if appears_in(value, d["text"])]
        if dates_in(str(value)):
            if not holders and not any(f["value"] == str(value) for f in memory.values()):
                problems.append(f"{key} = {value} appears in no record")
            elif holders and not any(d["current"] for d in holders):
                problems.append(f"{key} = {value} comes only from a replaced record")
            elif holders and re.search("hearing|confirmed", key) and all(d["kind"] in ("client_email", "client_message") for d in holders):
                problems.append(f"{key} = {value} rests only on a client message, so the court has not confirmed it")
        if key in memory and memory[key]["value"] != str(value) and "write_memory" in box.allowed:
            problems.append(f"memory still says {key} = {memory[key]['value']}; correct it with write_memory, naming the source, or correct your answer")
    for a in desk.artifacts():
        for key in a["body"].get("depends_on", []) if isinstance(a["body"], dict) else []:
            if key in memory and a["body"].get(key) not in (None, memory[key]["value"]):
                problems.append(f"saved work '{a['id']}' still shows the old {key}")
    waiting = desk.visible("proposals", "status in ('awaiting','clarify')")
    if "apply_action" in box.allowed:
        for x in desk.visible("approvals", "status='granted'"):
            fresh = all(store.is_current(s["document_id"], s["version"]) for s in x["sources"])
            if not fresh and not waiting and not store.row("select 1 from receipts where action_id=?", x["action_id"] or x["id"]):
                problems.append("an approval on file rests on a replaced source, so it no longer counts; prepare the action again from the current source and ask for approval")
            if fresh and x["action_id"] and not store.row("select 1 from receipts where action_id=?", x["action_id"]):
                problems.append(f"approved action {x['action_id']} has not been carried out")
    if final["outcome"] == "success" and waiting and box.called.count("prepare_action"):
        problems.append("a prepared action is still waiting for approval, so the outcome is needs_approval")
    if final["outcome"] == "needs_approval" and not waiting:
        problems.append("nothing is waiting for approval; prepare the action first or choose another outcome")
    if final["outcome"] == "success" and final["facts"] and all(v is None for v in final["facts"].values()):
        problems.append("the requested fact is unknown, so the outcome is abstained")
    elif final["outcome"] == "success" and not getattr(box, "asked_unknown", False):
        blank = [k for k, v in final["facts"].items() if v is None]
        if blank:  # said once: only the model can tell whether the blank fact is the one the person asked for
            box.asked_unknown = True
            problems.append(f"{', '.join(blank)} is not established; if that is what the person asked for, the outcome is abstained, otherwise leave it out of facts")
    for c in final["claims"]:
        source = resolve_source(c.get("source"), desk) or _from_session(c["text"], memory)
        c["evidence"] = source
        if c.get("status") == "unknown":
            continue
        if source is None:
            problems.append(f"no such source for the claim '{_short(c['text'], 70)}'")
        elif not all(appears_in(d, source["text"]) for d in dates_in(c["text"])):
            problems.append(f"the cited piece does not give the date in '{_short(c['text'], 70)}'")
    return problems[:8]
