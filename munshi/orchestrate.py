"""Task 1: four ways to organise the same work with the same tools, model, checks and limits.

solo      one agent, one tool call per turn (the required baseline)
relay     plan everything first, run the steps one after another, then write
fanout    the same plan, but steps that do not depend on each other overlap in time
adaptive  small batches chosen after seeing earlier results; replans, stops or asks (used by the app)
"""
import json
import re

from .clerk import PROTOCOL, Clerk, _blank, _short, check_final, opening, tidy
from .library import library
from .llm import BudgetExceeded
from .toolbox import CARDS

STRATEGIES = ("solo", "relay", "fanout", "adaptive")

PLANNER = """You plan work for a law firm's research desk. Choose only the steps this request needs.
Return one JSON object: {"steps": [{"id": "1", "tool": "name", "args": {}, "needs": [], "why": "a few words"}], "not_needed": "which resources you left out and why", "missing": ["what no tool can tell you"]}
- At most 10 steps. A step with an empty needs list may run at the same time as others, so list a dependency only when a step uses another's result.
- To use a document found by an earlier search step, write "$1.first" (or "$1.second") as the document_id and put "1" in needs."""


def run_request(goal, toolbox, model, run_id, strategy="adaptive", context="", prompt="clerk.manual", prompt_override=None, verify=True):
    if strategy in ("solo", "adaptive"):
        batch = 1 if strategy == "solo" else 5
        turns = min(16 if strategy == "solo" else 9, toolbox.meter.max_calls)
        return Clerk(toolbox, model, run_id, prompt, batch, verify, turns, prompt_override=prompt_override).run(goal, context)
    if strategy not in STRATEGIES:
        raise ValueError(f"strategy must be one of {', '.join(STRATEGIES)}")
    return _planned(goal, toolbox, model, run_id, strategy == "fanout", context, prompt)


def _planned(goal, box, model, run_id, parallel, context, prompt):
    clerk = Clerk(box, model, run_id, prompt)
    request = f"REQUEST\n{goal}\n\nDESK\n{opening(box.desk)}" + (f"\n\nCONTEXT\n{context}" if context else "")
    try:
        plan = model.ask("planner", f"{PLANNER}\n\nTOOLS\n{box.cards()}", request)
        steps = [s for s in plan.get("steps") or [] if isinstance(s, dict)][:10]
        errors = step_errors(steps, box.allowed)
        clerk.step("plan", f"{len(steps)} steps", "defect" if errors else "ok", input=errors or None, output=plan)
        steps = [s for s in steps if s.get("tool") in box.allowed]
        results = _execute(steps, box, parallel)
        for s in steps:
            clerk.log.append({"tool": s["tool"], "args": s.get("args") or {}, "result": results.get(str(s.get("id")))})
        rules = f"{clerk.rules}\n\n{PROTOCOL % 0}\nThe steps are finished. Do not request actions. Give the final answer."
        for attempt in (1, 2):
            reply = model.ask("writer", rules, clerk._user(goal, context, True))
            final = tidy(reply.get("final") or reply)
            problems = check_final(final, box)
            clerk.step("check", "final answer", "problems" if problems else "ok", output=problems)
            final["checks"] = problems
            if not problems or attempt == 2 or box.meter.calls_left <= 0:
                break
            clerk.note("CHECK FAILED: " + " | ".join(problems) + ". Correct the answer using only the results above.")
    except BudgetExceeded as problem:
        final = _blank(f"Stopped: {problem}.")
    clerk.step("final", final["outcome"], output=final)
    clerk.save()
    return final


def step_errors(steps, allowed):
    ids, errors = [str(s.get("id")) for s in steps], []
    if len(ids) != len(set(ids)):
        errors.append("duplicate step id")
    for s in steps:
        if s.get("tool") not in allowed:
            errors.append(f"step {s.get('id')} uses unavailable tool {s.get('tool')}")
        needs = {str(n) for n in s.get("needs") or []}
        errors += [f"step {s.get('id')} needs missing step {n}" for n in needs if n not in ids]
        used = set(re.findall(r"\$(\w+)\.", json.dumps(s.get("args") or {})))
        errors += [f"step {s.get('id')} uses step {u} without waiting for it" for u in used - needs]
    return errors


def _execute(steps, box, parallel):
    """Run in waves. References such as $1.first are filled in from finished steps."""
    results, waiting = {}, {str(s.get("id")): s for s in steps}
    while waiting:
        ready = [s for i, s in waiting.items() if all(str(n) in results or str(n) not in waiting for n in s.get("needs") or [])]
        ready = (ready or list(waiting.values()))[: None if parallel else 1]
        batch = []
        for s in ready:
            args, missing = _fill(s.get("args") or {}, results)
            if missing:
                results[str(s["id"])] = {"error": f"nothing found by step {missing} to work on"}
                box.desk.store.step(box.run_id, "tool", s["tool"], "skipped", s.get("args"), results[str(s["id"])], s.get("needs"),
                                    matter=box.desk.actor.matter)
            else:
                batch.append({**s, "args": args, "needs": s.get("needs") or []})
        results.update(box.call_many(batch, parallel))
        for s in ready:
            waiting.pop(str(s["id"]))
    return results


def _fill(args, results):
    out, order = {}, {"first": 0, "second": 1, "third": 2}
    for key, value in args.items():
        m = re.fullmatch(r"\$(\w+)\.(first|second|third)", value) if isinstance(value, str) else None
        if m:
            found = list(dict.fromkeys(re.findall(r'"document_id": "([^"]+)"', json.dumps(results.get(m[1], {})))))
            if len(found) <= order[m[2]]:
                return args, m[1]
            value = found[order[m[2]]]
        out[key] = value
    if "sentences" in out and str(out.get("document_id", "")).startswith("sc-") and not re.search(r"\d", str(out["sentences"])):
        out["sentences"] = key_sentences(out["document_id"])
    return out, None


def key_sentences(document_id, limit=8):
    """The court's own reasoning and ruling, by generated role label."""
    rows = library().unit("rhetorical_roles", document_id)["data"]
    picked = [r["sentence_id"] for r in rows if r["label"] == "RATIO"][: limit - 2] + [r["sentence_id"] for r in rows if r["label"] == "RPC"][-2:]
    return picked or [r["sentence_id"] for r in rows[:limit]]


def capability_names():
    return list(CARDS)


__all__ = ["run_request", "STRATEGIES", "step_errors", "key_sentences", "_short"]
