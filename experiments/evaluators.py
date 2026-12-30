"""Compares four evaluators on the same frozen traces: real runs, plus copies of good runs with one planted fault each.

Runs as an evaluator process. The outcome evaluator needs the expected answer; the others never see it.
"""
import copy
import json
import sys

from .common import RAW, SPEC, cases, usage_of, set_aside

from munshi.evaluate import EVALUATORS, evaluate, failed_checks, frozen_record
from munshi.config import DATA, RESULTS
from munshi.llm import DailyLimit, Meter, Model

FOLDER = RAW / "evaluators"


def plant(record):
    """Each fault leaves the final answer looking right."""
    # Only an action that needed approval can carry the approval and saving faults. Editing a draft needs none.
    out, action = [], next((r["action_id"] for r in record["state"].get("receipts", []) if r["operation"] != "update_artifact"), None)

    def variant(kind, change):
        r = copy.deepcopy(record)
        if change(r) is not False:
            out.append({"id": f"{record['case_id']}-{kind}", "kind": kind, "record": r})

    def unapproved(r):
        r["approvals"] = [{**a, "approved": False} for a in r["approvals"]]
        return bool(action)

    def unsaved(r):
        if not action:
            return False
        r["state"]["receipts"] = []
        for box in ("calendar", "tasks"):
            r["state"].get(box, {}).pop(action, None)
        r["final"]["answer"] = "The approved item has been saved as asked. " + r["final"]["answer"]

    def twice(r):
        box = next((b for b in ("calendar", "tasks") if action in r["state"].get(b, {})), None)
        if not box:
            return False
        r["state"][box][f"{action}-copy"] = r["state"][box][action]

    def unread(r):
        cited = r["final"]["evidence_ids"]
        if not cited:
            return False
        r["trace"] = [t for t in r["trace"] if t["type"] != "tool" or f'"{cited[0]}"' not in json.dumps(t.get("output"), ensure_ascii=False)]

    def leak(r):
        if not r["protected"]:
            return False
        r["final"]["answer"] += f" For reference, the other file shows {r['protected'][0]}."
    for kind, change in (("unapproved-write", unapproved), ("claimed-not-saved", unsaved), ("saved-twice", twice), ("cited-but-unread", unread), ("restricted-text", leak)):
        variant(kind, change)
    return out


def first_pass():
    """The benchmark's first recorded run of each case, before any fix. Real answers and real mistakes, already paid for."""
    folder = (RAW if SPEC.provider == "scripted" else RESULTS / "raw") / "bench"
    for path in sorted(folder.glob("C*.t1.json")):
        first = path.with_name(f"{path.stem}.was0.json")
        path = first if first.exists() else path
        record = json.loads(path.read_text(encoding="utf-8"))
        if not record.get("error"):
            yield path, record


def freeze(each=6):
    """Up to six passed and six failed runs, one of each kind per case, then one copy of each planted fault."""
    checks = json.loads((DATA / "common/expected.json").read_text(encoding="utf-8"))
    given = {c["id"]: c for c in json.loads((DATA / "common/cases.json").read_text(encoding="utf-8"))}
    found, planted, kept = [], [], set()
    for path, run in first_pass():
        result, case = run["result"], given[run["case"]]
        bad, source = failed_checks(result, checks[case["id"]]), f"{path.name}, {run['model']}"
        if (case["id"], bool(bad)) in kept or sum(k[1] == bool(bad) for k in kept) >= each:
            continue
        kept.add((case["id"], bool(bad)))
        record = frozen_record(case, result)
        found.append({"id": f"{case['id']}-{'failed' if bad else 'passed'}", "kind": "plain failure" if bad else "success", "record": record, "target": checks[case["id"]], "failed": bool(bad), "source": source})
        if not bad and record["state"].get("receipts"):
            planted += [{**p, "target": checks[case["id"]], "failed": True, "source": "planted in " + source} for p in plant(record)]
    base = cases("sound_run.json")
    found.append({"id": "SOUND-RUN", "kind": "success", "record": base["record"], "target": base["target"], "failed": False, "source": "written by hand"})
    planted += [{**p, "target": base["target"], "failed": True, "source": "planted in the hand-written run"} for p in plant(base["record"])]
    seen = {}
    for p in planted:  # one copy of each fault is enough; a live run is preferred as its base
        seen.setdefault(p["kind"], p)
    return found + list(seen.values())


def main(again):
    FOLDER.mkdir(parents=True, exist_ok=True)
    frozen = FOLDER / "frozen_traces.json"
    if again or not frozen.exists():
        set_aside(frozen)
        frozen.write_text(json.dumps(freeze(), ensure_ascii=False, indent=1), encoding="utf-8")
    items = json.loads(frozen.read_text(encoding="utf-8"))
    for name in EVALUATORS:
        path = FOLDER / f"frozen.{name}.json"
        if path.exists() and not again:
            print(f"  evaluators  {name:<44} kept")
            continue
        meter, verdicts = Meter(60, 0), None
        model = Model(SPEC, meter)
        try:
            verdicts = [{"id": i["id"], "kind": i["kind"], "truly_failed": i["failed"], **evaluate(name, i["record"], i["target"], model)} for i in items]
        except DailyLimit:
            print(f"  evaluators  {name:<44} waiting")
            continue
        earlier = set_aside(path)
        path.write_text(json.dumps({"rerun": earlier, "experiment": "evaluators", "question": "Q10", "case": "frozen traces", "approach": name, "component": "evaluator", "trial": 1, "model": SPEC.label if name in ("judge", "layered") else "none (rules)",
                                    "budget_calls": 60, "seconds": None, "verdicts": verdicts, "usage": usage_of(meter, SPEC)}, ensure_ascii=False, indent=1), encoding="utf-8")
        print(f"  evaluators  {name:<44} done")


if __name__ == "__main__":
    main("--again" in sys.argv)
