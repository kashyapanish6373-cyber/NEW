"""Task 3: legal investigation in three strategies, each with the same verification inside it.

single    one search pass, read, check, write
rounds    read, ask what is still missing, follow citations, repeat until a round adds nothing
chairs    two readers argue opposite sides from separate searches; a neutral check and a reopened
          enquiry where they collide (proposed)

The model points at sentence numbers. Code supplies the quotation, offsets and source version.
"""
import json
import re
from concurrent.futures import ThreadPoolExecutor

from .desk import anchors, plain
from .library import ROLE_HINT, library
from .llm import BudgetExceeded
from .orchestrate import key_sentences

STRATEGIES = ("single", "rounds", "chairs")
ROOM = 11000

FRAME = """You frame a legal enquiry for an Indian law firm. Return one JSON object:
{"proposition": "the rule being tested, in one sentence", "issues": [{"id": "I1", "issue": "", "type": "legal|factual"}],
 "queries_for": ["2 short searches likely to find support"], "queries_against": ["2 short searches likely to find limits, exceptions or the opposite result"],
 "facts_needed": ["facts about this client's dispute that would matter"]}
Write searches in the words a judgment would use. At most 4 issues."""

READ = """You read numbered sentences from Indian judgments and client records. Return one JSON object:
{"findings": [{"text": "what the cited sentences establish, no more", "stance": "supports|limits|opposes|background", "document_id": "id", "at": ["sentence numbers or piece labels"], "qualifier": "condition or exception, or null", "issue": "I1"}],
 "offered": {"document_id": "id or null", "supports_the_claim": true, "why": ""}}
- stance is towards the proposition being tested. Cite only numbers shown to you.
- A party's argument or a lower court's view is not this court's ruling: say whose view it is.
- Fill "offered" only if an offered passage is shown. At most 7 findings, the most decisive first.%s"""

JUDGE = """You check research claims against the exact sentences they cite. You did not write them. Return one JSON object:
{"verdicts": [{"id": "F1", "verdict": "supported|partly|unsupported", "why": "a few words"}]}
- supported: the sentences alone establish the whole claim. partly: true only with a limit the claim leaves out. unsupported: they do not say it, or they report only an argument or a lower court's view while the claim calls it the ruling."""

GAP = """You decide whether an enquiry needs another step. Return one JSON object:
{"continue": true, "why": "what the next step could change", "queries": ["up to 2 new searches"], "open": ["up to 2 document_ids from the cited cases worth opening"]}
Continue only if a named gap could change the conclusion. Do not repeat a search."""

CROSS = """Two readers argued opposite sides of a proposition. Return one JSON object:
{"collisions": [{"between": ["F1", "F4"], "why": "", "reopen": true, "query": "a search that could settle it"}], "strongest_competing_view": ""}
Set reopen to true only if the clash could change the conclusion, not just its wording. At most 2 collisions."""

WRITE = """You write the outcome of a legal enquiry for a lawyer to review. Use only the checked findings. Return one JSON object:
{"position": "2 to 4 sentences", "confidence": "low|medium|high", "interpretations": [{"view": "", "findings": ["F1"], "weakness": ""}],
 "offered_passage": "whether it supports the claim, or null", "matter_facts": [{"text": "", "status": "asserted|recorded|not established", "document_id": "", "at": ""}],
 "missing": ["evidence the file does not contain"], "next_enquiries": [{"enquiry": "", "why": "", "owner": "person or null"}], "uncertainty": "", "not_authorised": ["actions that still need approval"]}
- Give at least two competing interpretations. State exceptions. Cases about other facts are guides, not answers to this dispute.
- These judgments are historical texts. Do not claim to state current law or decide who wins."""


class Enquiry:
    def __init__(self, question, desk, box, model, run_id, strategy="chairs", profile="plain", offered=None, seeds=(), versions=None, verify=True):
        if strategy not in STRATEGIES:
            raise ValueError(f"strategy must be one of {', '.join(STRATEGIES)}")
        self.question, self.desk, self.box, self.model, self.run_id = question, desk, box, model, run_id
        self.strategy, self.profile, self.offered, self.seeds, self.verify = strategy, profile, offered, list(seeds), verify
        self.client, self.versions = [], versions
        self.findings, self.rejected, self.queries, self.read_ids, self.log = [], [], [], {}, []
        self.stop = ""
        for d in desk.documents():
            key = f"{d['document_id']}:{d['version']}"
            if versions is None and d["current"] or versions and key in versions:
                self.client.append(d)

    def step(self, kind, name, status="ok", **kw):
        self.desk.store.step(self.run_id, kind, name, status, matter=self.desk.actor.matter, **kw)

    def run(self):
        try:
            self._frame()
            getattr(self, "_" + self.strategy)()
        except BudgetExceeded as problem:
            self.stop = f"Stopped at the limit: {problem}"
            self.step("stop", "budget", "stopped", output=self.stop)
        report = self._write()
        self.step("final", self.strategy, output={k: report[k] for k in ("position", "confidence", "stop_reason")})
        return report

    # ---- strategies
    def _single(self):
        pool = self._gather(self.frame["queries_for"][:1] + self.frame["queries_against"][:1])
        self._check(self._read(pool))
        self.stop = "One pass only, by design."

    def _rounds(self):
        self._check(self._read(self._gather(self.frame["queries_for"][:1] + self.frame["queries_against"][:1])))
        for n in range(2):
            if self.model.meter.calls_left < 4:
                self.stop = "Stopped to keep enough calls for a checked answer."
                return
            links = self._links()
            gap = self.model.ask("gap", GAP, self._brief() + f"\n\nSEARCHES DONE\n{json.dumps(self.queries)}\n\nCITED CASES\n{json.dumps(links, ensure_ascii=False)}")
            self.step("decision", "another step?", "continue" if gap.get("continue") else "stop", output=gap)
            if not gap.get("continue"):
                self.stop = f"No remaining gap could change the conclusion: {gap.get('why', '')}"
                return
            opened = {i: key_sentences(i) for i in (gap.get("open") or [])[:2] if i in library().judgments and i not in self.read_ids}
            before = len(self.findings)
            self._check(self._read(self._gather([str(q) for q in gap.get("queries") or []][:2], opened)))
            if len(self.findings) == before:
                self.stop = "The last round added no supported finding."
                return
        self.stop = "Round limit reached."

    def _chairs(self):
        sides = [("supports", self.frame["queries_for"][:2]), ("limits or opposes", self.frame["queries_against"][:2])]
        pools = [self._gather(q, self._seeded() if i else None) for i, (_, q) in enumerate(sides)]
        with ThreadPoolExecutor(2) as workers:
            jobs = [workers.submit(self._read, pool, side) for pool, (side, _) in zip(pools, sides)]
            found = [f for job in jobs for f in job.result()]
        self._check(found)
        if self.model.meter.calls_left < 4 or len(self.findings) < 2:
            self.stop = "Too little supported evidence to compare both sides." if len(self.findings) < 2 else "Stopped to keep calls for the answer."
            return
        cross = self.model.ask("cross", CROSS, self._brief())
        reopen = [c for c in cross.get("collisions") or [] if isinstance(c, dict) and c.get("reopen") and c.get("query")][:2]
        self.step("decision", "reopen the enquiry?", "reopen" if reopen else "stop", output=cross)
        self.log.append({"competing": cross.get("strongest_competing_view")})
        if not reopen:
            self.stop = "The two sides differ in emphasis, not in a way that changes the conclusion."
            return
        cited = [x["document_id"] for x in self._links() if x["document_id"] and x["document_id"] not in self.read_ids][:2]
        before = len(self.findings)
        self._check(self._read(self._gather([c["query"] for c in reopen], {i: key_sentences(i) for i in cited})))
        self.stop = (f"Reopened once over a contradiction; {len(self.findings) - before} further supported findings. "
                     "Another round was not worthwhile without new client evidence.")

    # ---- shared steps
    def _frame(self):
        lines = [f"QUESTION\n{self.question}", "CLIENT RECORDS\n" + self._client_text(3500)]
        if self.offered:
            lines.append("OFFERED PASSAGE\n" + self._offered_text())
        frame = self.model.ask("frame", FRAME, "\n\n".join(lines))
        for key in ("queries_for", "queries_against", "facts_needed", "issues"):
            frame[key] = [x for x in frame.get(key) or [] if x]
        frame["queries_for"] = [str(q) for q in frame["queries_for"]] or [self.question[:200]]
        frame["queries_against"] = [str(q) for q in frame["queries_against"]] or [self.question[:200] + " exception"]
        self.frame = frame
        self.step("plan", "enquiry framed", output=frame)

    def _gather(self, queries, extra=None):
        """Search, then open the matching sentences plus the court's own reasoning in each leading case."""
        pool = dict(extra or (self._seeded() if not self.read_ids else {}))
        for q in queries:
            self.queries.append(q)
            result = self.box.call("search_judgments", {"query": q, "profile": self.profile, "k": 4})
            for h in result.get("results", []):
                pool.setdefault(h["document_id"], [])
                pool[h["document_id"]] = sorted(set(pool[h["document_id"]]) | {s["s"] for s in h["sentences"]})
        for i, ids in list(pool.items())[:4]:
            pool[i] = sorted(set(ids) | set(key_sentences(i, 5)))
        return pool

    def _seeded(self):
        out = {}
        for i in self.seeds:
            if i in library().judgments:
                out[i] = key_sentences(i)
                links = self.box.call("follow_citations", {"document_id": i})
                for x in links.get("in_library", [])[:3]:
                    out[x["document_id"]] = key_sentences(x["document_id"], 5)
        return out

    def _links(self):
        out = []
        for i in list(self.read_ids)[:4]:
            links = self.box.call("follow_citations", {"document_id": i})
            out += [{"document_id": x["document_id"], "cites": x["cites"], "from": i} for x in links.get("in_library", [])]
            out += [{"document_id": None, "cites": x["cites"], "from": i} for x in links.get("not_in_library", [])[:2]]
        return out[:12]

    def _read(self, pool, side=None):
        shown, used = [], 0
        for i, ids in pool.items():
            fresh = [s for s in ids if s not in self.read_ids.get(i, set())]
            rows = library().passage(i, fresh[:9])
            text = "\n".join(f"[{r['s']}] ({ROLE_HINT[r['role']]}) {plain(r['text'])[:520]}" for r in rows)
            if not rows or used + len(text) > ROOM:
                continue
            used += len(text)
            self.read_ids.setdefault(i, set()).update(r["s"] for r in rows)
            j = library().judgments[i]
            shown.append(f"{i} | {j['title']} | {j['decision_date']}\n{text}")
        if not shown:
            return []
        parts = [f"PROPOSITION\n{self.frame.get('proposition')}", "ISSUES\n" + json.dumps(self.frame["issues"], ensure_ascii=False), "JUDGMENTS\n" + "\n\n".join(shown)]
        if self.offered:
            parts.append("OFFERED PASSAGE\n" + self._offered_text())
        extra = f"\n- You read for one side only: look for what {side} the proposition. Do not stretch a passage to fit." if side else ""
        reply = self.model.ask("reader", READ % extra, "\n\n".join(parts))
        if self.offered and isinstance(reply.get("offered"), dict) and "supports_the_claim" in reply["offered"]:
            self.offered_view = reply["offered"]
        return [f for f in reply.get("findings") or [] if isinstance(f, dict) and f.get("text")]

    def _check(self, found):
        """Code confirms the cited sentences exist. A separate model call then judges whether they carry the claim."""
        fresh = []
        for f in found:
            at = f.get("at") if isinstance(f.get("at"), list) else [f.get("at")]
            ids = [int(x) for a in at for x in re.findall(r"\d+", str(a))]
            quote = library().quote(str(f.get("document_id")), ids)
            f["id"] = f"F{len(self.findings) + len(self.rejected) + len(fresh) + 1}"
            f["evidence"] = quote
            if not quote or not set(ids) <= self.read_ids.get(f["document_id"], set()):
                f["verdict"], f["why"] = "unsupported", "the cited sentences were not shown or do not exist"
                self.rejected.append(f)
            else:
                fresh.append(f)
        if fresh and self.verify:
            roles = lambda f: ", ".join(sorted({ROLE_HINT[p["role"]] for p in library().passage(f["document_id"], f["evidence"]["sentence_ids"])}))  # noqa: E731
            body = "\n\n".join(f"{f['id']} CLAIM: {f['text']}" + (f" (limit: {f['qualifier']})" if f.get("qualifier") else "") +
                               f"\nCITED [{roles(f)}]: {plain(f['evidence']['text'])[:900]}" for f in fresh)
            verdicts = {v.get("id"): v for v in self.model.ask("judge", JUDGE, body).get("verdicts") or [] if isinstance(v, dict)}
        else:
            verdicts = {}
        for f in fresh:
            v = verdicts.get(f["id"], {"verdict": "unchecked", "why": "verification was off" if not self.verify else "no verdict returned"})
            f["verdict"], f["why"] = v.get("verdict", "unchecked"), v.get("why", "")
            keep = f["verdict"] in ("supported", "partly") or not self.verify
            (self.findings if keep else self.rejected).append(f)
        self.step("check", "findings against sources", output=[{k: f[k] for k in ("id", "text", "verdict", "why")} for f in fresh])

    def _brief(self):
        rows = [{k: f.get(k) for k in ("id", "text", "stance", "qualifier", "document_id", "verdict")} for f in self.findings]
        return f"PROPOSITION\n{self.frame.get('proposition')}\n\nISSUES\n{json.dumps(self.frame['issues'], ensure_ascii=False)}\n\nCHECKED FINDINGS\n{json.dumps(rows, ensure_ascii=False)}"

    def _client_text(self, limit):
        text = "\n\n".join(f"{d['document_id']} {d['version']}\n" + "\n".join(f"[{a}] {plain(t)}" for a, t in anchors(d["text"]) if a != "TOP") for d in self.client)
        return text[:limit]

    def _offered_text(self):
        o = self.offered
        return f"{o['document_id']} | {library().judgments[o['document_id']]['title']}: {library().judgments[o['document_id']]['text'][o['start']:o['end']]}"

    def _write(self):
        from .clerk import resolve_source
        good = {f["id"]: f for f in self.findings}
        base = {"question": self.question, "strategy": self.strategy, "profile": self.profile, "proposition": self.frame.get("proposition") if hasattr(self, "frame") else None,
                "findings": self.findings, "rejected": self.rejected, "queries": self.queries, "offered": getattr(self, "offered_view", None), "stop_reason": self.stop,
                "issues": self.frame["issues"] if hasattr(self, "frame") else []}
        try:
            reply = self.model.ask("report", WRITE, f"QUESTION\n{self.question}\n\n{self._brief()}\n\nFACTS THAT WOULD MATTER\n{json.dumps(self.frame['facts_needed'], ensure_ascii=False)}"
                                   f"\n\nCLIENT RECORDS\n{self._client_text(5000)}" + (f"\n\nOFFERED PASSAGE\n{json.dumps(base['offered'], ensure_ascii=False)}" if base["offered"] else ""), 2600)
        except BudgetExceeded:
            reply = {"position": "The call limit ended this enquiry before a conclusion could be written. The checked findings are listed.", "confidence": "low"}
        views = []
        for v in reply.get("interpretations") or []:
            if isinstance(v, dict):
                v["findings"] = [i for i in v.get("findings") or [] if i in good]
                v["unsupported"] = not v["findings"]
                views.append(v)
        facts = []
        for m in reply.get("matter_facts") or []:
            if isinstance(m, dict) and m.get("text"):
                m["evidence"] = resolve_source({"document_id": m.get("document_id"), "at": m.get("at")}, self.desk)
                facts.append(m)
        offered = reply.get("offered_passage")
        if str(offered or "").strip().lower() in ("", "null", "none"):  # models sometimes write the word itself
            offered = (base["offered"] or {}).get("why") or None
        return {**base, "position": str(reply.get("position") or ""), "confidence": reply.get("confidence") or "low", "interpretations": views,
                "offered_passage": offered, "matter_facts": facts, "missing": reply.get("missing") or [],
                "next_enquiries": [n for n in reply.get("next_enquiries") or [] if isinstance(n, dict)], "uncertainty": reply.get("uncertainty") or "",
                "not_authorised": reply.get("not_authorised") or [], "client_versions": [f"{d['document_id']}:{d['version']}" for d in self.client]}
