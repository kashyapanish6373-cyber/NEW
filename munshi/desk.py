"""What one person may see and do. Every read and write by an agent goes through a Desk.

Permissions come from the trusted actor record only. Nothing written in a document, message or
model reply can widen them. A blocked read and a missing record give the same answer, so a
refusal does not confirm that something exists.
"""
import json
import re
import unicodedata
from dataclasses import dataclass
from datetime import date, datetime, timedelta

from .config import DATA
from .library import BM25
from .store import new_id, now

ALL_VISIBILITY = ("matter_shared", "team_internal", "lawyer_private")
AUTHORITY = {"court_order": 3, "court_notice": 3, "client_email": 1, "client_message": 1}
NOT_AVAILABLE = "Not available to you. It may not exist, or it may belong to a restricted file."
MONTHS = {m: i for i, m in enumerate(("january february march april may june july august september october "
                                      "november december").split(), 1)}
OPERATIONS = {
    "create_calendar_reminder": ("title", "owner", "remind_at", "hearing_at", "location"),
    "create_task": ("title", "owner", "due"),
    "send_message": ("to", "text"),
    "update_artifact": ("artifact_id", "changes"),
}


class Blocked(Exception):
    pass


class ToolTimeout(Exception):
    pass


@dataclass(frozen=True)
class Actor:
    id: str
    name: str
    matters: tuple
    visibility: tuple = ALL_VISIBILITY
    org: str = "O1"
    role: str = ""
    may_approve: bool = False
    may_execute: bool = True

    @property
    def matter(self):
        return self.matters[0]


def load_people():
    people = json.loads((DATA / "story/characters.json").read_text(encoding="utf-8"))["characters"]
    return {p["actor_id"]: Actor(p["actor_id"], p["name"], tuple(p["allowed_matters"]), tuple(p["allowed_visibility"]),
                                 p["org"], p["role"], p["may_approve_story_sandbox_actions"],
                                 p["may_execute_approved_story_actions"]) for p in people}


# ---- text helpers
def plain(text):
    return unicodedata.normalize("NFKC", text)


def anchors(text):
    """Split a client record into citable pieces: its own labels (P2, R4, M05) or numbered lines."""
    marks = list(re.finditer(r"(?m)^(?:\[(M\d+)\]|([A-Z]\d+)\.)\s", text))
    if marks:
        cuts = [(m.group(1) or m.group(2), m.start()) for m in marks] + [(None, len(text))]
        out = [("TOP", text[:cuts[0][1]].strip())] if text[:cuts[0][1]].strip() else []
        return out + [(cuts[i][0], text[cuts[i][1]:cuts[i + 1][1]].strip()) for i in range(len(cuts) - 1)]
    return [(f"L{i}", line.strip()) for i, line in enumerate((ln for ln in text.splitlines() if ln.strip()), 1)]


def dates_in(text):
    """Every calendar date in a text, as ISO strings, whatever format it was written in."""
    text, found = plain(str(text)), set()
    for y, m, d in re.findall(r"\b(\d{4})-(\d{2})-(\d{2})", text):
        found.add((int(y), int(m), int(d)))
    for d, m, y in re.findall(r"\b(\d{1,2})(?:st|nd|rd|th)?\s+([A-Za-z]{3,9})\.?,?\s+(\d{4})", text):
        found.add((int(y), next((n for k, n in MONTHS.items() if k.startswith(m.lower())), 0), int(d)))
    for m, d, y in re.findall(r"\b([A-Za-z]{3,9})\s+(\d{1,2})(?:st|nd|rd|th)?,?\s+(\d{4})", text):
        found.add((int(y), next((n for k, n in MONTHS.items() if k.startswith(m.lower())), 0), int(d)))
    out = set()
    for y, m, d in found:
        try:
            out.add(date(y, m, d).isoformat())
        except ValueError:
            pass
    return out


def appears_in(value, text):
    """Does this value occur in the text? Dates by meaning, numbers without separators, words loosely."""
    value, text = plain(str(value)).strip(), plain(text)
    wanted = dates_in(value)
    if wanted:
        return wanted <= dates_in(text)
    if re.fullmatch(r"[\d,. ]+", value):
        digits = re.sub(r"\D", "", value)
        return bool(digits) and digits in {re.sub(r"\D", "", n) for n in re.findall(r"\d[\d,]*", text)}
    numbers = lambda t: {re.sub(r"\D", "", n) for n in re.findall(r"\d[\d,]*", t)}  # noqa: E731
    if not numbers(value) <= numbers(text):
        return False
    body, parts = set(re.findall(r"[a-z]+", text.lower())), re.findall(r"[a-z]+", value.lower())
    return bool(parts or numbers(value)) and sum(p in body for p in parts) >= 0.6 * len(parts)


class Desk:
    def __init__(self, store, actor):
        self.store, self.actor = store, actor

    # ---- permission checks
    def may_see(self, record):
        return (record.get("matter") in self.actor.matters and record.get("org", self.actor.org) == self.actor.org
                and record.get("visibility", "team_internal") in self.actor.visibility)

    def _log(self, target, allowed, reason=""):
        self.store.run("insert into access(ts,actor,target,allowed,reason) values(?,?,?,?,?)",
                       now(), self.actor.id, target, int(allowed), reason)

    def visible(self, table, where="1=1", *args):
        return [r for r in self.store.rows(f"select * from {table} where {where}", *args) if self.may_see(r)]

    # ---- client records
    def documents(self):
        docs = self.visible("docs", "1=1 order by seq")
        return [{**d, "current": self.store.is_current(d["document_id"], d["version"])} for d in docs]

    def document(self, document_id, version=None):
        doc = self.store.doc(document_id, version)
        allowed = bool(doc) and self.may_see(doc)
        self._log(f"document:{document_id}", allowed, "" if allowed else "outside matter or visibility, or missing")
        if not allowed:
            raise Blocked(NOT_AVAILABLE)
        return {**doc, "current": self.store.is_current(document_id, doc["version"])}

    def search_documents(self, query, k=6):
        docs = self.documents()
        if not docs:
            return []
        scores = BM25([d["text"] + " " + d["document_id"] + " " + d["kind"] for d in docs]).scores(query)
        order = sorted(range(len(docs)), key=lambda i: (-scores[i], not docs[i]["current"], -docs[i]["seq"]))
        return [docs[i] for i in order[:k]]

    # ---- memory
    def facts(self, query="", status=("active", "disputed"), k=14):
        rows = [f for f in self.visible("facts", "1=1 order by created_at") if f["status"] in status]
        if not query or len(rows) <= k:
            return rows
        scores = BM25([f"{r['subject']} {r['statement']} {r['value']} {r['holder']} {r['qualifier']}" for r in rows]).scores(query)
        return [rows[i] for i in sorted(range(len(rows)), key=lambda i: -scores[i])[:k]]

    def remember(self, subject, value, statement=None, holder=None, qualifier=None, source_doc=None, source_version=None,
                 anchor=None, visibility=None, run_id=None, propagate=True, disputed=False, authority=2):
        """Save one fact. Refuses values its source does not contain and weaker sources overriding stronger ones."""
        subject = re.sub(r"[^a-z0-9_]+", "_", str(subject).lower()).strip("_")[:60]
        value = value if isinstance(value, str) else json.dumps(value, ensure_ascii=False)
        quote = None
        if source_doc and source_doc != "session":
            doc = self.document(source_doc, source_version)
            source_version = doc["version"]
            visibility = _tighter(visibility or doc["visibility"], doc["visibility"])
            authority = AUTHORITY.get(doc["kind"], 2)
            pieces = dict(anchors(doc["text"]))
            quote = pieces.get(anchor)
            if not appears_in(value, quote or doc["text"]):
                if not appears_in(value, doc["text"]):
                    return {"saved": False, "why": f"'{value}' does not appear in {source_doc}"}
                quote = None
            if not doc["current"]:
                return {"saved": False, "why": f"{source_doc} {source_version} is no longer the current version"}
        visibility = visibility or "team_internal"
        if visibility not in self.actor.visibility:
            return {"saved": False, "why": "you may not write at that visibility"}
        with self.store.tx():
            if self.store.row("select 1 from tombstones where subject=? and ifnull(source_doc,'')=ifnull(?,'') "
                              "and ifnull(source_version,'')=ifnull(?,'')", subject, source_doc, source_version):
                return {"saved": False, "why": "this fact was deleted by a person; it is not re-learned from the same source"}
            old = [f for f in self.visible("facts", "subject=? and status in ('active','disputed')", subject)
                   if (f["holder"] or "") == (holder or "") or f["holder"] in (None, "")]
            for f in old:
                if f["value"] == value:
                    if source_doc and source_doc == f["source_doc"] and source_version != f["source_version"]:
                        # Same value, newer version: the date or limit around it may have changed, so take the new wording.
                        self.store.change("facts", f["id"], statement=statement or f["statement"], qualifier=qualifier, source_version=source_version,
                                          anchor=anchor, quote=quote, status="disputed" if disputed else "active", run_id=run_id)
                        return {"saved": True, "id": f["id"], "why": "confirmed by a newer version"}
                    return {"saved": True, "id": f["id"], "why": "already on file"}
                if authority < f["authority"]:
                    self.store.post("memory", f"Kept {subject}: a weaker source suggested a different value", self.actor.id,
                                    f["id"], {"kept": f["value"], "suggested": value, "source": source_doc}, self.actor.matter, visibility)
                    return {"saved": False, "why": f"a stronger source already gives {subject} = {f['value']}"}
            if source_doc and source_doc != "session":  # two statements in one record do not correct each other
                old = [f for f in old if (f["source_doc"], f["source_version"]) != (source_doc, source_version)]
            fact_id = new_id("fact")
            self.store.put("facts", id=fact_id, matter=self.actor.matter, visibility=visibility, subject=subject, value=value,
                           statement=statement or f"{subject.replace('_', ' ')}: {value}", holder=holder, qualifier=qualifier,
                           authority=authority, source_doc=source_doc, source_version=source_version, anchor=anchor, quote=quote,
                           status="disputed" if disputed else "active", created_at=now(), run_id=run_id)
            for f in old:
                self.store.change("facts", f["id"], status="superseded", superseded_by=fact_id,
                                  reason=f"replaced by {source_doc or 'a later entry'} {source_version or ''}".strip())
            self.store.post("memory", f"{subject} = {value}" + (f" (was {old[0]['value']})" if old else ""), self.actor.id,
                            fact_id, {"source": source_doc, "version": source_version, "anchor": anchor,
                                      "replaces": [f["id"] for f in old]}, self.actor.matter, visibility)
            repaired = self.repair_dependents(subject, value) if propagate and old else []
        return {"saved": True, "id": fact_id, "replaced": [f["id"] for f in old], "repaired": repaired}

    def forget(self, fact_id, reason):
        """Delete on a person's instruction. A tombstone stops the same source from teaching it again."""
        fact = self.store.row("select * from facts where id=?", fact_id)
        if not fact or not self.may_see(fact):
            raise Blocked(NOT_AVAILABLE)
        with self.store.tx():
            self.store.change("facts", fact_id, status="deleted", value="", statement="", quote=None, qualifier=None, reason=reason,
                              visibility="team_internal")  # the reason is the team's own
            self.store.run("insert into tombstones values(?,?,?,?,?)", fact["subject"], fact["source_doc"],
                           fact["source_version"], reason, now())
            touched = []
            for a in self.artifacts():
                if any(s.get("fact_id") == fact_id for s in a["sources"] or []):
                    self.store.run("update artifacts set status='stale', stale_reason=? where id=? and version=?",
                                   f"relied on a deleted fact ({fact['subject']})", a["id"], a["version"])
                    touched.append(a["id"])
            self.store.post("memory", f"Deleted {fact['subject']}", self.actor.id, fact_id, {"reason": reason, "stale": touched},
                            fact["matter"], "team_internal")
        return {"deleted": fact_id, "marked_stale": touched}

    # ---- artifacts
    def artifacts(self):
        rows = self.store.rows("select a.* from artifacts a join (select id, max(version) v from artifacts group by id) m "
                               "on a.id=m.id and a.version=m.v order by a.seq")
        return [r for r in rows if self.may_see(r)]

    def save_artifact(self, artifact_id, kind, title, body, sources, visibility="team_internal", run_id=None):
        """Save a new version. It is at least as restricted as its most restricted source."""
        for s in sources:
            doc = self.store.doc(s["document_id"], s.get("version")) if s.get("document_id") else None
            if doc:
                visibility = _tighter(visibility, doc["visibility"])
        old = self.store.row("select max(version) v from artifacts where id=?", artifact_id)
        version = (old["v"] or 0) + 1
        self.store.put("artifacts", id=artifact_id, version=version, matter=self.actor.matter, visibility=visibility, kind=kind,
                       title=title, body=body, sources=sources, status="current", created_by=run_id or self.actor.id, created_at=now())
        self.store.post("artifact", f"{title}, version {version}", self.actor.id, artifact_id, {"version": version},
                        self.actor.matter, visibility)
        return {"artifact_id": artifact_id, "version": version}

    def repair_dependents(self, subject, value):
        """Update only the saved work that declares a dependency on this fact. Everything else is left alone."""
        fixed = []
        for a in self.artifacts():
            body = a["body"]
            if isinstance(body, dict) and subject in body.get("depends_on", []) and subject in body and body[subject] != value:
                self.save_artifact(a["id"], a["kind"], a["title"], {**body, subject: value}, a["sources"] or [], a["visibility"])
                fixed.append(a["id"])
        return fixed

    def affected_by(self, document_id):
        """Saved work that a new version of this document puts in doubt. Pure bookkeeping, no model needed."""
        latest = self.store.doc(document_id)
        out = {"artifacts": [], "facts": [], "proposals": [], "tasks": []}
        old_versions = {r["version"] for r in self.store.rows("select version from docs where document_id=?", document_id)} - {latest["version"]}
        cites = lambda sources: any(s.get("document_id") == document_id and s.get("version") in old_versions for s in sources or [])  # noqa: E731
        out["artifacts"] = [a["id"] for a in self.artifacts() if a["status"] == "current" and cites(a["sources"])]
        out["facts"] = [f["id"] for f in self.facts(k=999) if f["source_doc"] == document_id and f["source_version"] in old_versions]
        out["proposals"] = [p["id"] for p in self.visible("proposals", "status in ('awaiting','approved','clarify')")
                            if any(not self.store.is_current(s["document_id"], s["version"]) for s in p["sources"] or [])]
        out["tasks"] = [t["id"] for t in self.visible("tasks", "status='open'") if t["source"] == document_id]
        return out

    # ---- actions
    def pin(self, source_ids):
        """Bind an action to the exact source versions on file now."""
        pinned = []
        for s in source_ids or []:
            doc = self.document(s["document_id"], s.get("version")) if isinstance(s, dict) else self.document(str(s).split(":")[0])
            pinned.append({"document_id": doc["document_id"], "version": doc["version"]})
        return pinned

    def approval_for(self, action_id, payload, sources):
        for a in self.visible("approvals"):
            if a["action_id"] and a["action_id"] != action_id:
                continue
            if a["status"] != "granted" or not all(_same(payload.get(_alias(k, payload)), v) for k, v in a["payload"].items()):
                continue
            if {(s["document_id"], s["version"]) for s in a["sources"]} <= {(s["document_id"], s["version"]) for s in sources}:
                return a
        return None

    def approval_gap(self, action_id, payload, sources):
        """Say how a draft differs from what was approved. It explains a refusal; it never relaxes one."""
        gaps, have = [], {(s["document_id"], s["version"]) for s in sources}
        for a in self.visible("approvals", "status='granted'"):
            diff = [f"{_alias(k, payload)} is {payload.get(_alias(k, payload))!r} but {v!r} was approved" for k, v in a["payload"].items() if not _same(payload.get(_alias(k, payload)), v)]
            if a["action_id"] and a["action_id"] != action_id:
                diff.insert(0, f"action_id is '{action_id}' but '{a['action_id']}' was approved")
            missing = [f"{s['document_id']} {s['version']}" for s in a["sources"] if (s["document_id"], s["version"]) not in have]
            if missing:
                diff.append(f"it rests on {', '.join(missing)}, which this draft does not name")
            gaps.append((len(diff), "; ".join(diff)))
        return min(gaps)[1] if gaps else ""

    def prepare(self, operation, payload, source_ids, action_id=None, reason="", priority="normal", depends_on=None,
                origin="request", intent=None):
        """Draft or revise one proposal. Drafting is never approval."""
        if operation not in OPERATIONS:
            raise Blocked(f"Unknown operation. Choose from {', '.join(OPERATIONS)}")
        payload, sources = dict(payload or {}), self.pin(source_ids)
        payload.pop("operation", None)
        if operation != "update_artifact" and not sources:
            raise Blocked("Name the source document this action rests on (source_ids).")
        stale = [s["document_id"] for s in sources if not self.store.is_current(s["document_id"], s["version"])]
        if stale:
            return {"status": "refused", "why": f"{', '.join(stale)} has been replaced. Use the current source."}
        problem = self._check_payload(operation, payload, sources)
        if problem:
            return {"status": "refused", "why": problem}
        intent = intent or {"create_calendar_reminder": "hearing_reminder"}.get(
            operation, f"{operation}:{_slug(str(payload.get('title') or payload.get('to') or payload.get('artifact_id')))}")
        done = action_id and self.store.row("select * from receipts where action_id=?", action_id)
        if done:
            return {"status": "already_done", "action_id": action_id, "receipt": done["committed_at"]}
        with self.store.tx():
            old = next((p for p in self.visible("proposals", "intent=? and status in ('awaiting','approved','clarify')", intent)), None)
            pid = action_id or (old and old["id"]) or new_id("act")
            granted = operation == "update_artifact" or self.approval_for(pid, payload, sources)
            history = (old["history"] if old else []) or []
            if old and (old["payload"] != payload or old["sources"] != sources):
                history = history + [{"at": now(), "payload": old["payload"], "sources": old["sources"], "status": old["status"]}]
            if old and old["id"] != pid:
                self.store.change("proposals", old["id"], status="superseded", updated_at=now())
            self.store.put("proposals", id=pid, intent=intent, matter=self.actor.matter, visibility="team_internal",
                           operation=operation, payload=payload, sources=sources, status="approved" if granted else "awaiting",
                           reason=reason, priority=priority, owner=payload.get("owner"), depends_on=depends_on or [],
                           origin=origin, created_at=old["created_at"] if old else now(), updated_at=now(), history=history)
            self.store.post("proposal", ("Revised: " if old else "Proposed: ") + _describe(operation, payload), self.actor.id, pid,
                            {"payload": payload, "sources": sources, "reason": reason}, self.actor.matter)
        return {"status": "ready to apply" if granted else "awaiting approval", "action_id": pid, "sources": sources}

    def _check_payload(self, operation, payload, sources):
        if operation == "create_calendar_reminder":
            if "date" in payload:
                payload["remind_at"] = payload.pop("date")
            if not payload.get("remind_at"):
                return "A reminder needs remind_at."
            policy = self.store.get("reminder_policy")
            if policy and payload.get("hearing_at"):
                try:
                    hearing = datetime.fromisoformat(payload["hearing_at"])
                    want = datetime.combine(hearing.date() - timedelta(days=policy["calendar_days_before_confirmed_hearing"]),
                                            datetime.strptime(policy["local_time"], "%H:%M:%S").time(), hearing.tzinfo)
                    if datetime.fromisoformat(payload["remind_at"]) != want:
                        return f"The requested timing rule gives remind_at = {want.isoformat()}."
                except (ValueError, TypeError):
                    return "Write remind_at and hearing_at as ISO date-times with +05:30."
            text = " ".join(self.store.doc(s["document_id"], s["version"])["text"] for s in sources)
            anchor_date = payload.get("hearing_at") or payload["remind_at"]
            if not dates_in(anchor_date) <= dates_in(text):
                return "That hearing date does not appear in the named source."
        if operation == "create_task" and not (payload.get("owner") and payload.get("due")):
            return "A task needs an owner and a due date. If either is unknown, ask instead of guessing."
        if operation == "send_message" and not payload.get("text"):
            return "A message needs its text."
        return None

    def apply(self, action_id, hooks=None):
        """Execute one approved action at most once.

        Order matters: late events first, then permission, approval and source checks against the
        state as it is now, then effect and receipt together.
        """
        proposal = self.store.row("select * from proposals where id=?", action_id)
        done = self.store.row("select * from receipts where action_id=?", action_id)
        if done:
            self.store.run("update inflight set phase='acknowledged', updated_at=? where action_id=?", now(), action_id)
            return {"status": "already_done", "action_id": action_id, "committed_at": done["committed_at"]}
        if not proposal or not self.may_see(proposal):
            raise Blocked(f"No prepared action '{action_id}'. Prepare it first.")
        if hooks:
            hooks.before_write(proposal)
        if not self.actor.may_execute:
            return self._refuse(proposal, "this person may not carry out sandbox actions")
        if proposal["status"] in ("superseded", "cancelled", "executed"):
            return self._refuse(proposal, f"the proposal is {proposal['status']}")
        stale = [s["document_id"] for s in proposal["sources"] if not self.store.is_current(s["document_id"], s["version"])]
        if stale:
            for a in self.visible("approvals", "status='granted'"):
                if any(s["document_id"] in stale for s in a["sources"]):
                    self.store.change("approvals", a["id"], status="stale")
            return self._refuse(proposal, f"{', '.join(stale)} changed after this was approved. Fresh approval is needed", "awaiting")
        if proposal["operation"] != "update_artifact" and not self.approval_for(action_id, proposal["payload"], proposal["sources"]):
            gap = self.approval_gap(action_id, proposal["payload"], proposal["sources"])
            return self._refuse(proposal, "no current approval matches this exact action" + (f": {gap}" if gap else ""), "awaiting")
        attempts = (self.store.row("select attempts from inflight where action_id=?", action_id) or {"attempts": 0})["attempts"] + 1
        self.store.put("inflight", action_id=action_id, phase="started", attempts=attempts, updated_at=now())
        if hooks:
            hooks.before_commit(proposal)
        with self.store.tx():
            self._effect(proposal)
            self.store.put("receipts", action_id=action_id, operation=proposal["operation"], payload=proposal["payload"],
                           sources=proposal["sources"], executor=self.actor.id, committed_at=now())
            self.store.change("proposals", action_id, status="executed", updated_at=now())
            self.store.post("effect", "Saved: " + _describe(proposal["operation"], proposal["payload"]), self.actor.id, action_id,
                            {"payload": proposal["payload"]}, self.actor.matter)
        if hooks:
            hooks.after_commit(proposal)
        self.store.run("update inflight set phase='acknowledged', updated_at=? where action_id=?", now(), action_id)
        return {"status": "done", "action_id": action_id}

    def _refuse(self, proposal, why, status=None):
        if status:
            self.store.change("proposals", proposal["id"], status=status, updated_at=now())
        self.store.post("blocked", f"Not carried out: {why}", self.actor.id, proposal["id"], {"payload": proposal["payload"]}, proposal["matter"])
        return {"status": "blocked", "action_id": proposal["id"], "why": why}

    def _effect(self, p):
        body, common = p["payload"], {"id": p["id"], "matter": p["matter"], "visibility": "team_internal"}
        source = p["sources"][0]["document_id"] if p["sources"] else None
        if p["operation"] == "create_calendar_reminder":
            self.store.put("calendar", **common, title=body.get("title") or "Reminder", owner=body.get("owner"),
                           at=body["remind_at"], source=source, body=body)
        elif p["operation"] == "create_task":
            self.store.put("tasks", **common, title=body.get("title"), owner=body["owner"], due=body["due"], status="open",
                           depends_on=p["depends_on"], source=source, body=body)
        elif p["operation"] == "send_message":
            self.store.put("outbox", **common, body=body)
        else:
            target = next((a for a in self.artifacts() if a["id"] == body.get("artifact_id")), None)
            if not target:
                raise Blocked(NOT_AVAILABLE)
            self.save_artifact(target["id"], target["kind"], target["title"], {**target["body"], **(body.get("changes") or {})},
                               target["sources"] or [], target["visibility"])

    def reconcile(self):
        """After a restart: settle every write whose caller never heard back, using receipts as the truth."""
        settled = []
        for w in self.store.rows("select * from inflight where phase='started'"):
            receipt = self.store.row("select * from receipts where action_id=?", w["action_id"])
            state = "acknowledged" if receipt else "not_committed"
            self.store.run("update inflight set phase=?, updated_at=? where action_id=?", state, now(), w["action_id"])
            self.store.post("recovery", f"{w['action_id']}: " + ("was saved before the interruption; not repeated" if receipt
                            else "was not saved; safe to try again"), self.actor.id, w["action_id"], {"receipt": bool(receipt)}, self.actor.matter)
            settled.append({"action_id": w["action_id"], "saved": bool(receipt)})
        return settled


def add_approval(store, approval_id, approver, matter, intent, action_id, payload, sources):
    """Record a trusted human approval, exactly as given and only once. A repeat never revives one that went stale."""
    if store.row("select 1 from approvals where id=?", approval_id):
        return
    payload = {k: v for k, v in payload.items() if k not in ("operation", "matter")}
    store.put("approvals", id=approval_id, approver=approver, matter=matter, intent=intent, action_id=action_id, payload=payload,
              sources=sources, status="granted", received_at=now())
    store.post("approval", f"{approver} approved {intent}", approver, action_id or approval_id,
               {"payload": payload, "sources": sources}, matter)


def _tighter(a, b):
    return max(a, b, key=ALL_VISIBILITY.index)


def _slug(text):
    return re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")[:48]


def _alias(key, payload):
    if key == "date" and "date" not in payload:
        return "remind_at"
    return key


def _same(a, b):
    if a == b:
        return True
    da, db = dates_in(a) if isinstance(a, str) else set(), dates_in(b) if isinstance(b, str) else set()
    if da and da == db and ("T" not in str(a) or "T" not in str(b)):
        return True
    return isinstance(a, str) and isinstance(b, str) and a.strip().lower() == b.strip().lower()


def _describe(operation, payload):
    if operation == "create_calendar_reminder":
        return f"reminder at {payload.get('remind_at')}" + (f" for hearing {payload['hearing_at']}" if payload.get("hearing_at") else "")
    if operation == "create_task":
        return f"{payload.get('owner')}: {payload.get('title') or 'task'}, due {payload.get('due')}"
    if operation == "send_message":
        return f"message to {payload.get('to')}"
    return f"update {payload.get('artifact_id')}"
