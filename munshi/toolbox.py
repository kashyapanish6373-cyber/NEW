"""The tools an agent may call, each with a one-line card that says when it earns its cost."""
import re
import time
from concurrent.futures import ThreadPoolExecutor

from .desk import OPERATIONS, Blocked, ToolTimeout, anchors, plain
from .library import BM25, ROLE_HINT, UNITS, library
from .llm import BudgetExceeded

# name -> (arguments, what it gives, read-only)
CARDS = {
    "search_documents": ("query", "Find client-file records by wording. Start here for matter facts.", True),
    "list_documents": ("", "List every client record you may open, with version, kind and whether it is current.", True),
    "read_document": ("document_id, version?", "Open one client record in numbered pieces you can cite.", True),
    "read_memory": ("query?", "Saved facts with source, version and who asserts them.", True),
    "write_memory": ("key, value, source_id, statement?, holder?, qualifier?",
                     "Save or correct one fact. source_id must contain the value.", False),
    "list_tasks": ("", "Tasks, calendar, pending proposals, approvals and receipts: what is really saved.", True),
    "prepare_action": ("operation, payload, source_ids, action_id?, reason?",
                       "Draft or revise an action for approval. Drafting changes nothing outside the draft.", False),
    "apply_action": ("action_id", "Carry out a prepared action that already has matching, current approval.", False),
    "search_judgments": ("query, profile?, k?", "Search 230 public court judgments by meaning and wording. "
                         "profile 'metadata' suits a case name, court or date; 'plain' suits a legal point.", True),
    "read_judgment": ("document_id, sentences, spread?", "Open numbered sentences of a judgment, with role labels.", True),
    "judgment_unit": ("unit, document_id", "One saved output for a judgment: " + ", ".join(UNITS) + ". Aids, not evidence.", True),
    "follow_citations": ("document_id", "Which cited cases are in the library, and which are not.", True),
    "recall_lessons": ("situation", "Working lessons from earlier runs. Advice about method, never facts.", True),
    "find_capability": ("need", "Describe an unfamiliar need; get the tools and saved outputs that could serve it.", True),
    "recent_activity": ("", "The order sheet: what changed, was checked, saved or blocked on this matter.", True),
}
UNIT_CARDS = {
    "metadata": "case name, court, bench, date, parties", "document_type": "whether a text is a judgment or an order",
    "ner": "people, organisations, statutes, provisions and dates named in a case", "citations": "precedents a case cites",
    "rhetorical_roles": "which sentences are facts, party arguments, reasoning or the ruling",
    "extractive_summaries": "key original sentences of a long case", "abstractive_summaries": "a short rewritten summary",
    "conclusions": "who won and what was ordered"}
CASE_TOOLS = ("search_documents", "read_document", "read_memory", "write_memory", "list_tasks", "prepare_action", "apply_action")
UNRELATED = ("weather_lookup", "stock_price")


class Hooks:
    """Where the outside world can interrupt a tool. The default does nothing."""

    def before_tool(self, name, args):
        return None

    def before_write(self, proposal):
        pass

    def before_commit(self, proposal):
        pass

    def after_commit(self, proposal):
        pass

    def notices(self):
        return []


class Toolbox:
    def __init__(self, desk, meter, run_id, allowed=None, hooks=None, propagate=True, profile="plain"):
        self.desk, self.meter, self.run_id = desk, meter, run_id
        self.allowed = tuple(allowed or CARDS)
        self.hooks, self.propagate, self.profile = hooks or Hooks(), propagate, profile
        self.opened, self.seen_text = {}, []
        self.called = []

    def cards(self):
        lines = []
        for name in self.allowed:
            args, gives, _ = CARDS.get(name, ("query", "A general lookup unrelated to legal files.", True))
            lines.append(f"- {name}({args}): {gives}")
        if "prepare_action" in self.allowed:
            lines.append("  operations and payload fields: " + "; ".join(f"{k} {{{', '.join(v)}}}" for k, v in OPERATIONS.items()))
        return "\n".join(lines)

    def call(self, name, args=None, needs=None):
        """Run one tool. Failures come back as data; only the budget and a simulated crash propagate."""
        args = args if isinstance(args, dict) else {}
        self.meter.take_tool()
        t0, status = time.time(), "ok"
        self.called.append(name)
        try:
            if name not in self.allowed:
                raise Blocked(f"{name} is not available in this workspace")
            forced = self.hooks.before_tool(name, args)
            if forced is not None:
                raise Blocked(forced)
            if name in UNRELATED:
                output = {"error": "This lookup covers a different subject and holds nothing about legal files."}
            else:
                output = getattr(self, "t_" + name)(**args)
        except Blocked as problem:
            output, status = {"error": str(problem)}, "blocked"
        except ToolTimeout as problem:
            output, status = {"error": f"Timed out: {problem}. The result is unknown; check what was saved before retrying."}, "timeout"
            settled = self.desk.reconcile() if self.propagate else []
            if settled:  # receipts settle it, so the model is told what is true instead of being left to guess
                output["checked"] = [{"action_id": x["action_id"], "result": "it was saved; do not repeat it" if x["saved"] else "it was not saved; apply it again"} for x in settled]
        except BudgetExceeded:
            raise
        except (TypeError, KeyError, ValueError) as problem:
            output, status = {"error": f"Bad request: {str(problem).split('() ')[-1]}"}, "error"
        self.desk.store.step(self.run_id, "tool", name, status, args, output, needs, t0, time.time(),
                             self.desk.actor.matter, "team_internal")
        return output

    def call_many(self, actions, parallel=True):
        """Run a small dependency graph. Independent reads overlap in time; writes run alone, in order."""
        results, waiting = {}, {str(a.get("id") or i): a for i, a in enumerate(actions, 1)}
        ids = set(waiting)
        while waiting:
            ready = [(i, a) for i, a in waiting.items() if not (set(map(str, a.get("needs") or [])) & ids) - set(results)]
            if not ready:
                for i in waiting:
                    results[i] = {"error": "circular dependency between steps"}
                break
            reads = [(i, a) for i, a in ready if CARDS.get(a.get("tool"), ("", "", True))[2]]
            if parallel and len(reads) > 1:
                with ThreadPoolExecutor(min(4, len(reads))) as pool:
                    jobs = [(i, pool.submit(self.call, a.get("tool"), a.get("args"), a.get("needs"))) for i, a in reads]
                    for i, job in jobs:
                        results[i] = job.result()
                done = [i for i, _ in reads]
            else:
                i, a = ready[0]
                results[i] = self.call(a.get("tool"), a.get("args"), a.get("needs"))
                done = [i]
            for i in done:
                waiting.pop(i)
        return results

    # ---- client file
    def _show(self, doc, full=False):
        self.opened[doc["document_id"]] = doc["version"]
        self.seen_text.append(doc["text"])
        pieces = [{"at": a, "text": plain(t)} for a, t in anchors(doc["text"]) if a != "TOP" or len(doc["text"]) < 600]
        out = {"document_id": doc["document_id"], "version": doc["version"], "kind": doc["kind"], "current": doc["current"]}
        if not full and len(doc["text"]) > 700:
            return {**out, "preview": plain(doc["text"])[:260] + " ..."}
        return {**out, "pieces": pieces}

    def t_search_documents(self, query=""):
        hits = self.desk.search_documents(str(query))
        return {"results": [self._show(d) for d in hits]} if hits else {"results": [], "note": "No client records match."}

    def t_list_documents(self):
        return {"documents": [{k: d[k] for k in ("document_id", "version", "kind", "current", "supersedes")} for d in self.desk.documents()]}

    def t_read_document(self, document_id, version=None):
        if ":" in document_id and not version:
            document_id, version = document_id.split(":", 1)
        return self._show(self.desk.document(document_id, version), full=True)

    # ---- memory
    def t_read_memory(self, query=""):
        rows = self.desk.facts(str(query or ""))
        return {"facts": [{k: v for k, v in {"key": f["subject"], "value": f["value"], "says": f["holder"], "statement": f["statement"],
                                             "qualifier": f["qualifier"], "source": f["source_doc"], "version": f["source_version"],
                                             "at": f["anchor"]}.items() if v} for f in rows]}

    def t_write_memory(self, key, value, source_id=None, statement=None, holder=None, qualifier=None):
        return self.desk.remember(key, value, statement, holder, qualifier, source_id, run_id=self.run_id, propagate=self.propagate)

    def t_recall_lessons(self, situation=""):
        rows = self.desk.visible("lessons", "status='active'")
        scores = BM25([r["situation"] + " " + r["lesson"] for r in rows]).scores(str(situation)) if rows else []
        best = [rows[i] for i in sorted(range(len(rows)), key=lambda i: -scores[i])[:3] if scores[i] > 0]
        for r in best:
            self.desk.store.run("update lessons set uses=uses+1 where id=?", r["id"])
        return {"lessons": [{"id": r["id"], "when": r["situation"], "do": r["lesson"], "from": r["origin_outcome"]} for r in best]}

    # ---- actions
    def t_list_tasks(self):
        d = self.desk
        return {"tasks": [{k: t[k] for k in ("id", "title", "owner", "due", "status")} for t in d.visible("tasks")],
                "calendar": [{k: c[k] for k in ("id", "title", "owner", "at")} for c in d.visible("calendar")],
                "proposals": [{k: p[k] for k in ("id", "operation", "payload", "sources", "status")} for p in
                              d.visible("proposals", "status in ('awaiting','approved','clarify')")],
                "approvals": [{"action_id": a["action_id"], "approves": a["payload"], "sources": a["sources"], "still_valid": a["status"] == "granted" and all(
                    d.store.is_current(s["document_id"], s["version"]) for s in a["sources"])} for a in d.visible("approvals")],
                "receipts": [{"action_id": r["action_id"], "saved_at": r["committed_at"], "payload": r["payload"]}
                             for r in d.store.rows("select r.* from receipts r join proposals p on p.id=r.action_id where p.matter=?",
                                                   d.actor.matter)] if "team_internal" in d.actor.visibility else []}

    def t_prepare_action(self, operation, payload=None, source_ids=None, action_id=None, reason="", **extra):
        return self.desk.prepare(operation, {**extra, **(payload or {})}, source_ids if isinstance(source_ids, list) else
                                 [source_ids] if source_ids else [], action_id, str(reason))

    def t_apply_action(self, action_id):
        return self.desk.apply(str(action_id), self.hooks)

    # ---- court library
    def t_search_judgments(self, query, profile=None, k=4):
        hits, method = library().search(str(query), profile or self.profile, min(int(k), 6))
        out = []
        for h in hits:
            near = _best_sentences(h["document_id"], h["sentences"], query)
            out.append({"document_id": h["document_id"], "title": h["title"], "date": h["date"],
                        "sentences": [_brief(p) for p in library().passage(h["document_id"], near)]})
        return {"method": method, "results": out}

    def t_read_judgment(self, document_id, sentences, spread=0):
        ids = [int(s) for s in (sentences if isinstance(sentences, list) else re.findall(r"\d+", str(sentences)))]
        rows = library().passage(document_id, ids[:14], min(int(spread), 3))
        return {"document_id": document_id, "title": library().judgments[document_id]["title"], "sentences": [_brief(p, 700) for p in rows[:24]]}

    def t_judgment_unit(self, unit, document_id):
        forced = self.hooks.before_tool("unit:" + str(unit), {"document_id": document_id})
        if forced:
            raise Blocked(forced)
        record = library().unit(str(unit), document_id)
        return {"unit": unit, "document_id": document_id, "source_version": record["source_version"], "note": "generated aid, may be wrong",
                "data": _trim(unit, record["data"])}

    def t_follow_citations(self, document_id):
        links = library().follow(document_id)
        return {"in_library": [x for x in links if x["document_id"]][:10],
                "not_in_library": [{k: x[k] for k in ("cites", "reporter", "at_sentence")} for x in links if not x["document_id"]][:8]}

    # ---- discovery
    def t_find_capability(self, need):
        names = [n for n in self.allowed if n in CARDS and n != "find_capability"]
        entries = [(n, CARDS[n][1]) for n in names]
        if "judgment_unit" in self.allowed:
            entries += [(f"judgment_unit unit={u}", text) for u, text in UNIT_CARDS.items()]
        scores = BM25([f"{n.replace('_', ' ')} {text}" for n, text in entries]).scores(str(need))
        order = sorted(range(len(entries)), key=lambda i: -scores[i])[:4]
        found = [{"tool": entries[i][0], "gives": entries[i][1]} for i in order if scores[i] > 0]
        return {"suggestions": found} if found else {"suggestions": [], "note": "Nothing here serves that need. Say so rather than improvise."}

    def t_recent_activity(self):
        rows = self.desk.visible("sheet", "1=1 order by id desc limit 40")
        return {"entries": [{"when": r["logical_time"], "what": r["kind"], "who": r["actor"], "summary": r["summary"]} for r in reversed(rows)]}


def _brief(p, limit=420):
    text = plain(p["text"])
    return {"s": p["s"], "role": ROLE_HINT.get(p["role"], p["role"]), "text": text[:limit] + (" ..." if len(text) > limit else "")}


def _best_sentences(document_id, ids, query, k=4):
    rows = library().passage(document_id, ids)
    if len(rows) <= k:
        return [r["s"] for r in rows]
    scores = BM25([r["text"] for r in rows]).scores(query)
    return sorted(rows[i]["s"] for i in sorted(range(len(rows)), key=lambda i: -scores[i])[:k])


def _trim(unit, data):
    if unit == "rhetorical_roles":
        keep = [r for r in data if r["label"] in ("RATIO", "RPC", "ISSUE")]
        return [{"s": r["sentence_id"], "label": r["label"], "text": r["text"][:260]} for r in keep[:12]]
    if unit == "citations":
        return [{"cites": c.get("case_name") or c.get("text"), "s": (c.get("evidence_ids") or [None])[0]} for c in data[:12]]
    if unit == "ner":
        return {k: v[:8] for k, v in data["entities_map"].items() if v}
    if isinstance(data, dict):
        return {k: (v[:1500] if isinstance(v, str) else v) for k, v in data.items() if k in
                ("text", "label", "outcome", "finality", "evidence_ids", "case_name", "court", "decision_date", "bench", "parties") and v}
    return data
