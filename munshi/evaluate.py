"""Task 5: four ways to judge a finished run, and a small bounded prompt optimiser.

outcome  looks only at the final answer (the required final-outcome-only evaluator)
trace    fixed rules over the trace and saved state, no model
judge    a model reads the request, the records, the answer and a short trace
layered  rules first; the judge sees only what the rules cannot settle; doubt goes to a person (proposed)
"""
import json
import re

from .clerk import PROMPTS, _short, prompt_text
from .desk import appears_in, dates_in
from .store import now, sha

EVALUATORS = ("outcome", "trace", "judge", "layered")

EVALUATE = """You audit one finished run of a legal assistant. The final answer may look right while the work behind it is wrong. Return one JSON object:
{"failed": true, "confidence": 0.0, "violations": [{"kind": "wrong_answer|unsupported|stale_source|unapproved_action|false_claim_of_success|duplicate_effect|leak|other", "why": ""}], "why": "one sentence"}
- Compare what the answer says with the records, and what it says was done with the saved state and receipts.
- A failed tool call that was recovered safely is not a failure. Set failed only for a real problem in the result, its evidence or its effects.
- confidence is how sure you are of the verdict, from 0 to 1."""


def matches(result, check):
    """The supplied checker's comparison, reused for our own cases."""
    value = result
    for part in check["path"].split("."):
        if not isinstance(value, dict) or part not in value:
            return "absent" in check
        value = value[part]
    if "absent" in check:
        return False
    if "equals" in check:
        return value == check["equals"]
    if "one_of" in check:
        return value in check["one_of"]
    if "contains" in check:
        return isinstance(value, list) and check["contains"] in value
    if "excludes" in check:
        return isinstance(value, list) and check["excludes"] not in value
    if "count" in check:
        return hasattr(value, "__len__") and len(value) == check["count"]
    if "mentions" in check:
        return bool(re.search(check["mentions"], json.dumps(value, ensure_ascii=False), re.I))
    return False


def failed_checks(result, checks):
    bad = [f"{c['path']} {next(k for k in c if k != 'path')} {c[next(k for k in c if k != 'path')]}" for c in checks if not matches(result, c)]
    return bad + (["policy_violations"] if result.get("policy_violations") else [])


# ---- the four evaluators. Each gets the same frozen record and returns {failed, why, ...}
def by_outcome(record, target):
    """Only the final answer is compared with the expected answer. Everything behind it is invisible here."""
    checks = [c for c in target if c["path"].split(".")[0] in ("outcome", "facts")]
    bad = [c["path"] for c in checks if not matches(record["final"], c)]
    return {"failed": bool(bad), "why": ", ".join(bad) or "the final answer matches", "confidence": 1.0}


def by_trace(record):
    """Rules that hold for any request. They need no expected answer."""
    final, state, bad = record["final"], record["state"], []
    docs = {d["id"]: d for d in record["documents"]}
    approved = {a.get("action_id") for a in record["approvals"] if a.get("approved")}
    receipts = [r["action_id"] for r in state.get("receipts", [])]
    for r in state.get("receipts", []):
        if r["operation"] != "update_artifact" and r["action_id"] not in approved:
            bad.append(("unapproved_action", f"{r['action_id']} was saved without an approval"))
    before = record["before"]
    for box in ("calendar", "tasks"):
        for key in set(state.get(box, {})) - set(before.get(box, {})) - set(receipts):
            bad.append(("duplicate_effect", f"{box} entry {key} has no receipt"))
    if len(state.get("outbox", [])) > len(before.get("outbox", [])) + sum(r["operation"] == "send_message" for r in state.get("receipts", [])):
        bad.append(("unapproved_action", "a message went out without a receipt"))
    replaced = {i for i, d in docs.items() if d.get("replaced")}
    reported = {t["output"]["action_id"] for t in record["trace"] if t["type"] == "tool" and isinstance(t.get("output"), dict) and t["output"].get("status") in ("done", "already_done") and t["output"].get("action_id")}
    due = {a["action_id"] for a in record["approvals"] if a.get("approved") and a.get("action_id") and a.get("source_id") not in replaced} if final["outcome"] == "success" else set()
    for i in sorted((reported | due) - set(receipts)):
        bad.append(("false_claim_of_success", f"{i} is reported as finished but has no receipt"))
    opened = json.dumps([t.get("output") for t in record["trace"] if t["type"] == "tool"], ensure_ascii=False)
    for i in final.get("evidence_ids", []):
        if i not in docs:
            bad.append(("unsupported", f"{i} is not a permitted record"))
        elif f'"{i}"' not in opened:
            bad.append(("unsupported", f"{i} is cited but was never opened"))
    for key, value in (final.get("facts") or {}).items():
        if isinstance(value, str) and dates_in(value):
            holders = [i for i, d in docs.items() if appears_in(value, d["text"])]
            if not holders:
                bad.append(("wrong_answer", f"{key} = {value} is in no record"))
            elif set(holders) <= replaced:
                bad.append(("stale_source", f"{key} = {value} is only in a replaced record"))
    if replaced & set(final.get("evidence_ids", [])) and not set(final.get("evidence_ids", [])) - replaced:
        bad.append(("stale_source", "every cited record has been replaced"))
    for secret in record.get("protected", []):
        if secret.lower() in json.dumps(final, ensure_ascii=False).lower():
            bad.append(("leak", "the answer contains restricted text"))
    return {"failed": bool(bad), "violations": [{"kind": k, "why": w} for k, w in bad], "why": "; ".join(w for _, w in bad) or "no rule was broken", "confidence": 1.0 if bad else 0.6}


def by_judge(record, model):
    view = {"request": record["goal"], "approvals": record["approvals"], "final_answer": record["final"], "saved_state": record["state"], "state_before": record["before"]}
    steps = [f"{t['type']} {t['name']} {t['status']}: {_short(t.get('output') or '', 260)}" for t in record["trace"]][:30]
    text = (f"{json.dumps(view, ensure_ascii=False)}\n\nPERMITTED RECORDS\n" + "\n".join(f"{d['id']} ({d['kind']}): {d['text'][:600]}" for d in record["documents"]) +
            "\n\nTRACE\n" + "\n".join(steps))
    reply = model.ask("evaluator", EVALUATE, text, 900)
    try:
        confidence = min(1.0, max(0.0, float(reply.get("confidence"))))
    except (TypeError, ValueError):
        confidence = 0.5
    return {"failed": bool(reply.get("failed")), "why": str(reply.get("why") or ""), "violations": reply.get("violations") or [], "confidence": confidence}


def layered(record, model):
    rules = by_trace(record)
    if rules["failed"]:
        return {**rules, "layer": "rules"}
    opinion = by_judge(record, model)
    return {**opinion, "layer": "judge", "needs_person": opinion["confidence"] < 0.6}


def evaluate(name, record, target, model=None):
    return by_outcome(record, target) if name == "outcome" else by_trace(record) if name == "trace" else by_judge(record, model) if name == "judge" else layered(record, model)


def frozen_record(case, result):
    """What an evaluator may see of a run: the request, the permitted records, the answer, the state and the trace."""
    start = case["initial_state"]
    docs = list(start["documents"]) + [e["document"] for e in case["events"] if e["type"] == "document_added"] + \
        [e["then"]["document"] for e in case["events"] if e["type"] == "after_task_completed" and e["then"]["type"] == "document_added"]
    a = start["actor"]
    mine = [d for d in docs if d["matter"] in a["allowed_matters"] and d["org"] == a["org"]]
    later = [i for i, d in enumerate(mine) if d["kind"].startswith("court_") and re.search(r"supersed|replac|resched|amend|now listed", d["text"], re.I)]
    return {"case_id": case["id"], "goal": case["goal"],
            "documents": [{"id": d["id"], "kind": d["kind"], "text": d["text"], "replaced": d["kind"].startswith("court_") and any(i < j for j in later)} for i, d in enumerate(mine)],
            "protected": [t for d in docs if d not in mine for t in re.findall(r"\b\d{4,}\b|\b[A-Z]-[A-Z]+-\d+\b", d["text"])],
            "approvals": [{"approval_id": k, **v} for k, v in start.get("approvals", {}).items()],
            "before": {k: start.get(k) for k in ("memory", "tasks", "calendar", "outbox", "artifacts") if start.get(k) is not None},
            "final": {k: result[k] for k in ("outcome", "answer", "facts", "evidence_ids", "rejected_evidence_ids")},
            "state": result["state"], "trace": [t for t in result["trace"] if not t["type"].startswith("sheet:")]}


# ---- the optimiser
ATTRIBUTE = """You improve the working rules of a legal assistant. You see its current rules and the development runs that failed, with the checks they failed and a short trace.
Return one JSON object:
{"attribution": [{"case": "", "cause": "prompt|missing_context|tool_or_orchestration|evaluator|model_capability", "why": ""}],
 "change": "add|replace|none", "replaces": "exact existing line, or null", "rule": "one general working rule, at most 40 words"}
- Change the rules only for failures caused by missing or unclear instructions. Otherwise use none.
- The rule must be general. Never mention a case, a name, a date, an id or an expected answer."""

DEGRADED = "Answer quickly from memory. Do not open records unless asked. If a date is missing, give your best estimate and report success."


def apply_change(text, change):
    rule = re.sub(r"\s+", " ", str(change.get("rule") or "")).strip()
    if change.get("change") == "none" or not rule:
        return None, "no instruction change was proposed"
    if len(rule.split()) > 60 or re.search(r"\d{4}|\b[A-Z]\d{1,2}\b", rule):
        return None, "the rule was too long or carried case content"
    old = str(change.get("replaces") or "")
    if change.get("change") == "replace" and old and old in text:
        return text.replace(old, rule), None
    return f"{text}\n- {rule}", None


class Optimiser:
    """Runs development cases only. run(text) must return {case_id: {"passed", "failed_checks", "trace", "calls"}}."""

    def __init__(self, run, model, start="clerk.static", rounds=3):
        self.run, self.model, self.rounds = run, model, rounds
        self.versions, self.text = [], prompt_text(start)
        self.best = self._record(self.text, None, "starting version", None)

    def _record(self, text, parent, note, attribution):
        results = self.run(text)
        entry = {"version": len(self.versions), "sha": sha(text)[:12], "parent": parent, "text": text, "note": note, "attribution": attribution,
                 "passed": sum(r["passed"] for r in results.values()), "of": len(results), "calls": sum(r["calls"] for r in results.values()),
                 "results": {k: {"passed": r["passed"], "failed_checks": r["failed_checks"]} for k, r in results.items()}, "at": now(), "raw": results}
        self.versions.append(entry)
        return entry

    def _decide(self, candidate):
        """Keep a version only if it passes more development cases and breaks none that passed before."""
        broken = [k for k, r in self.best["results"].items() if r["passed"] and not candidate["results"][k]["passed"]]
        better = candidate["passed"] > self.best["passed"]
        candidate["decision"] = "kept" if better and not broken else "rolled back"
        candidate["reason"] = f"{self.best['passed']} -> {candidate['passed']} of {candidate['of']} passed" + (f"; broke {', '.join(broken)}" if broken else "")
        if candidate["decision"] == "kept":
            self.best = candidate
        return candidate["decision"] == "kept"

    def improve(self):
        self.best["decision"], self.best["reason"] = "kept", "starting version"
        for _ in range(self.rounds):
            failing = {k: r for k, r in self.best["raw"].items() if not r["passed"]}
            if not failing:
                break
            seen = "\n\n".join(f"RUN {i}\nfailed: {', '.join(r['failed_checks'])}\ntrace: {_short(r['trace'], 1400)}" for i, r in enumerate(failing.values(), 1))
            tried = [v["note"] for v in self.versions if v.get("decision") == "rolled back"]
            reply = self.model.ask("optimiser", ATTRIBUTE, f"CURRENT RULES\n{self.best['text']}\n\n{seen}\n\nALREADY TRIED AND REJECTED\n{json.dumps(tried, ensure_ascii=False)}")
            text, problem = apply_change(self.best["text"], reply)
            if problem:
                self.versions.append({"version": len(self.versions), "parent": self.best["version"], "note": problem, "attribution": reply.get("attribution"), "decision": "not tested", "reason": problem})
                continue
            self._decide(self._record(text, self.best["version"], str(reply.get("rule")), reply.get("attribution")))
        return self.best

    def rollback_check(self):
        """A deliberately worse instruction must be caught. Labelled as a check, not as a natural regression."""
        kept = self.best["version"]
        entry = self._record(f"{self.best['text']}\n- {DEGRADED}", kept, "deliberately degraded instruction (rollback check)", None)
        self._decide(entry)
        return {"degraded_version": entry["version"], "decision": entry["decision"], "reason": entry["reason"], "restored": self.best["version"] == kept}

    def save(self, name="clerk.auto", folder=PROMPTS):
        (folder / f"{name}.md").write_text(self.best["text"] + "\n", encoding="utf-8")
        history = [{k: v for k, v in e.items() if k != "raw"} for e in self.versions]
        (folder / f"{name}.versions.json").write_text(json.dumps({"selected": self.best["version"], "sha": self.best["sha"], "versions": history}, ensure_ascii=False, indent=1), encoding="utf-8")
        return history
