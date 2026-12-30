"""After a timeout the proposed toolbox reads the receipt and says whether the write happened."""
import pytest

from munshi.desk import Desk, ToolTimeout, add_approval, load_people
from munshi.llm import Meter
from munshi.store import Store
from munshi.story import fixtures
from munshi.toolbox import Hooks, Toolbox


@pytest.mark.parametrize("saved", [True, False])
def test_the_tool_reports_what_the_receipt_shows(tmp_path, saved):
    class Fault(Hooks):
        def before_commit(self, proposal):
            if not saved:
                raise ToolTimeout("no reply")

        def after_commit(self, proposal):
            if saved:
                raise ToolTimeout("no reply")
    store = Store(tmp_path / "w.sqlite")
    store.add_doc(fixtures()["documents"][("matter-a-court-notice", "v1")])
    box = Toolbox(Desk(store, load_people()["dev"]), Meter(), "run", hooks=Fault())
    payload = {"title": "Bring the file", "owner": "dev", "due": "2026-04-20"}
    box.desk.prepare("create_task", payload, ["matter-a-court-notice"])
    p = store.row("select * from proposals")
    add_approval(store, "AP", "nisha", "A", p["intent"], p["id"], p["payload"], p["sources"])
    out = box.call("apply_action", {"action_id": p["id"]})
    assert out["checked"][0]["result"].startswith("it was saved" if saved else "it was not saved")
    assert len(store.rows("select * from receipts")) == int(saved)


def test_a_refusal_says_what_differs_and_still_refuses(tmp_path):
    store = Store(tmp_path / "w.sqlite")
    store.add_doc(fixtures()["documents"][("matter-a-court-notice", "v1")])
    desk = Desk(store, load_people()["dev"])
    payload = {"title": "Bring the file", "owner": "dev", "due": "2026-04-20"}
    desk.prepare("create_task", payload, ["matter-a-court-notice"], action_id="mine")
    add_approval(store, "AP", "nisha", "A", None, "theirs", {"owner": "dev", "due": "2026-04-21"}, [{"document_id": "matter-a-court-notice", "version": "v1"}])
    out = desk.apply("mine")
    assert out["status"] == "blocked" and "'theirs' was approved" in out["why"] and "2026-04-21" in out["why"]
    assert not store.rows("select * from receipts")
