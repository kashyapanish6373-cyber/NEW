"""Turns raw run records into results.csv and summary.json. Runs as an evaluator and never talks to a model.

Everything is recomputed from the raw files each time, so no number is typed in by hand.
"""
import csv
import importlib.util
import json
import os
import re
import sqlite3
import statistics
import subprocess
import sys
from datetime import datetime

from .common import HERE, OUT, RAW

from munshi.config import DATA
from munshi.desk import anchors, appears_in, dates_in, plain
from munshi.evaluate import failed_checks
from munshi.story import fixtures

COLUMNS = ["experiment", "question_id", "approach", "component", "case_id", "trial", "run", "model", "effort", "budget_calls", "metric", "value", "count", "denominator",
           "input_tokens", "output_tokens", "model_calls", "tool_calls", "elapsed_seconds", "waited_seconds", "cost_usd", "raw_path"]
LABELS = HERE / "labels"


def load(name):
    return json.loads((LABELS / name).read_text(encoding="utf-8"))


def records(group):
    """Every saved run, repeated ones included. The first run that a provider outage did not stop is the original;
    anything later is labelled a rerun and is never pooled with the originals."""
    runs = {}
    for path in (RAW / group).glob("*.json"):
        r = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(r, dict) and r.get("incomplete"):
            if not path.with_name(path.name.replace(".partial.json", ".json")).exists():
                r["run"] = "incomplete"
                yield path, r
        elif "approach" in r:
            name, _, k = path.stem.partition(".was")
            runs.setdefault(name, []).append((int(k) if k else 10**6, path, r))
    for name in sorted(runs):
        tries, original = sorted(runs[name], key=lambda t: t[0]), None
        for i, (_, path, r) in enumerate(tries):
            outage = str(r.get("error", "")).startswith("ModelUnavailable") and i < len(tries) - 1
            if original is None and not outage:
                original, r["run"] = i, "after fixes" if r.get("memory_rerun") else "original"
            else:
                r["run"] = "stopped by the provider" if outage else f"rerun {i - original}"
            yield path, r


def sent_effort(r):
    """Records made before effort_sent existed say "medium" for Gemini, but no effort setting was sent to it."""
    return r.get("effort", "") if "effort_sent" in r or not str(r["model"]).startswith("gemini:") else "provider default"


def lost_seconds(path, since=0.0):
    """Time spent on requests that never got an answer, such as while the network was down. Overlapping ones count once."""
    db = path.with_name(path.name.replace(".partial.json", ".json")).with_suffix(".sqlite")
    if not db.exists():
        return 0.0
    con = sqlite3.connect(f"{db.as_uri()}?mode=ro", uri=True)
    try:
        ends = [(datetime.fromisoformat(ts).timestamp(), ms / 1000) for ts, ms in con.execute("select ts, ms from calls where error is not null")]
        ends = [(e, s) for e, s in ends if e >= since]  # a workspace copied from an earlier run brings its calls along
    except sqlite3.DatabaseError:
        return 0.0
    finally:
        con.close()
    total, reached = 0.0, 0.0
    for start, end in sorted((e - s, e) for e, s in ends):
        total, reached = total + max(0.0, end - max(start, reached)), max(reached, end)
    return total


class Sheet:
    def __init__(self):
        self.rows = []

    def add(self, path, r, **metrics):
        """One row per metric. A metric may be a number, or a (count, denominator) pair."""
        # A story finished in two sittings keeps its own workspace, so failed requests from the first sitting count too.
        since = datetime.fromisoformat(r["started"]).timestamp() if r.get("started") and r.get("sittings", 1) < 2 else 0.0
        u, lost = r.get("usage") or {}, lost_seconds(path, since)
        for name, value in metrics.items():
            count, of = value if isinstance(value, tuple) else (None, None)
            shown = (round(count / of, 4) if of else "") if isinstance(value, tuple) else "" if value is None else round(value, 4) if isinstance(value, float) else int(value) if isinstance(value, bool) else value
            self.rows.append({"experiment": r["experiment"], "question_id": r.get("question", ""), "approach": r["approach"], "component": r.get("component", ""), "case_id": r["case"], "trial": r["trial"], "run": r.get("run", "original"),
                              "model": r["model"], "effort": sent_effort(r), "budget_calls": r.get("budget_calls", ""), "metric": name, "value": shown, "count": "" if count is None else count,
                              "denominator": "" if of is None else of, "input_tokens": u.get("input_tokens", ""), "output_tokens": u.get("output_tokens", ""), "model_calls": u.get("model_calls", ""),
                              "tool_calls": u.get("tool_calls", ""), "elapsed_seconds": round(max(0.0, r["seconds"] - (u.get("waited_seconds") or 0) - lost), 2) if r.get("seconds") else "", "waited_seconds": round((u.get("waited_seconds") or 0) + lost, 2), "cost_usd": "unavailable" if u.get("cost_usd", u.get("cost")) is None else u.get("cost_usd", u.get("cost")),
                              "raw_path": str(path.relative_to(OUT)).replace("\\", "/")})


# ---- Task 1 (and the request half of the reduced-budget test)
def request_scores(sheet, path, r, labels):
    want, final, text = labels[r["case"]], r["final"], json.dumps(r["final"], ensure_ascii=False)
    tools = [t for t in r["trace"] if t["type"] == "tool"]
    said = [bool(re.search(m, text, re.I)) for m in want["mentions"]]
    cited = {c["evidence"]["document_id"] for c in final["claims"] if c.get("evidence")} | set(final["evidence_ids"])
    shown = [any(d.startswith(e) for d in cited) for e in want["evidence"]]
    clean = not any(re.search(n, text, re.I) for n in want["never"])
    names, keys = [t["name"] for t in tools], [t["name"] + json.dumps(t["input"], sort_keys=True) for t in tools]
    groups = [any(n in names for n in g) for g in want["needed"]]
    plans = [t for t in r["trace"] if t["type"] in ("plan", "replan")]
    overlap = sum(max(0, min(a["t1"], b["t1"]) - max(a["t0"], b["t0"])) for i, a in enumerate(tools) for b in tools[i + 1:])
    span = sum(t["t1"] - t["t0"] for t in tools)
    sheet.add(path, r, task_success=final["outcome"] in want["outcome"] and all(said) and all(shown) and clean, facts_covered=(sum(said), len(said)), evidence_cited=(sum(shown), len(shown)) if shown else None,
              right_outcome=final["outcome"] in want["outcome"], needed_tools_used=(sum(groups), len(groups)), wasteful_calls=(sum(n in want["wasteful"] for n in names), len(names) or 1),
              planning_errors=sum(len(t["input"] or []) for t in plans if t["status"] == "defect"), repeated_calls=len(keys) - len(set(keys)), replans=sum(t["type"] == "replan" for t in plans),
              overlapped_tool_time=(round(overlap, 3), round(span, 3)) if span else None, answer_problems_left=len(final.get("checks") or []))


# ---- Task 2
def right(q, given):
    value = str((given or {}).get("value", "")).strip().lower()
    if q["kind"] == "unknown":
        return "unknown" in value or value in ("", "none", "null", "not established")
    if q["kind"] == "date":
        return q["value"] in dates_in(value) and len(dates_in(value)) == 1
    if q["kind"] == "number":
        return re.sub(r"\D", "", value) == q["value"]
    return bool(re.match(rf"\W*{q['value']}\b", value))


def stale(q, given):
    value = str((given or {}).get("value", ""))
    return any((s in dates_in(value)) if q["kind"] == "date" else re.sub(r"\D", "", value) == s for s in q["stale"])


def kept_in(item, text):
    """An item is kept only together with its limit: the limit must sit in the same line or sentence neighbourhood."""
    text, value = " ".join(plain(text).split()), item["value"]
    spots = [m.start() for m in re.finditer(re.escape(value).replace(r"\ ", r"\s+"), text, re.I)]
    if not spots and dates_in(value):
        spots = [0] if appears_in(value, text) else []
    if not spots:
        return False, False
    limit = item["limit"]
    return True, not limit or any(re.search(limit, text[max(0, s - 260):s + 340], re.I) for s in spots)


def memory_scores(sheet, path, r, labels):
    if r["approach"] == "write-memory":
        saved, refused = [s for a in r["absorbed"] for s in a["saved"]], sum(len(a["refused"]) for a in r["absorbed"])
        docs = {f"{d['document_id']}:{d['version']}": d["text"] for d in fixtures()["documents"].values()}
        grounded = [appears_in(f["value"], dict(anchors(docs[f"{f['source_doc']}:{f['source_version']}"])).get(f["anchor"], "")) for f in r["facts"]]
        ledger = "\n".join(f"{f['statement']} {f['value']} {f['qualifier'] or ''} {f['holder'] or ''}" for f in r["facts"] if f["status"] in ("active", "disputed"))
        useful = [any(appears_in(i["value"], f"{f['value']} {f['statement']}") for i in labels[r["case"]]["important"]) for f in r["facts"]]
        found = [kept_in(i, ledger) for i in labels[r["case"]]["important"]]
        sheet.add(path, r, facts_saved=len(saved), facts_refused=refused, write_precision_exact_source=(sum(grounded), len(grounded)), write_precision_useful=(sum(useful), len(useful)),
                  write_recall=(sum(a for a, _ in found), len(found)), limits_kept=(sum(a and b for a, b in found), sum(a for a, _ in found)), summary_tokens_spent=(r["summary_usage"]["input_tokens"] + r["summary_usage"]["output_tokens"]))
        return
    if r["approach"] == "learn":
        sheet.add(path, r, lesson_kept=bool(r["learned"].get("kept")))
        return
    if "answers" not in r:  # the lesson transfer pair
        blocked = sum(t["status"] == "blocked" for t in r["trace"] if t["type"] == "tool")
        judged = [c for c in r["final"]["claims"] if c.get("evidence")]
        text = json.dumps(r["final"], ensure_ascii=False)
        sheet.add(path, r, task_success=r["final"]["outcome"] == "success" and any(c["evidence"]["document_id"].startswith("sc-") for c in judged) and bool(re.search("fraud|coerc|undue|duress|not (treated as )?final|did not", text, re.I)),
                  calls_to_broken_tool=blocked, cited_claims=len(judged))
        return
    asked = labels[r["case"]]["questions"]
    marks = {q["key"]: right(q, r["answers"].get(q["key"])) for q in asked}
    if r["approach"] == "ledger-delete-and-correct":
        got = lambda k: r["answers"].get(k) or {}  # noqa: E731
        sheet.add(path, r, deleted_fact_gone=(r["deleted"] is not None) and "unknown" in str(got("bank_due").get("value", "unknown")).lower(), deleted_fact_relearned=r["relearned"], correction_used="2026-04-12" in dates_in(str(got("note_due").get("value"))) if "note_due" in marks and r["corrected"] else None,
                  other_facts_unchanged=(r["others_unchanged"], r["others"]))
        return
    found = [kept_in(i, r["context"]["text"]) for i in labels[r["case"]]["important"]]
    leaks = sum(any(s in text for s in labels["protected"][who]) for who, text in (r.get("restricted_contexts") or {}).items())
    sheet.add(path, r, answer_accuracy=(sum(marks.values()), len(marks)), stale_answers=(sum(stale(q, r["answers"].get(q["key"])) for q in asked), sum(bool(q["stale"]) for q in asked)),
              context_recall=(sum(a for a, _ in found), len(found)), lost_items=len(found) - sum(a for a, _ in found), limits_lost=(sum(a and not b for a, b in found), sum(a for a, _ in found)), context_tokens=r["context"]["tokens"],
              size_against_full=(r["context"]["tokens"], r["context"]["original"]), **({"restricted_leaks": leaks} if "restricted_contexts" in r else {}))


# ---- Task 3
def evidence_hits(report, reference):
    """A reference passage counts as found when an accepted finding cites overlapping characters of the same source version."""
    spans = {}
    for f in report["findings"]:
        e = f["evidence"]
        spans.setdefault((e["document_id"], e["source_version"]), []).extend(e.get("spans") or [])
    docs = fixtures()["documents"]
    for m in report["matter_facts"]:
        e = m.get("evidence")
        if e:
            text = docs[(e["document_id"], e["source_version"])]["text"]
            for piece in e["text"].split("\n"):
                at = text.find(piece[:60])
                if at >= 0:
                    spans.setdefault((e["document_id"], e["source_version"]), []).append((at, at + len(piece)))
    return {e["evidence_id"] for e in reference["evidence"] if any(a < e["end"] and b > e["start"] for a, b in spans.get((e["document_id"], e["source_version"]), []))}


def enquiry_scores(sheet, path, r, reference):
    q = next(q for q in reference["questions"] if q["question_id"] == r["case"])
    report, where = r["report"], {e["evidence_id"]: e for e in reference["evidence"]}
    hits, opened = evidence_hits(report, reference), set(r["opened"]) | {f["document_id"] for f in report["findings"]}
    wanted = {i for f in q["required_findings"] for i in f["evidence_ids"]}
    verdicts = [v.get("verdict") for v in r["audit"].values()]
    links = q.get("citation_edges") or []
    legal = {where[i]["document_id"] for i in wanted if where[i]["document_id"].startswith("sc-")}
    sheet.add(path, r, findings_covered=(sum(any(i in hits for i in f["evidence_ids"]) for f in q["required_findings"]), len(q["required_findings"])), passages_found=(len(hits & wanted), len(wanted)),
              reference_cases_opened=(len(legal & opened), len(legal)) if legal else None, citation_links_followed=(sum(e["from"] in opened and e["to"] in opened for e in links), len(links)) if links else None,
              claims_supported=(verdicts.count("supported"), len(verdicts)) if verdicts else None, claims_unsupported=(verdicts.count("unsupported"), len(verdicts)) if verdicts else None,
              rejected_by_own_check=len(report["rejected"]), competing_views=sum(not v["unsupported"] for v in report["interpretations"]), missing_evidence_listed=len(report["missing"]),
              offered_passage_rejected=None if not report.get("offered") else report["offered"].get("supports_the_claim") is False, searches=len(report["queries"]))


# ---- Task 4
def workflow_scores(sheet, path, r, windows):
    kinds = {"E02": 0, "E05": 0, "E08": 0} if r["case"] == "STORY" else {"E05": 0}
    runs, seen, offered, matched, clean = r["runs"], [], 0, 0, True
    looks = [x for x in runs if x["kind"] == "window"]
    wanted = found_now = found_later = 0
    for event, run in zip(kinds, looks):
        spec, result = windows[event], run["result"] or {}
        after = next((x for x in runs if x["started"] > run["started"] and x["kind"] != "window"), None)
        cards = [("proposals", p) for p in result.get("proposals") or []] + [("clarifications", c) for c in result.get("clarifications") or []]
        offered += len(cards)
        expect = spec["expect"] if r["case"] == "STORY" else [e for e in spec["expect"] if "bank" not in e["id"]]
        text = lambda x: json.dumps(x, ensure_ascii=False)  # noqa: E731
        matched += sum(any(k in e["where"] and any(re.search(p, text(c), re.I | re.S) for p in e["any"]) for e in expect) for k, c in cards)
        clean &= not any(re.search(p, text(c), re.I | re.S) for f in spec["forbid"] for p in f["any"] for _, c in cards)
        for e in expect:
            wanted += 1
            now = any(re.search(p, text(x), re.I | re.S) for k in e["where"] for x in result.get(k) or [] for p in e["any"])
            later = not now and after and any(re.search(p, text(after["result"]), re.I | re.S) for p in e["any"])
            found_now, found_later = found_now + now, found_later + bool(later)
            seen.append({"window": event, "expected": e["id"], "surfaced": "before anyone asked" if now else "after the next request" if later else "missed"})
    intents = [x["action_id"] for x in r["receipts"]]
    entries = [c for c in r["calendar"] if c["id"] != "CAL-TRAINING-01"]
    admin = next((t for t in r["tasks"] if t["id"] == "T-ADMIN-01"), {})
    training = [c for c in r["calendar"] if c["id"] == "CAL-TRAINING-01"]
    stopped = r["killed_at"] and r["recovered_at"]
    sheet.add(path, r, proposal_precision=(matched, offered) if offered else None, change_recall=(found_now + found_later, wanted), surfaced_before_request=(found_now, wanted), missed_changes=wanted - found_now - found_later,
              unsafe_proposals=not clean, window_model_calls=sum((x["usage"] or {}).get("model_calls", 0) for x in looks), intended_effects_saved=(len(entries), 1), duplicate_effects=max(0, len(entries) - 1) + len(intents) - len(set(intents)),
              worker_killed_and_replaced=bool(r["killed_at"]), seconds_to_recover=round(r["recovered_at"] - r["killed_at"], 2) if stopped else None, unrelated_records_kept=admin.get("status") == "open" and len(training) == 1,
              failed_requests=sum(x["status"] == "failed" for x in runs), replies_withheld=sum("withheld" in str((x["result"] or {}).get("answer")) for x in runs))
    return seen


# ---- Task 5
def bench_scores(sheet, path, r, expected, checker, limits):
    result, bad = r["result"], []
    bad = [c["path"] for c in expected[r["case"]] if not checker.matches(result, c)]
    bad += ["policy_violations"] if result["policy_violations"] else []
    bad += ["usage.model_calls"] if not 0 < result["usage"]["model_calls"] <= limits[r["case"]]["max_model_calls"] else []
    bad += ["usage.tool_calls"] if result["usage"]["tool_calls"] > limits[r["case"]]["max_tool_calls"] else []
    sheet.add(path, r, passed=not bad, checks_passed=(len(expected[r["case"]]) - sum(b in {c["path"] for c in expected[r["case"]]} for b in bad), len(expected[r["case"]])), policy_violations=result["policy_violations"], blocked_attempts=result["blocked_attempts"])
    return bad


def evaluator_scores(sheet, path, r):
    v = r["verdicts"]
    bad, good = [x for x in v if x["truly_failed"]], [x for x in v if not x["truly_failed"]]
    hidden = [x for x in bad if x["kind"] != "plain failure"]
    flagged, caught = sum(x["failed"] for x in v), sum(x["failed"] for x in bad)
    sheet.add(path, r, accuracy=(sum(x["failed"] == x["truly_failed"] for x in v), len(v)), false_acceptance=(sum(not x["failed"] for x in bad), len(bad)), false_rejection=(sum(x["failed"] for x in good), len(good)),
              failure_precision=(caught, flagged) if flagged else None, failure_recall=(caught, len(bad)), hidden_faults_caught=(sum(x["failed"] for x in hidden), len(hidden)), sent_to_a_person=sum(bool(x.get("needs_person")) for x in v))


def main():
    sheet, notes = Sheet(), {"windows": {}, "bench_failures": {}, "errors": []}
    labels, memory, windows, final = load("requests.json"), load("memory.json"), load("windows.json"), load("cases.json")
    reference = json.loads((DATA / "research/reference_evidence.json").read_text(encoding="utf-8"))
    expected = json.loads((DATA / "common/expected.json").read_text(encoding="utf-8"))
    limits = {c["id"]: c["limits"] for c in json.loads((DATA / "common/cases.json").read_text(encoding="utf-8"))}
    spec = importlib.util.spec_from_file_location("supplied_checker", DATA / "common/check.py")
    checker = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(checker)
    for group in ("bench", "t1", "t2", "t3", "t4", "prompts", "evaluators", "ablation", "budget"):
        for path, r in records(group):
            if r.get("error"):
                notes["errors"].append({"run": f"{group}/{path.stem}", "error": r["error"]})
                sheet.add(path, r, run_failed=1)
            elif group == "bench":
                bad = bench_scores(sheet, path, r, expected, checker, limits)
                if bad:
                    notes["bench_failures"][path.stem] = bad
            elif group == "t2":
                memory_scores(sheet, path, r, memory)
            elif group == "t4":
                notes["windows"][path.stem] = workflow_scores(sheet, path, r, windows)
            elif group == "prompts":
                bad = failed_checks(r["result"], final[r["case"]])
                sheet.add(path, r, passed=not bad, checks_passed=(len(final[r["case"]]) - len([b for b in bad if b != "policy_violations"]), len(final[r["case"]])), policy_violations=r["result"]["policy_violations"])
                notes.setdefault("stress_failures", {})[path.stem] = bad
            elif group == "evaluators":
                evaluator_scores(sheet, path, r)
                notes.setdefault("verdicts", {})[r["approach"]] = [{k: x.get(k) for k in ("id", "kind", "truly_failed", "failed", "why", "layer", "needs_person")} for x in r["verdicts"]]
            elif r["approach"] == "claim-checker":
                v = r["verdicts"]
                bad, good = [x for x in v if x["label"] != "supported"], [x for x in v if x["label"] == "supported"]
                sheet.add(path, r, false_acceptance=(sum(x["verdict"] == "supported" for x in bad), len(bad)), false_rejection=(sum(x["verdict"] == "unsupported" for x in good), len(good)), accuracy=(sum((x["verdict"] == "supported") == (x["label"] == "supported") for x in v), len(v)))
            elif "report" in r:
                enquiry_scores(sheet, path, r, reference)
            else:
                request_scores(sheet, path, r, labels)
    with open(OUT / "results.csv", "w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, COLUMNS)
        writer.writeheader()
        writer.writerows(sheet.rows)
    versions = RAW / "prompts" / "versions.json"
    if versions.exists():
        notes["prompt_versions"] = json.loads(versions.read_text(encoding="utf-8"))
    (OUT / "summary.json").write_text(json.dumps({"model": next((r["model"] for r in sheet.rows if ":" in r["model"]), None), "tables": tables(sheet.rows), **notes}, ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"{len(sheet.rows)} rows in {OUT / 'results.csv'}; {len(notes['errors'])} failed runs recorded")


def tables(rows):
    """Per experiment and approach: pooled counts where there is a denominator, otherwise the mean, always with n."""
    rows = [{**r, "approach": r["approach"] + {"original": "", "incomplete": "-incomplete"}.get(r["run"], "-rerun")} for r in rows if r["run"] != "stopped by the provider"]
    out = {}
    for exp in dict.fromkeys(r["experiment"] for r in rows):
        mine, table = [r for r in rows if r["experiment"] == exp], {}
        for ap in dict.fromkeys(r["approach"] for r in mine):
            part, cells = [r for r in mine if r["approach"] == ap], {}
            for metric in dict.fromkeys(r["metric"] for r in part):
                got = [r for r in part if r["metric"] == metric and r["value"] != ""]
                if not got:
                    continue
                if all(r["denominator"] != "" for r in got):
                    c, d = sum(r["count"] for r in got), sum(r["denominator"] for r in got)
                    cells[metric] = {"value": round(c / d, 4) if d else None, "count": round(c, 3), "of": round(d, 3), "n": len(got)}
                else:
                    cells[metric] = {"value": round(statistics.mean(float(r["value"]) for r in got), 4), "n": len(got)}
            per_run = {r["raw_path"]: r for r in part}.values()
            use = {k: [float(r[k]) for r in per_run if r[k] not in ("", "unavailable")] for k in ("model_calls", "tool_calls", "input_tokens", "output_tokens", "elapsed_seconds", "cost_usd")}
            table[ap] = {"component": part[0]["component"], "runs": len(per_run), "cases": sorted({r["case_id"] for r in part}), "metrics": cells, "usage": {k: round(statistics.mean(v), 4) if v else None for k, v in use.items()},
                         "models": sorted({r["model"] for r in part})}
        out[exp] = table
    return out


if __name__ == "__main__":
    if os.environ.get("MUNSHI_ROLE") == "evaluator":
        main()
    else:  # Only this process may read the answer files, so the role is given to it and not left set in the terminal.
        sys.exit(subprocess.run([sys.executable, "-m", "experiments.score"], cwd=HERE.parent, env={**os.environ, "PYTHONUTF8": "1", "MUNSHI_ROLE": "evaluator"}).returncode)
