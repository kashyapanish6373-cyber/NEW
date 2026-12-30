"""Evaluator-side driver for the prompt optimiser. Development cases and their labels only; the stress cases are never read here."""
import json
import os
import sys
from concurrent.futures import ThreadPoolExecutor

from .common import HERE, RAW, SPEC, cases, provider_check, set_aside

from munshi.bench import run_case
from munshi.clerk import PROMPTS
from munshi.evaluate import Optimiser, failed_checks
from munshi.llm import Meter, Model


def main(workers):
    labels, dev = json.loads((HERE / "labels/cases.json").read_text(encoding="utf-8")), cases("dev.json")
    folder = RAW / "prompts"
    folder.mkdir(parents=True, exist_ok=True)

    def run(text):
        with ThreadPoolExecutor(workers) as pool:
            results = list(pool.map(lambda c: run_case(c, "proposed", {"prompt_text": text, "verify": False}, out=folder / "tn"), dev))
        for r in results:
            provider_check(r["provider_stopped"])
        out = {}
        for c, r in zip(dev, results):
            bad = failed_checks(r, labels[c["id"]])
            # The optimiser learns which kind of check failed, never the expected value.
            shown = [b.split(" ")[0] for b in bad]
            trace = [f"{t['type']} {t['name']} {t['status']}" for t in r["trace"] if not t["type"].startswith("sheet:")]
            out[c["id"]] = {"passed": not bad, "failed_checks": shown, "trace": trace + [f"answer: {r['answer'][:200]}"], "calls": r["usage"]["model_calls"]}
        print("  tuning     ", {k: "pass" if v["passed"] else v["failed_checks"] for k, v in out.items()}, flush=True)
        return out
    meter = Meter(12, 0)
    rounds = int(os.environ.get("MUNSHI_TUNE_ROUNDS", "3"))
    tuner = Optimiser(run, Model(SPEC, meter), rounds=rounds)
    tuner.improve()
    check = tuner.rollback_check()
    # A rehearsal must not overwrite the prompt a real model earned.
    history = tuner.save(folder=PROMPTS if SPEC.provider != "scripted" else folder)
    set_aside(folder / "versions.json")
    (folder / "versions.json").write_text(json.dumps({"model": SPEC.label, "rounds_allowed": rounds, "selected": tuner.best["version"], "selected_text": tuner.best["text"], "rollback_check": check, "versions": history,
                                                      "tuning_calls": {"optimiser": meter.snapshot(), "development_runs": sum(v.get("calls", 0) for v in history)}}, ensure_ascii=False, indent=1), encoding="utf-8")


if __name__ == "__main__":
    main(int(sys.argv[1]))
