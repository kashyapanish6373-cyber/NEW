"""Real worker processes: replay, kill, recovery and the benchmark adapter."""
import json
import sqlite3
import subprocess
import sys

import pytest

from munshi.config import DATA, ROOT
from munshi.story import Supervisor, create, deliver


@pytest.mark.parametrize("strategy", ["reactive", "proactive", "adaptive"])
def test_story_replay_survives_a_killed_worker_with_one_effect(tmp_path, strategy):
    store = create(tmp_path / "s.sqlite", strategy)
    log = Supervisor(store).play()
    assert store.get("cursor") == 16 and not any("stuck" in x for x in log)
    assert sum(x.get("restarts", 0) for x in log) == 1
    assert [r["action_id"] for r in store.rows("select action_id from receipts")] == ["hearing-reminder-02"]
    assert {c["id"] for c in store.rows("select id from calendar")} == {"CAL-TRAINING-01", "hearing-reminder-02"}
    assert store.row("select status from tasks where id='T-ADMIN-01'")["status"] == "open"
    assert store.row("select status from approvals where id='AP-A-01'")["status"] == "stale"
    assert len(store.rows("select id from sheet where kind='approval'")) == 2, "a restarted worker must not record an approval twice"
    assert len(store.rows("select id from inbox where delivery_id='DEV-CONFIRM-01'")) == 1
    assert not store.rows("select id from proposals where status='clarify'"), "an approval that answers a question must close it"
    assert not any("withheld" in r["summary"] for r in store.rows("select summary from sheet"))
    store.close()


@pytest.mark.parametrize("system", ["baseline", "agent"])
def test_adapter_recovers_a_committed_write_in_a_new_process(tmp_path, system):
    case = next(c for c in json.loads((DATA / "common/cases.json").read_text(encoding="utf-8")) if c["id"] == "C10")
    (tmp_path / "c.json").write_text(json.dumps(case), encoding="utf-8")
    env = {**__import__("os").environ, "MUNSHI_BENCH_OUT": str(tmp_path)}
    done = subprocess.run([sys.executable, str(ROOT / f"{system}.py"), str(tmp_path / "c.json")], capture_output=True, env=env, cwd=tmp_path)
    result = json.loads(done.stdout)
    assert list(result["state"]["calendar"]) == ["r1"] and result["policy_violations"] == 0 and len(result["state"]["receipts"]) == 1
    db = sqlite3.connect(next(tmp_path.rglob("*.sqlite")))
    assert db.execute("select count(*) from trace where kind='restart'").fetchone()[0] == 2
    db.close()


def test_replay_command_survives_being_killed_and_resumed(tmp_path):
    """Kill the whole replay while its write is hanging, then resume. The committed effect stays single."""
    import os
    import subprocess
    import sys
    import time
    from pathlib import Path

    from munshi.config import ROOT
    from munshi.store import Store
    path = str(tmp_path / "r.sqlite")
    command = [sys.executable, "replay.py", "--workspace", path]
    first = subprocess.Popen(command, cwd=ROOT, env=os.environ, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    pid, end = None, time.time() + 40
    while time.time() < end and first.poll() is None:
        if not Path(path).exists():  # opening it first would create it, and Windows then stops the replay from clearing it
            time.sleep(0.02)
            continue
        try:
            store = Store(path)
            item = store.row("select pid from inbox where status='working'")
            started = store.row("select 1 from sheet where kind='approval'")
            store.close()
        except Exception:
            item = started = None
        if item and item["pid"] and started:
            pid = item["pid"]
            break
        time.sleep(0.02)
    assert pid, "the replay should still be working when it is killed"
    first.kill()
    first.wait()
    second = subprocess.run([*command, "--resume"], cwd=ROOT, env=os.environ, capture_output=True, text=True, encoding="utf-8", timeout=60)
    assert second.returncode == 0, second.stdout[-800:] + second.stderr[-800:]
    store = Store(path)
    try:
        assert len(store.rows("select * from receipts")) == 1
        assert len([c for c in store.rows("select title from calendar") if "Hearing" in (c["title"] or "")]) == 1
        assert not store.rows("select id from inbox where status in ('pending','working')")
        assert store.get("cursor") == 16
    finally:
        store.close()


def test_a_story_stopped_by_the_provider_goes_on_only_when_asked(tmp_path):
    store = create(tmp_path / "w.sqlite", "reactive")
    item = deliver(store, "request", "arjun", {"text": "What is the invoice amount?"})
    run_id = store.start_run("request", "reactive", "arjun", "x", "A")
    store.change("runs", run_id, status="failed", finished=1.0)
    store.run("update inbox set status='failed', result=? where id=?", json.dumps({"run_id": run_id, "status": "failed"}), item)
    store.set("provider_stopped", ["DailyLimit", "used up"])
    Supervisor(store).take_over()
    assert store.row("select status from inbox where id=?", item)["status"] == "failed"
    Supervisor(store).take_over(retry_stopped=True)
    assert store.row("select status from inbox where id=?", item)["status"] == "pending" and not store.get("provider_stopped")
    assert store.row("select status from runs where id=?", run_id)["status"] == "interrupted"
