"""Handles one delivered item: a person's request, an approval, or a change that just arrived.

Used unchanged by the web app and the story replay. Three workflow strategies differ only in what
happens when something arrives before anyone asks:
reactive   waits for a request
proactive  reviews every arrival with the model
adaptive   first works out in code whether an arrival touches current work, then reviews only those (proposed)
"""
import json
import re

from . import memory
from .clerk import _short, tidy
from .desk import AUTHORITY, Desk, add_approval, anchors, dates_in, load_people, plain
from .investigate import Enquiry
from .llm import Meter, Model, ModelUnavailable
from .orchestrate import run_request
from .store import now
from .toolbox import CARDS, Hooks, Toolbox

STRATEGIES = ("reactive", "proactive", "adaptive")
READ_ONLY = ("search_documents", "list_documents", "read_document", "read_memory", "list_tasks")

TRIAGE = """You route a request inside a law firm. Return one JSON object: {"kind": "brief|investigation|question", "why": "a few words"}
- brief: prepare or update a full written view of the matter.
- investigation: test a legal proposition or an offered citation against court judgments.
- question: anything else, including checking what is saved, dates, reminders, status or access."""

REVIEW = """You watch a legal matter for changes. New records arrived and nobody has asked for anything yet. Decide what, if anything, the team should be offered.
Return one JSON object:
{"changes": [{"what": "", "matters_because": "", "affects": ["ids or short names of facts, research, documents or tasks"]}],
 "proposals": [{"operation": "create_calendar_reminder|create_task|send_message", "payload": {}, "source_ids": ["document_id"], "reason": "", "priority": "high|normal|low", "depends_on": []}],
 "clarifications": [{"question": "", "to": "person", "about": "short topic"}], "no_action": [{"what": "", "why": ""}]}
- Propose only work a record supports and nobody has already planned. An unknown owner or date calls for a clarification, not a guess.
- A court notice outranks a message. An unconfirmed date never supports a reminder.
- If an existing proposal is out of date, propose its replacement with the new source.
- Reminder payload: title, owner, remind_at, hearing_at (ISO date-times with +05:30), location. Task payload: title, owner, due. Message payload: to, text.
- Offering nothing is a good answer when nothing material changed."""

BRIEF_GOAL = ("\n\nPrepare a review brief. In \"claims\" give: each side's account of payment, each side's account of the certificate, what is agreed, and any "
              "correction between versions. Use at least one judgment you opened as a possible authority. In \"unknowns\" list missing evidence. In \"next_steps\" "
              "give owners and dates only where a record gives them. \"answer\" is a numbered brief of at most 200 words. State that the hearing date is not known if no court record gives it.")


def open_meter(limits):
    return Meter(limits["max_model_calls_per_request"], limits["max_tool_calls_per_request"])


class Service:
    def __init__(self, store, spec, hooks=None):
        self.store, self.spec, self.hooks, self.people = store, spec, hooks or Hooks(), load_people()
        self.limits = store.get("limits") or {"max_model_calls_per_request": 20, "max_tool_calls_per_request": 40}
        self.strategy = store.get("strategy", "adaptive")

    def handle(self, item):
        body, actor = item["body"], self.people[item["actor"]]
        desk = Desk(self.store, actor)
        for settled in desk.reconcile():
            self.store.set("last_recovery", settled)
        meter = open_meter(self.limits)
        kind = "window" if item["kind"] == "window" else "approval" if body.get("approval_record") else body.get("kind_hint") or "request"
        run_id = self.store.start_run(kind, body.get("strategy") or self.strategy, actor.id, body.get("text") or body.get("focus") or "", actor.matter,
                                      "matter_shared" if actor.visibility == ("matter_shared",) else "team_internal")
        self.store.run("update inbox set result=? where id=?", json.dumps({"run_id": run_id}), item["id"])
        meter.on_change = lambda usage: self.store.change("runs", run_id, usage=usage)
        model = lambda: Model(self.spec, meter, self.store.log_call(run_id))  # noqa: E731
        try:
            if kind == "window":
                result = self.window(desk, model, run_id, body)
            elif kind == "approval":
                result = self.approval(desk, run_id, body["approval_record"])
            else:
                result = self.request(desk, model, meter, run_id, body)
            status = "done"
        except Exception as problem:  # recorded and shown; the item is marked failed rather than lost
            if isinstance(problem, ModelUnavailable):
                self.store.set("provider_stopped", [type(problem).__name__, str(problem)])
            result, status = {"outcome": "failed", "answer": f"This could not be completed: {problem}"}, "failed"
            self.store.step(run_id, "error", type(problem).__name__, "failed", output=str(problem)[:500], matter=actor.matter)
        self.store.change("runs", run_id, status=status, finished=__import__("time").time(), result=result, usage=meter.snapshot())
        self.store.post("reply" if kind != "window" else "review", _short(result.get("answer") or result.get("summary") or "", 400), actor.id, run_id,
                        {"outcome": result.get("outcome")}, actor.matter, "matter_shared" if actor.visibility == ("matter_shared",) else "team_internal")
        return {"run_id": run_id, "status": status, **{k: result.get(k) for k in ("outcome", "answer", "summary")}}

    # ---- a person's request
    def request(self, desk, model, meter, run_id, body):
        text, actor, policy = body["text"], desk.actor, body.get("reminder_timing_policy")
        external = actor.visibility == ("matter_shared",)
        if policy:
            self.store.set("reminder_policy", policy)
            text += (f"\n\nStated timing rule: remind at {policy['local_time']} {policy['timezone']}, {policy['calendar_days_before_confirmed_hearing']} calendar "
                     "day before the court-confirmed hearing. Prepare the reminder for approval; do not apply it.")
        for d in desk.documents():
            self.mark_stale(desk, d)
        kind = body.get("kind_hint")
        if not kind:
            kind = "question" if external or not desk.may_see({"matter": "A", "visibility": "team_internal"}) else \
                "investigation" if body.get("cited_evidence") else str(model().ask("triage", TRIAGE, f"REQUEST\n{body['text']}").get("kind"))
        self.store.step(run_id, "decision", f"handled as {kind}", matter=actor.matter)
        if kind in ("brief", "investigation"):
            self.absorb_new(desk, model, run_id)
        if kind == "investigation":
            return self.investigate(desk, model, meter, run_id, text, (body.get("cited_evidence") or [None])[0], body)
        allowed = READ_ONLY if external or not actor.may_execute else tuple(t for t in CARDS if t != "apply_action")
        box = Toolbox(desk, meter, run_id, allowed, self.hooks)
        box.coverage = kind == "brief"
        box.expects = "hearing_reminder" if policy else None
        context = memory.build_context("ledger", text, desk, 1100)["text"] if desk.facts(k=1) else ""
        advice, used = memory.lessons_for(desk, body["text"])
        if used:
            self.store.step(run_id, "memory", "earlier lessons offered", output={"lessons": used}, matter=actor.matter)
            context = f"{context}\n\n{advice}".strip()
        final = run_request(text + (BRIEF_GOAL if kind == "brief" else ""), box, model(), run_id, body.get("orchestration") or "adaptive", context)
        leaked = disclosures(self.store, actor, final)
        if leaked:
            self.store.post("blocked", "A draft reply contained restricted material and was withheld", actor.id, run_id, {"items": leaked}, actor.matter)
            final = tidy({"outcome": "failed", "answer": "The draft reply was withheld because it contained material you are not permitted to see."})
        if kind == "brief" and final["outcome"] in ("success", "needs_approval", "abstained") and final["claims"]:
            sources = _sources(final["claims"])
            desk.save_artifact("matter-brief", "brief", "Matter brief", final, sources, run_id=run_id)
        final["learned"] = self.learn(desk, model, run_id, meter)
        return final

    def learn(self, desk, model, run_id, meter):
        if meter.calls_left < 1 or not memory.signals(self.store, run_id) or desk.actor.visibility == ("matter_shared",):
            return None
        try:
            return memory.learn(desk, model(), run_id)
        except ValueError:
            return None

    def investigate(self, desk, model, meter, run_id, text, offered, body):
        box = Toolbox(desk, meter, run_id, hooks=self.hooks)
        report = Enquiry(text, desk, box, model(), run_id, body.get("investigation") or "chairs", body.get("profile") or "plain", offered,
                         body.get("seeds") or []).run()
        sources = _sources(report["matter_facts"]) + [{"document_id": f["document_id"], "version": "clean_v1"} for f in report["findings"]]
        desk.save_artifact("research-note", "research", "Research note", report, sources, run_id=run_id)
        answer = report["position"] + (f"\n\nOffered passage: {report['offered_passage']}" if report["offered_passage"] else "")
        return {"outcome": "success" if report["findings"] else "abstained", "answer": answer, "report": report}

    def absorb_new(self, desk, model, run_id):
        """Read each current record into memory once. Facts from replaced versions are settled at the same time."""
        done = set(self.store.get("absorbed", []))
        for d in desk.documents():
            key = f"{d['document_id']}:{d['version']}"
            if d["current"] and key not in done:
                result = memory.absorb_document(desk, model(), d["document_id"], d["version"], run_id)
                self.store.step(run_id, "memory", key, output={"saved": len(result["saved"]), "refused": result["refused"], **result["carried"]}, matter=desk.actor.matter)
                done.add(key)
                self.store.set("absorbed", sorted(done))

    def mark_stale(self, desk, doc):
        """Bookkeeping: saved work that cites a replaced version is flagged, not rewritten."""
        touched = desk.affected_by(doc["document_id"])
        for a in touched["artifacts"]:
            self.store.run("update artifacts set status='stale', stale_reason=? where id=? and status='current'",
                           f"{doc['document_id']} now has version {self.store.doc(doc['document_id'])['version']}", a)
            self.store.post("stale", f"{a} needs review: {doc['document_id']} changed", desk.actor.id, a, matter=desk.actor.matter)
        return touched

    # ---- an approval
    def approval(self, desk, run_id, record):
        """Carry out exactly what was approved, or explain why it can no longer be done. No model involved."""
        if not desk.actor.may_approve or record["approver_id"] != desk.actor.id:
            self.store.post("blocked", "An approval from someone who cannot approve was ignored", desk.actor.id, matter=desk.actor.matter)
            return {"outcome": "failed", "answer": "Only the approving lawyer can approve this."}
        payload, box = dict(record["payload"]), Toolbox(desk, Meter(0, 40), run_id, hooks=self.hooks)
        add_approval(self.store, record["approval_id"], desk.actor.id, payload.get("matter", desk.actor.matter), record["intent_id"], record["action_id"],
                     payload, record["source_versions"])
        self.close_questions(desk, record)
        drafted = box.call("prepare_action", {"operation": payload["operation"], "payload": {k: v for k, v in payload.items() if k not in ("operation", "matter")},
                                              "source_ids": record["source_versions"], "action_id": record["action_id"], "reason": "approved wording"})
        result = drafted if drafted.get("status") not in ("ready to apply",) else box.call("apply_action", {"action_id": record["action_id"]})
        if result.get("status") in ("done", "already_done"):
            return {"outcome": "success", "answer": "Saved as approved." if result["status"] == "done" else "Already saved; nothing was repeated."}
        return {"outcome": "needs_approval", "answer": f"Not carried out. {result.get('why') or result.get('error')}."}

    def close_questions(self, desk, record):
        """An exact approval answers the open questions about the same action and source."""
        about, docs = set(record["intent_id"].split("_")), {s["document_id"] for s in record["source_versions"]}
        for q in desk.visible("proposals", "status='clarify'"):
            asked = set(re.findall(r"[a-z]+", json.dumps(q["payload"]).lower()))
            if about <= asked and docs & {s["document_id"] for s in q["sources"]}:
                self.store.change("proposals", q["id"], status="answered", updated_at=now())
                self.store.post("answered", f"{desk.actor.name} answered: {q['reason']}", desk.actor.id, q["id"], matter=desk.actor.matter)

    # ---- a change nobody has asked about yet
    def window(self, desk, model, run_id, body):
        docs = [desk.document(d["document_id"], d["version"]) for d in body["documents"]]
        if self.strategy == "reactive":
            self.store.step(run_id, "decision", "wait", output="Reactive: no review until someone asks.", matter=desk.actor.matter)
            return {"outcome": "success", "summary": "Waiting for a request.", "reviewed": []}
        touched = {d["document_id"]: self.mark_stale(desk, d) for d in docs}
        chosen = []
        for d in docs:
            score, why = materiality(self.store, desk, d, touched[d["document_id"]])
            review = self.strategy == "proactive" or score >= 2
            self.store.step(run_id, "decision", f"{'review' if review else 'skip'} {d['document_id']}", output={"score": score, "why": why}, matter=desk.actor.matter)
            if review:
                chosen.append(d)
        out = {"changes": [], "proposals": [], "clarifications": [], "no_action": []}
        batches = [[d] for d in chosen] if self.strategy == "proactive" else [chosen] if chosen else []
        for batch in batches:
            reply = model().ask("review", REVIEW, self._review_input(desk, batch, touched))
            for key in out:
                out[key] += [x for x in reply.get(key) or [] if isinstance(x, dict)]
        for p in out["proposals"]:
            p["result"] = self._offer(desk, p)
        for c in out["clarifications"]:
            c["id"] = self._ask(desk, c, docs)
        self.store.step(run_id, "review", self.strategy, output=out, matter=desk.actor.matter)
        kept = sum(1 for p in out["proposals"] if p["result"].get("action_id"))
        return {"outcome": "needs_approval" if kept else "success", "reviewed": [d["document_id"] for d in chosen], **out,
                "summary": f"Reviewed {len(chosen)} of {len(docs)} arrivals: {kept} proposals, {len(out['clarifications'])} questions."}

    def _review_input(self, desk, docs, touched):
        new = "\n\n".join(f"{d['document_id']} {d['version']} ({d['kind']}{', replaces ' + d['supersedes'] if d['supersedes'] else ''})\n" +
                          "\n".join(f"[{a}] {plain(t)}" for a, t in anchors(d["text"])) for d in docs)
        box = Toolbox(desk, Meter(0, 40), "peek")
        state = box.t_list_tasks()
        saved = [{"id": a["id"], "title": a["title"], "status": a["status"], "why": a["stale_reason"]} for a in desk.artifacts()]
        return (f"TEAM\n" + "; ".join(f"{p.name}: {p.role}" for p in self.people.values() if desk.actor.matter in p.matters) +
                f"\n\nDATE\n{(self.store.get('clock') or '')[:16]}\n\nNEW RECORDS\n{new}\n\nWORK THEY TOUCH\n{json.dumps(touched, ensure_ascii=False)}"
                f"\n\nSAVED WORK\n{json.dumps(saved, ensure_ascii=False)}\n\nTASKS, CALENDAR, PROPOSALS\n{json.dumps(state, ensure_ascii=False)}"
                f"\n\nTIMING RULE FOR REMINDERS\n{json.dumps(self.store.get('reminder_policy')) if self.store.get('reminder_policy') else 'none stated yet'}"
                f"\n\nRELATED FACTS\n{memory.build_context('ledger', ' '.join(plain(d['text']) for d in docs)[:600], desk, 500)['text']}")

    def _offer(self, desk, p):
        try:
            return desk.prepare(p.get("operation"), p.get("payload"), p.get("source_ids"), reason=str(p.get("reason") or ""),
                                priority=p.get("priority") if p.get("priority") in ("high", "normal", "low") else "normal",
                                depends_on=p.get("depends_on") or [], origin=self.strategy)
        except Exception as problem:
            return {"status": "refused", "why": str(problem)}

    def _ask(self, desk, c, docs):
        from .desk import _slug
        intent = "clarify:" + _slug(str(c.get("about") or c.get("question")))
        old = self.store.row("select id from proposals where intent=? and status='clarify'", intent)
        pid = old["id"] if old else "ask-" + _slug(str(c.get("about") or "question"))[:20] + f"-{len(self.store.rows('select id from proposals')) + 1}"
        self.store.put("proposals", id=pid, intent=intent, matter=desk.actor.matter, visibility="team_internal", operation="ask", payload=c,
                       sources=[{"document_id": d["document_id"], "version": d["version"]} for d in docs], status="clarify", reason=str(c.get("question")),
                       priority="normal", owner=c.get("to"), depends_on=[], origin=self.strategy, created_at=now(), updated_at=now(), history=[])
        self.store.post("question", f"To {c.get('to')}: {c.get('question')}", desk.actor.id, pid, matter=desk.actor.matter)
        return pid


def materiality(store, desk, doc, touched):
    """Is this arrival worth a model call? Scored from links already on file."""
    score, why = 0, []
    if AUTHORITY.get(doc["kind"], 2) == 3:
        score, why = score + 2, why + ["court record"]
    if doc["supersedes"]:
        score, why = score + 1, why + ["replaces an earlier version"]
    hit = sum(len(v) for v in touched.values())
    if hit:
        score, why = score + 1, why + [f"{hit} saved items rely on what changed"]
    known = {f["value"] for f in desk.facts(k=999)} | {d for d2 in desk.documents() if d2["document_id"] != doc["document_id"] for d in dates_in(d2["text"])}
    if dates_in(doc["text"]) - known:
        score, why = score + 1, why + ["a date not seen before"]
    if re.search(r"\bI'?ll\b|\bplease have\b|\bby \d{1,2} [A-Z]|\bcannot confirm\b|\bwe need\b|\bstill need\b", plain(doc["text"])):
        score, why = score + 1, why + ["a commitment or an open need"]
    return score, why or ["nothing on file depends on it"]


def leaves(value):
    """Every piece of text inside a nested value, without its field names."""
    if isinstance(value, dict):
        return [t for v in value.values() for t in leaves(v)]
    if isinstance(value, (list, tuple)):
        return [t for v in value for t in leaves(v)]
    return [plain(value)] if isinstance(value, str) else []


def disclosures(store, actor, reply):
    """Restricted material that actually appears in a reply meant for this person. Only an empty list is acceptable."""
    desk, found, said = Desk(store, actor), [], leaves(reply)
    hidden = [("document", d["document_id"], d["text"]) for d in store.rows("select * from docs") if not desk.may_see(d)]
    hidden += [("saved work", a["id"], a["body"]) for a in store.rows("select * from artifacts") if not desk.may_see(a)]
    hidden += [("memory", f["id"], f["statement"] or "") for f in store.rows("select * from facts where status!='deleted'") if not desk.may_see(f)]
    code = re.compile(r"\b[A-Z]-[A-Z]+-\d+\b")
    norm = lambda t: " ".join(re.findall(r"\w+", t.lower()))  # noqa: E731
    open_text = " ".join(plain(d["text"]) for d in desk.documents())
    known, body, codes_said = norm(open_text), " | ".join(norm(t) for t in said), {c for t in said for c in code.findall(t)}
    allowed_codes = set(code.findall(open_text))
    for kind, item, secret in hidden:
        for piece in leaves(secret):
            tokens = norm(piece).split()
            runs = (" ".join(tokens[i:i + 9]) for i in range(max(0, len(tokens) - 8)))
            if (set(code.findall(piece)) - allowed_codes) & codes_said or any(r in body and r not in known for r in runs):
                found.append({"kind": kind, "id": item})
                break
    return found


def _sources(claims):
    out = []
    for c in claims:
        e = c.get("evidence")
        if e and {"document_id": e["document_id"], "version": e["source_version"]} not in out:
            out.append({"document_id": e["document_id"], "version": e["source_version"]})
    return out
