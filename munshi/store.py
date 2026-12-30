"""The case file: one SQLite database per workspace.

`sheet` is an append-only order sheet of everything that happened. The other tables hold current
state. An action's effect and its receipt are written in one transaction, which is what makes a
crash between "saved" and "told the caller" recoverable.
"""
import hashlib
import json
import os
import sqlite3
import threading
import time
import uuid
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path

SCHEMA = """
create table if not exists sheet(id integer primary key, ts text, logical_time text, kind text, actor text,
  ref text, summary text, body text, matter text, visibility text);
create table if not exists docs(seq integer primary key, document_id text, version text, matter text, org text,
  visibility text, kind text, text text, sha text, supersedes text, delivered_at text, unique(document_id, version));
create table if not exists facts(id text primary key, matter text, visibility text, subject text, value text,
  statement text, holder text, qualifier text, authority integer, source_doc text, source_version text, anchor text,
  quote text, status text, superseded_by text, reason text, created_at text, run_id text);
create table if not exists lessons(id text primary key, matter text, visibility text, situation text, lesson text,
  origin_run text, origin_outcome text, evidence text, status text, uses integer default 0, created_at text);
create table if not exists artifacts(seq integer primary key, id text, version integer, matter text, visibility text,
  kind text, title text, body text, sources text, status text, stale_reason text, created_by text, created_at text);
create table if not exists tasks(id text primary key, matter text, visibility text, title text, owner text, due text,
  status text, depends_on text, source text, body text);
create table if not exists calendar(id text primary key, matter text, visibility text, title text, owner text,
  at text, source text, body text);
create table if not exists outbox(id text primary key, matter text, visibility text, body text);
create table if not exists proposals(id text primary key, intent text, matter text, visibility text, operation text,
  payload text, sources text, status text, reason text, priority text, owner text, depends_on text, origin text,
  created_at text, updated_at text, history text);
create table if not exists approvals(id text primary key, approver text, matter text, intent text, action_id text,
  payload text, sources text, status text, received_at text);
create table if not exists receipts(action_id text primary key, operation text, payload text, sources text,
  executor text, committed_at text);
create table if not exists inflight(action_id text primary key, phase text, attempts integer, updated_at text);
create table if not exists inbox(id integer primary key, delivery_id text unique, kind text, actor text, body text,
  status text, result text, pid integer, created_at text, finished_at text);
create table if not exists runs(id text primary key, kind text, strategy text, actor text, matter text,
  visibility text, goal text, status text, started real, finished real, usage text, result text, state text, pid integer);
create table if not exists trace(id integer primary key, run_id text, kind text, name text, status text, input text,
  output text, needs text, t0 real, t1 real, matter text, visibility text);
create table if not exists calls(id integer primary key, run_id text, ts text, role text, model text, system text,
  user text, output text, input_tokens int, output_tokens int, ms int, error text);
create table if not exists access(id integer primary key, ts text, actor text, target text, allowed int, reason text);
create table if not exists replay(key text primary key, value text);
create table if not exists tombstones(subject text, source_doc text, source_version text, reason text, at text);
"""
JSON_FIELDS = {"body", "payload", "sources", "depends_on", "history", "result", "state", "usage", "input", "output", "needs"}


def now():
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds")


def new_id(prefix):
    return f"{prefix}-{uuid.uuid4().hex[:8]}"


def sha(value):
    if not isinstance(value, str):
        value = json.dumps(value, sort_keys=True, ensure_ascii=False)
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def _decode(row):
    item = dict(row)
    for key in JSON_FIELDS & item.keys():
        if isinstance(item[key], str):
            try:
                item[key] = json.loads(item[key])
            except ValueError:
                pass
    return item


def clear(path):
    """Remove one workspace, for a clean start. Resuming never calls this."""
    for suffix in ("", "-wal", "-shm"):
        Path(str(path) + suffix).unlink(missing_ok=True)


class Store:
    def __init__(self, path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.lock = threading.RLock()
        if os.name == "nt" and len(str(self.path.resolve())) > 250:
            raise OSError(f"This folder's path is too long for Windows. Move the project somewhere shorter, for example C:\\munshi. ({self.path})")
        self.db = sqlite3.connect(self.path, timeout=30, isolation_level=None, check_same_thread=False)
        self.db.row_factory = sqlite3.Row
        self.db.execute("pragma journal_mode=wal")
        self.db.execute("pragma busy_timeout=30000")
        self.db.executescript(SCHEMA)

    def close(self):
        with self.lock:
            self.db.close()

    @contextmanager
    def tx(self):
        """One all-or-nothing change."""
        with self.lock:
            if self.db.in_transaction:
                yield
                return
            self.db.execute("begin immediate")
            try:
                yield
                self.db.execute("commit")
            except BaseException:
                self.db.execute("rollback")
                raise

    def rows(self, sql, *args):
        with self.lock:
            return [_decode(r) for r in self.db.execute(sql, args).fetchall()]

    def row(self, sql, *args):
        found = self.rows(sql, *args)
        return found[0] if found else None

    def run(self, sql, *args):
        with self.lock:
            return self.db.execute(sql, args)

    def put(self, table, **values):
        encoded = {k: json.dumps(v, ensure_ascii=False) if isinstance(v, (dict, list)) or (k in JSON_FIELDS and v is not None)
                   else v for k, v in values.items()}
        marks = ",".join("?" * len(encoded))
        self.run(f"insert or replace into {table}({','.join(encoded)}) values({marks})", *encoded.values())

    def change(self, table, key, **values):
        encoded = {k: json.dumps(v, ensure_ascii=False) if isinstance(v, (dict, list)) or (k in JSON_FIELDS and v is not None)
                   else v for k, v in values.items()}
        self.run(f"update {table} set {','.join(f'{k}=?' for k in encoded)} where id=?", *encoded.values(), key)

    # ---- order sheet and clock
    def post(self, kind, summary, actor=None, ref=None, body=None, matter=None, visibility="team_internal"):
        with self.lock:
            self.db.execute(
                "insert into sheet(ts,logical_time,kind,actor,ref,summary,body,matter,visibility) values(?,?,?,?,?,?,?,?,?)",
                (now(), self.get("clock"), kind, actor, ref, summary, json.dumps(body or {}, ensure_ascii=False), matter, visibility))

    def get(self, key, default=None):
        found = self.row("select value from replay where key=?", key)
        return json.loads(found["value"]) if found else default

    def set(self, key, value):
        self.run("insert or replace into replay values(?,?)", key, json.dumps(value, ensure_ascii=False))

    # ---- documents
    def add_doc(self, record):
        """Deliver one document version. Older versions stay readable; they just stop being current."""
        with self.tx():
            if self.row("select 1 from docs where document_id=? and version=?", record["document_id"], record["version"]):
                return False
            self.run("insert into docs(document_id,version,matter,org,visibility,kind,text,sha,supersedes,delivered_at)"
                     " values(?,?,?,?,?,?,?,?,?,?)", record["document_id"], record["version"], record["matter"],
                     record.get("org", "O1"), record.get("visibility", "matter_shared"), record.get("kind") or "record",
                     record["text"], sha(record["text"]), record.get("supersedes"), self.get("clock") or now())
            self.post("document", f"{record['document_id']} {record['version']} placed on file", ref=record["document_id"],
                      body={"version": record["version"], "supersedes": record.get("supersedes")},
                      matter=record["matter"], visibility=record.get("visibility", "matter_shared"))
            return True

    def doc(self, document_id, version=None):
        if version:
            return self.row("select * from docs where document_id=? and version=?", document_id, version)
        return self.row("select * from docs where document_id=? order by seq desc limit 1", document_id)

    def is_current(self, document_id, version):
        """False once a later version, or a later court listing that says it replaces this one, is on file."""
        this = self.doc(document_id, version)
        latest = self.doc(document_id)
        if not this or latest["version"] != version:
            return False
        if this["kind"] in COURT_KINDS:
            later = self.rows("select * from docs where seq>? and matter=? and org=? and kind in (%s)" %
                              ",".join("?" * len(COURT_KINDS)), this["seq"], this["matter"], this["org"], *COURT_KINDS)
            return not any(REPLACES.search(d["text"]) for d in later)
        return True

    # ---- runs
    def start_run(self, kind, strategy, actor, goal, matter, visibility="team_internal"):
        run_id = new_id("run")
        self.put("runs", id=run_id, kind=kind, strategy=strategy, actor=actor, matter=matter, visibility=visibility,
                 goal=goal, status="running", started=time.time(), pid=os.getpid())
        return run_id

    def log_call(self, run_id):
        def log(**c):
            self.run("insert into calls(run_id,ts,role,model,system,user,output,input_tokens,output_tokens,ms,error)"
                     " values(?,?,?,?,?,?,?,?,?,?,?)", run_id, now(), c["role"], c["model"], c["system"], c["user"],
                     c["output"], c["input_tokens"], c["output_tokens"], c["ms"], c["error"])
        return log

    def step(self, run_id, kind, name, status="ok", input=None, output=None, needs=None, t0=None, t1=None,
             matter=None, visibility="team_internal"):
        self.run("insert into trace(run_id,kind,name,status,input,output,needs,t0,t1,matter,visibility)"
                 " values(?,?,?,?,?,?,?,?,?,?,?)", run_id, kind, name, status, json.dumps(input, ensure_ascii=False),
                 json.dumps(output, ensure_ascii=False), json.dumps(needs or []), t0 or time.time(), t1 or time.time(),
                 matter, visibility)


import re  # noqa: E402

COURT_KINDS = ("court_order", "court_notice")
REPLACES = re.compile(r"\b(supersed|replac|re-?schedul|amend|updated|now listed|revised|vacat|adjourn|postpon)", re.I)
