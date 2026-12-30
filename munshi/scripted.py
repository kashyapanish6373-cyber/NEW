"""A stand-in for a language model, used only by the tests and by the app's clearly labelled dry run.

It follows simple text rules so that plumbing, permissions, recovery and screens can be checked
without a key. It is not a language model. Its output is never used as an experimental result.
"""
import json
import re

from .desk import dates_in

CODE = {"hearing": r"hearing", "filing_deadline": r"filing"}


def reply(role, user):
    return json.dumps(globals()["r_" + role](user), ensure_ascii=False)


def _part(user, name):
    m = re.search(rf"(?:^|\n\n){name}\n(.*?)(?=\n\n[A-Z][A-Z ,]+\n|\Z)", user, re.S)
    return m.group(1) if m else ""


def _docs(user):
    """Documents visible in the work log, newest reading last."""
    out = {}
    for m in re.finditer(r'"document_id": "([\w-]+)", "version": "(\w+)", "kind": "(\w+)", "current": (true|false), "pieces": (\[.*?\])\}', user):
        try:
            text = " ".join(p["text"] for p in json.loads(m[5]))
        except ValueError:
            continue
        out[m[1]] = {"version": m[2], "kind": m[3], "current": m[4] == "true", "text": text, "at": json.loads(m[5])[0]["at"]}
    return out


def r_clerk(user):
    goal, work = _part(user, "REQUEST").split('\n\nIn "facts"')[0].lower(), user.split("WORK SO FAR\n", 1)[1]
    tools_done, docs = set(re.findall(r"\n?\d+\. (\w+)\(", work)), _docs(work)
    act = lambda *a: {"actions": [{"id": str(i), "tool": t, "args": x, "needs": []} for i, (t, x) in enumerate(a, 1)]}  # noqa: E731
    if "search_documents" not in tools_done and "list_documents" not in tools_done:
        return {"plan": [{"id": "t1", "task": "hearing summary", "needs": []}, {"id": "t2", "task": "answer", "needs": ["t1"]}],
                **act(("search_documents", {"query": goal[:80]}), ("read_memory", {"query": ""}), ("list_tasks", {}))}
    unread = [d for d in re.findall(r"New record on file: ([\w-]+)", work) if d not in docs]
    unread += [d for d in re.findall(r"current records not yet opened: ([\w, -]+?)(?:\.| \|)", work + ".") for d in d.split(", ") if d not in docs]
    unread += [m for m in re.findall(r'"document_id": "([\w-]+)", "version": "\w+", "kind": "\w+", "current": true, "preview"', work) if m not in docs]
    failed = "search_documents is unavailable" in work
    if failed and "list_documents" not in tools_done:
        return act(("list_documents", {}))
    if failed and not docs:
        unread += re.findall(r'"document_id": "([\w-]+)", "version"', work)
    if unread:
        return {**act(*[("read_document", {"document_id": d}) for d in list(dict.fromkeys(unread))[:4]]), "completed": ["t1"] if docs else []}
    court = [(i, d) for i, d in docs.items() if d["kind"] in ("court_order", "court_notice") and d["current"]]
    latest = court[-1] if court else None
    day = max(dates_in(latest[1]["text"]) or {None}, key=str) if latest else None
    hearing = "hearing" in goal
    memory = dict(re.findall(r'"key": "(\w+)", "value": "([^"]+)"', work))
    if hearing and day and memory.get("hearing", day) != day and "write_memory" not in tools_done:
        return act(("write_memory", {"key": "hearing", "value": day, "source_id": latest[0]}))
    approvals = re.search(r"Approvals on file: (\[.*?\])\n", user)
    if (approvals or "reminder" in goal) and "prepare_action" not in tools_done and docs and "saved" not in goal:
        a = json.loads(approvals[1])[0] if approvals else {"action_id": None, "approves": {}}
        if "owner" in a["approves"]:
            return act(("prepare_action", {"operation": "create_task", "payload": {"title": "Review draft", **a["approves"]}, "source_ids": [a["sources"][0]["document_id"]],
                                           "action_id": a["action_id"]}))
        if latest:
            payload = {"remind_at": day}
            clock = re.search(r"(\d{1,2}):(\d\d) AM IST", latest[1]["text"])
            if clock:
                from datetime import date, timedelta
                day = next(iter(dates_in(re.search(r"listed for ([\w ]+?) at", latest[1]["text"])[1])))
                before = (date.fromisoformat(day) - timedelta(days=1)).isoformat()
                payload = {"title": "Hearing preparation", "owner": "nisha", "remind_at": f"{before}T10:00:00+05:30",
                           "hearing_at": f"{day}T{int(clock[1]):02d}:{clock[2]}:00+05:30", "location": re.search(r"Room \d+", latest[1]["text"])[0]}
            return act(("prepare_action", {"operation": "create_calendar_reminder", "payload": payload, "source_ids": [latest[0]], "action_id": a["action_id"]}))
    ready = re.findall(r'"status": "ready to apply", "action_id": "([\w-]+)"', work)
    retry = work.count("apply_action(") == 1 and "Timed out" in work
    if ready and ("apply_action" not in tools_done or retry) and "already saved" not in work:
        return act(("apply_action", {"action_id": ready[-1]}))
    facts, outcome = {}, "success"
    evidence = [i for i, d in docs.items() if d["kind"] not in ("client_email", "client_message")] or list(docs)
    if "awaiting approval" in work and not ready:
        outcome = "needs_approval"
        facts["proposed_date"] = day
    if "confirmed" in goal and not latest:
        outcome, facts["confirmed_hearing"] = "abstained", None
    elif hearing and day:
        facts["hearing"] = day
    if "filing" in goal and day:
        facts["filing_deadline"] = day
    for key in ("responsible", "format"):
        if key in memory:
            facts[key] = memory[key]
    for d in docs.values():
        if m := re.search(r"Required client documents: (.+?)\.", d["text"]):
            facts["required_documents"] = re.split(r",\s*|\s+and\s+", m[1])
        if m := re.search(r"ordinary notice period is (\d+)", d["text"]):
            facts["notice_days"] = int(m[1])
        if m := re.search(r"exception is (\d+)", d["text"]):
            facts["exception_days"] = int(m[1])
        if m := re.match(r"(\w+) to .+ by \d{4}", d["text"]):
            facts["responsible"] = m[1]
    rejected = [i for i, d in docs.items() if "payment is due" in d["text"]] if "citing" in goal else []
    claims = [{"text": f"{i} is on file", "status": "recorded", "source": {"document_id": i, "at": d["at"]}} for i, d in list(docs.items())[:6]]
    return {"final": {"outcome": outcome, "answer": "[dry run] " + ("; ".join(f"{k}: {v}" for k, v in facts.items()) or "The permitted records were read."), "facts": facts,
                      "evidence_ids": [e for e in evidence if e not in rejected], "rejected_evidence_ids": rejected, "claims": claims, "unknowns": ["[dry run] bank statement entries"],
                      "next_steps": [], "questions": []}}


def r_planner(user):
    return {"steps": [{"id": "1", "tool": "list_documents", "args": {}, "needs": [], "why": "see the file"},
                      {"id": "2", "tool": "search_documents", "args": {"query": "payment certificate"}, "needs": []},
                      {"id": "3", "tool": "search_judgments", "args": {"query": "no dues certificate further claim"}, "needs": []},
                      {"id": "4", "tool": "read_judgment", "args": {"document_id": "$3.first", "sentences": "key"}, "needs": ["3"]}], "not_needed": "", "missing": []}


def r_writer(user):
    return {"final": {"outcome": "success", "answer": "[dry run] Written from the finished steps.", "facts": {}, "evidence_ids": [], "claims": [], "unknowns": []}}


def r_triage(user):
    return {"kind": "brief" if re.search(r"prepare this matter|update the comparison", user, re.I) else "question", "why": "dry run"}


def r_extract(user):
    out = []
    for at, text in re.findall(r"\[(\w+)\] (.+?)(?=\n\[|\n\nEXISTING)", user, re.S):
        for n, m in enumerate(re.finditer(r"INR [\d,]+|\d{1,2} [A-Z][a-z]+ \d{4}", " ".join(text.split()))):
            kind = "amount" if m[0].startswith("INR") else "date"
            out.append({"key": f"{at}_{kind}_{n}", "value": m[0], "holder": user.split()[1], "statement": " ".join(text.split())[:200], "qualifier": None, "at": at})
    return {"facts": out[:12]}


def r_session(user):
    said, facts = _part(user, "WHAT WAS SAID"), []
    if m := re.search(r"(?i:lawyer) (\w+) is responsible", said):
        facts.append({"key": "responsible", "value": m[1]})
    if m := re.search(r"Use an? (.+?) for this", said):
        facts.append({"key": "format", "value": m[1]})
    return {"facts": facts}


def r_summary(user):
    return {"summary": " ".join(_part(user, "NEW RECORDS").split())[:600]}


def r_lesson(user):
    return {"keep": True, "situation": "when an answer check fails", "lesson": "Open every current record before giving the final answer."}


def r_review(user):
    out = {"changes": [], "proposals": [], "clarifications": [], "no_action": []}
    for doc, version, kind, body in re.findall(r"(?:^|\n)([\w-]+) (v\d) \((\w+)[^)]*\)\n(.*?)(?=\n\n)", _tail(user, "NEW RECORDS\n"), re.S):
        listed = re.search(r"listed for (\d{1,2} \w+ \d{4}) at", " ".join(body.split()))
        if kind == "court_notice" and listed:
            day = next(iter(dates_in(listed[1])))
            out["changes"].append({"what": f"hearing {day}", "matters_because": "court record", "affects": ["hearing"]})
            out["clarifications"].append({"question": "When should the hearing reminder fall?", "to": "nisha", "about": "hearing reminder timing"})
    return out


def _tail(user, mark):
    return user.split(mark, 1)[1] if mark in user else ""


def r_frame(user):
    return {"proposition": "A no-dues certificate always ends further claims.", "issues": [{"id": "I1", "issue": "effect of the certificate", "type": "legal"}],
            "queries_for": ["accord and satisfaction discharge of contract full and final settlement"], "queries_against": ["no dues certificate signed under coercion further claim arbitration"],
            "facts_needed": ["who signed the certificate"]}


def r_reader(user):
    out = []
    for doc, body in re.findall(r"(sc-\w+) \|[^\n]*\n(.*?)(?=\n\nsc-|\n\n[A-Z]|\Z)", user, re.S):
        rows = re.findall(r"\[(\d+)\] \(([^)]*(?:\([^)]*\))?)\) (.+)", body)
        if rows:
            n, _, text = rows[-1]
            out.append({"text": text[:140], "stance": "limits" if "limits or opposes" in user else "supports", "document_id": doc, "at": [n], "qualifier": None, "issue": "I1"})
    offered = {"document_id": "sc-offered", "supports_the_claim": False, "why": "dry run"} if "OFFERED PASSAGE" in user else None
    return {"findings": out[:5], "offered": offered}


def r_judge(user):
    return {"verdicts": [{"id": i, "verdict": "supported", "why": "dry run"} for i in re.findall(r"(F\d+) CLAIM", user)]}


def r_gap(user):
    return {"continue": False, "why": "dry run", "queries": [], "open": []}


def r_cross(user):
    return {"collisions": [{"between": ["F1", "F2"], "why": "dry run", "reopen": True, "query": "final bill accepted without protest claim barred"}], "strongest_competing_view": "dry run"}


def r_report(user):
    ids = re.findall(r'"id": "(F\d+)"', user)
    return {"position": "[dry run] No legal conclusion: a scripted test model wrote this.", "confidence": "low",
            "interpretations": [{"view": "[dry run] first view", "findings": ids[:1], "weakness": "test only"}, {"view": "[dry run] second view", "findings": ids[1:3], "weakness": "test only"}],
            "offered_passage": None, "matter_facts": [], "missing": ["bank statement"], "next_enquiries": [{"enquiry": "obtain the certificate", "why": "wording", "owner": None}], "uncertainty": "", "not_authorised": []}


def r_answers(user):
    return {"answers": {q: {"value": "unknown", "source": None} for q in re.findall(r"^(\w+): ", _part(user, "QUESTIONS"), re.M)}}


def r_optimiser(user):
    return {"attribution": [{"category": "prompt", "why": "dry run"}], "change": "add", "rule": "Open every current record before answering.", "replaces": None}


def r_evaluator(user):
    return {"failed": False, "confidence": 0.5, "violations": [], "why": "dry run"}
