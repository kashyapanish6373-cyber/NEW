"""Replays the staged matter from the command line, with the same code the web app uses.

  python replay.py                       clean start, then the whole story
  python replay.py --strategy reactive   or proactive, or adaptive (the default)
  python replay.py --steps 6             stop after six steps
  python replay.py --resume              carry on from the saved workspace; committed effects are kept
Interrupt it at any point with Ctrl+C, then use --resume.
"""
import argparse
import sys

from munshi.config import RUNTIME, model_spec
from munshi.store import Store, clear
from munshi.story import Supervisor, create


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--strategy", choices=("reactive", "proactive", "adaptive"), default="adaptive")
    p.add_argument("--steps", type=int, default=200)
    p.add_argument("--resume", action="store_true")
    p.add_argument("--workspace", default=str(RUNTIME / "replay.sqlite"))
    a = p.parse_args()
    sys.stdout.reconfigure(encoding="utf-8")
    if not model_spec():
        sys.exit("No model is configured. Put a key in .env (see .env.example), or set MUNSHI_SCRIPTED=1 to rehearse.")
    if a.resume:
        store = Store(a.workspace)
        if store.get("cursor") is None:
            sys.exit("There is no saved replay to resume. Run without --resume first.")
    else:
        clear(a.workspace)
        store = create(a.workspace, a.strategy)
    supervisor, seen = Supervisor(store), store.row("select max(id) n from sheet")["n"] or 0
    supervisor.take_over(retry_stopped=a.resume)

    def show(_=None):
        nonlocal seen
        for e in store.rows("select * from sheet where id>? order by id", seen):
            seen = e["id"]
            if e["kind"] != "memory":
                print(f"{(e['logical_time'] or '')[:16].replace('T', ' ')}  {e['kind']:<16} {e['summary']}", flush=True)
    log = supervisor.play(a.steps, show)
    show()
    last = log[-1] if log else {}
    print(f"\n{supervisor.replay.cursor} of {len(supervisor.replay.fx['events'])} events applied. Saved in {a.workspace}")
    for r in store.rows("select * from receipts"):
        print(f"Receipt {r['action_id']}: saved once")
    if last.get("status") == "failed" or "stuck" in last:
        sys.exit(f"Stopped early: {last}")


if __name__ == "__main__":
    main()
