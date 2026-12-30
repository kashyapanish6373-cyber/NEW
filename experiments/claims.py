"""Tests the claim checker used inside every investigation strategy on the reference's labelled claims.

Runs as an evaluator process: the claims and labels never reach an agent, its memory or its prompts.
"""
import json
import sys
import time

from .common import RAW, SPEC, set_aside, usage_of

from munshi.config import DATA
from munshi.investigate import JUDGE
from munshi.llm import Meter, Model


def main(again):
    path = RAW / "t3" / "CLAIMS.claim-checker.t1.json"
    if path.exists() and not again:
        return print("  t3          CLAIMS.claim-checker.t1                      kept")
    reference = json.loads((DATA / "research/reference_evidence.json").read_text(encoding="utf-8"))
    where = {e["evidence_id"]: e["text"] for e in reference["evidence"]}
    claims = [c for q in reference["questions"] for c in q["checked_claims"]]
    started, meter = time.time(), Meter(6, 0)
    body = "\n\n".join(f"F{i} CLAIM: {c['claim']}\nCITED: " + " ... ".join(where[e] for e in c["evidence_ids"]) for i, c in enumerate(claims, 1))
    verdicts = {v.get("id"): v for v in Model(SPEC, meter).ask("judge", JUDGE, body).get("verdicts") or [] if isinstance(v, dict)}
    out = [{"id": f"F{i}", "label": c["label"], "verdict": verdicts.get(f"F{i}", {}).get("verdict", "none"), "why": verdicts.get(f"F{i}", {}).get("why")} for i, c in enumerate(claims, 1)]
    earlier = set_aside(path)
    path.write_text(json.dumps({"rerun": earlier, "experiment": "t3", "question": "Q6", "case": "CLAIMS", "approach": "claim-checker", "component": "claim verification", "trial": 1, "model": SPEC.label, "budget_calls": 6,
                                "seconds": round(time.time() - started, 2), "verdicts": out, "usage": usage_of(meter, SPEC)}, ensure_ascii=False, indent=1), encoding="utf-8")
    print("  t3          CLAIMS.claim-checker.t1                      done")


if __name__ == "__main__":
    main("--again" in sys.argv)
