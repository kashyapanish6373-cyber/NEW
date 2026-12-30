"""The web app: permissions on every read, honest errors, and approvals that go through the same sandbox."""
import time

import pytest
from fastapi.testclient import TestClient


@pytest.fixture
def web(tmp_path, monkeypatch):
    from munshi import server
    monkeypatch.setattr(server, "WORKSPACE", tmp_path / "w.sqlite")
    with TestClient(server.app) as client:
        yield client, server


def settle(client, seconds=25):
    end = time.time() + seconds
    while time.time() < end:
        p = client.get("/api/pulse").json()
        if not p["waiting"] and not p["playing"] and not p["working"]:
            return p
        time.sleep(0.15)
    raise AssertionError("work did not finish")


def test_each_person_reads_only_their_own_file(web):
    client, _ = web
    nisha, meera, farah = (client.get(f"/api/file/{w}").json() for w in ("nisha", "meera", "farah"))
    assert nisha["story"] and nisha["facts"] and not meera["facts"] and not meera["artifacts"] and farah["story"] is None
    assert not {d["document_id"] for d in farah["documents"]} & {d["document_id"] for d in nisha["documents"]}
    assert client.get("/api/document/farah/matter-a-petition").status_code == 403 and client.get("/api/document/nisha/matter-a-petition").status_code == 200
    assert client.get("/api/file/nobody").status_code == 404


def test_other_sites_cannot_reach_the_app_by_a_borrowed_name(web):
    assert web[0].get("/api/pulse", headers={"host": "evil.example"}).status_code == 400


def test_ask_approve_and_save_once(web):
    client, server = web
    store = server.conductor.store
    from munshi.story import fixtures
    store.add_doc(fixtures()["documents"][("matter-a-court-notice", "v1")])
    client.post("/api/ask/dev", json={"text": "Prepare a reminder for the hearing", "kind": "question"})
    settle(client)
    p = next(x for x in client.get("/api/file/nisha").json()["proposals"] if x["status"] == "awaiting")
    assert client.post("/api/decide/dev", json={"proposal_id": p["id"], "approve": True}).status_code == 403
    assert client.post("/api/decide/nisha", json={"proposal_id": p["id"], "approve": True}).status_code == 200
    settle(client)
    assert [r["action_id"] for r in client.get("/api/file/nisha").json()["receipts"]] == [p["id"]]
    assert client.post("/api/decide/nisha", json={"proposal_id": p["id"], "approve": True}).status_code == 409


def test_a_person_can_correct_and_delete_a_fact(web):
    client, server = web
    from munshi.desk import Desk, load_people
    made = Desk(server.conductor.store, load_people()["arjun"]).remember("received", "INR 80,000", holder="Aster", source_doc="matter-a-petition")
    assert client.post("/api/fact/meera", json={"fact_id": made["id"], "reason": "not mine"}).status_code == 403
    fixed = client.post("/api/fact/nisha", json={"fact_id": made["id"], "value": "INR 85,000", "reason": "misread"}).json()
    assert client.post("/api/fact/nisha", json={"fact_id": fixed["id"], "reason": "withdrawn"}).status_code == 200
    states = {f["id"]: f["status"] for f in client.get("/api/file/nisha").json()["facts"]}
    assert states[made["id"]] == "superseded" and states[fixed["id"]] == "deleted"


def test_library_and_context_need_no_model(web):
    client, _ = web
    assert client.get("/api/library", params={"q": "no dues certificate coercion"}).json()["results"]
    assert "matter-b" not in client.get("/api/context/nisha", params={"q": "payment", "strategy": "full"}).json()["text"]
    page = client.get("/")
    assert page.status_code == 200 and "default-src 'self'" in page.headers["content-security-policy"]


def test_the_reason_for_a_correction_stays_inside_the_team(web):
    client, server = web
    from munshi.desk import Desk, load_people
    from munshi.memory import build_context
    store, people = server.conductor.store, load_people()
    desk = Desk(store, people["arjun"])
    first = desk.remember("received", "INR 80,000", holder="Aster", source_doc="matter-a-petition")
    second = desk.remember("invoice_total", "INR 480,000", holder="Aster", source_doc="matter-a-petition")
    meera = Desk(store, people["meera"])
    assert {f["id"] for f in meera.visible("facts")} >= {first["id"], second["id"]}, "both facts start out shared"
    client.post("/api/fact/nisha", json={"fact_id": first["id"], "value": "INR 85,000", "reason": "ZEBRA client may be mistaken"})
    client.post("/api/fact/nisha", json={"fact_id": second["id"], "reason": "ZEBRA do not rely on this"})
    seen = [client.get("/api/file/meera").text, client.get("/api/context/meera", params={"q": "received invoice total", "strategy": "ledger"}).text,
            str(meera.visible("facts")), str(meera.visible("sheet")), str(build_context("full", "received", meera)["text"])]
    assert not any("ZEBRA" in s for s in seen)
    assert "ZEBRA" in client.get("/api/file/nisha").text
    assert not [e for e in client.get("/api/file/meera").json()["sheet"] if e["kind"] == "memory"]


def test_a_saved_run_can_be_read_but_not_changed(web, monkeypatch):
    client, server = web
    monkeypatch.setattr(server, "SAVED", "the reactive story")
    assert client.get("/api/people").json()["saved"] == "the reactive story"
    assert client.post("/api/reset", json={"strategy": "adaptive"}).status_code == 409
