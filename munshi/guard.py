"""Keeps the evaluation-only answer files and our own scoring labels out of every agent process.

A Python audit hook cannot be removed once installed, so no tool, prompt or bug in this
package can open them. Scoring scripts start with MUNSHI_ROLE=evaluator instead.
"""
import os
import sys

ANSWER_FILES = ("expected.json", "reference_evidence.json")
IS_EVALUATOR = os.environ.get("MUNSHI_ROLE") == "evaluator"


def _hook(event, args):
    if event == "open" and args and isinstance(args[0], (str, bytes, os.PathLike)):
        path = os.fsdecode(args[0]).replace("\\", "/").lower()
        name = path.rsplit("/", 1)[-1]
        if name in ANSWER_FILES or "experiments/labels/" in path:
            raise PermissionError(f"{name} is evaluation-only and closed to the agent")


if not IS_EVALUATOR:
    sys.addaudithook(_hook)
