"""Counts every API request in the raw records of one results folder: calls, tokens and failed attempts.

  python -m experiments.calls [results/lite-3.1]        writes api_calls.json there
"""
import json
import sqlite3
import sys
from collections import Counter, defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def count(folder):
    """Workspaces are sometimes copied from an earlier run, so each request is counted once by its time and content."""
    seen, groups = set(), defaultdict(lambda: {"requests": 0, "failed": Counter(), "input_tokens": 0, "output_tokens": 0, "models": Counter()})
    for path in sorted((folder / "raw").rglob("*.sqlite")):
        con = sqlite3.connect(f"{path.resolve().as_uri()}?mode=ro", uri=True)
        try:
            rows = con.execute("select run_id, ts, role, ms, model, error, input_tokens, output_tokens from calls").fetchall()
        except sqlite3.OperationalError:
            rows = []
        con.close()
        group = path.relative_to(folder / "raw").parts[0]
        for run_id, ts, role, ms, model, error, tokens_in, tokens_out in rows:
            if (run_id, ts, role, ms) in seen:
                continue
            seen.add((run_id, ts, role, ms))
            g = groups[group]
            g["requests"] += 1
            g["models"][model] += 1
            g["input_tokens"] += tokens_in or 0
            g["output_tokens"] += tokens_out or 0
            if error:
                g["failed"][error] += 1
    return {k: {**v, "failed": dict(v["failed"]), "models": dict(v["models"])} for k, v in groups.items()}


if __name__ == "__main__":
    target = Path(sys.argv[1]) if len(sys.argv) > 1 else ROOT / "results"
    out = count(target)
    (target / "api_calls.json").write_text(json.dumps(out, indent=1), encoding="utf-8")
    for name, g in out.items():
        print(f"{name:<11} {g['requests']:>4} requests, {sum(g['failed'].values()):>3} failed {g['failed'] or ''}  {g['input_tokens']:,} in, {g['output_tokens']:,} out")
    print("total", sum(g["requests"] for g in out.values()), "requests")
