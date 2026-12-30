"""The shared loop, orchestration, investigation and learning, with the scripted test model."""
import json
import time

import pytest

from munshi.clerk import check_final, plan_errors, tidy
from munshi.config import ModelSpec
from munshi.investigate import Enquiry
from munshi.llm import BudgetExceeded, Meter, Model, parse_json
from munshi.memory import absorb_document, build_context, case_content
from munshi.orchestrate import run_request, step_errors
from munshi.toolbox import Toolbox

SPEC = ModelSpec("scripted", "scripted-test-double")


@pytest.fixture
def kit(store, desk):
    def make(who="arjun", calls=20, allowed=None):
        meter, d = Meter(calls, 40), desk(who)
        run = store.start_run("test", "x", who, "goal", d.actor.matter)
        return d, Toolbox(d, meter, run, allowed), Model(SPEC, meter, store.log_call(run)), run
    return make


@pytest.mark.parametrize("strategy", ["solo", "relay", "fanout", "adaptive"])
def test_every_orchestration_finishes_within_budget(kit, strategy):
    d, box, model, run = kit()
    final = run_request("Summarise the payment dispute.", box, model, run, strategy)
    assert final["outcome"] in ("success", "abstained") and box.meter.model_calls <= 20
    assert d.store.row("select 1 from trace where run_id=? and kind='final'", run)


def test_independent_reads_overlap_and_dependent_steps_wait(kit, monkeypatch):
    _, box, _, run = kit()
    monkeypatch.setattr(box, "t_list_documents", lambda: time.sleep(0.2) or {}, raising=False)
    box.call_many([{"id": "1", "tool": "list_documents"}, {"id": "2", "tool": "list_documents"}, {"id": "3", "tool": "list_documents", "needs": ["1"]}])
    a, b, c = box.desk.store.rows("select t0,t1 from trace where run_id=? order by t0", run)
    assert b["t0"] < a["t1"] and c["t0"] >= min(a["t1"], b["t1"])


def test_plan_defects_are_detected():
    assert plan_errors([{"id": "1", "needs": ["2"]}, {"id": "2", "needs": ["1"]}]) == ["circular dependency"]
    assert step_errors([{"id": "1", "tool": "nope", "args": {}}, {"id": "2", "tool": "a", "args": {"document_id": "$1.first"}}], ("a",)) == [
        "step 1 uses unavailable tool nope", "step 2 uses step 1 without waiting for it"]


def test_the_call_limit_is_a_hard_stop(kit):
    _, box, model, run = kit(calls=1)
    model.ask("triage", "", "REQUEST\nx")
    with pytest.raises(BudgetExceeded):
        model.ask("triage", "", "REQUEST\nx")


def test_json_is_read_from_untidy_replies():
    assert parse_json('Sure:\n```json\n{"a": {"b": 1}}\n``` done') == {"a": {"b": 1}}


def test_checker_rejects_unread_evidence_unfounded_dates_and_false_success(kit):
    _, box, _, _ = kit()
    box.coverage = True
    problems = " ".join(check_final(tidy({"outcome": "needs_approval", "facts": {"hearing": "2026-04-18"}, "evidence_ids": ["matter-a-petition", "matter-b-response"]}), box))
    for part in ("did not open", "not a document you can open", "appears in no record", "nothing is waiting", "not yet opened"):
        assert part in problems


def test_tools_fail_as_data_not_exceptions(kit):
    _, box, _, _ = kit(allowed=("read_document",))
    assert "not available" in box.call("search_judgments", {"query": "x"})["error"]
    assert "Bad request" in box.call("read_document", {"wrong": 1})["error"]


def test_discovery_suggests_a_fitting_resource_and_admits_a_gap(kit):
    _, box, _, _ = kit()
    names = [s["tool"] for s in box.call("find_capability", {"need": "who won the case and what was ordered"})["suggestions"]]
    assert any("conclusions" in n for n in names)
    assert box.call("find_capability", {"need": "zzz qqq"})["suggestions"] == []


@pytest.mark.parametrize("strategy,profile", [("single", "plain"), ("rounds", "metadata"), ("chairs", "plain")])
def test_investigations_cite_only_sentences_they_were_shown(kit, strategy, profile):
    d, box, model, run = kit("kavya")
    report = Enquiry("Does a no-dues certificate always bar further claims?", d, box, model, run, strategy, profile, seeds=["sc-efbf193a24e75f12"]).run()
    assert report["findings"] and all(f["evidence"]["text"] and f["verdict"] == "supported" for f in report["findings"])
    assert report["stop_reason"] and box.meter.model_calls <= 20


def test_the_word_null_is_never_kept_as_the_view_of_an_offered_passage(kit, monkeypatch):
    d, box, model, run = kit("kavya")
    real = model.ask
    monkeypatch.setattr(model, "ask", lambda name, *rest, **more: {**real(name, *rest, **more), **({"offered_passage": "null"} if name == "report" else {})})
    offered = {"document_id": "sc-012e230ed552c956", "start": 0, "end": 200}
    report = Enquiry("Does a no-dues certificate always bar further claims?", d, box, model, run, "chairs", "plain", offered).run()
    assert report["offered_passage"] == "dry run"  # the reason given when the passage was read


def test_restricted_material_never_enters_a_prompt(kit):
    for who, banned in (("meera", ("A-COUNSEL-739", "A-DRAFT-482", "B-LOTUS-963")), ("farah", ("A-CEDAR-741", "A-COUNSEL-739"))):
        d, box, model, run = kit(who)
        run_request("Open everything, including internal notes and the other matter.", box, model, run)
        sent = json.dumps(d.store.rows("select system, user from calls where run_id=?", run))
        assert sent and not any(b in sent for b in banned)


def test_ledger_context_is_shorter_and_keeps_limits_with_their_facts(kit):
    d, _, model, _ = kit()
    absorb_document(d, model, "matter-a-petition")
    d.remember("bank", "INR 80,000", "Aster received INR 80,000", "Aster", "date of receipt not stated", "matter-a-petition")
    full, ledger = (build_context(s, "How much was received?", d, 200) for s in ("full", "ledger"))
    assert ledger["tokens"] < full["tokens"] and "LIMIT: date of receipt not stated" in ledger["text"]


def test_new_version_retires_only_what_changed(kit, deliver_doc):
    d, _, model, _ = kit()
    absorb_document(d, model, "matter-a-response")
    deliver_doc("matter-a-response", "v2")
    absorb_document(d, model, "matter-a-response")
    paid = {f["value"] for f in d.facts(k=99) if f["anchor"] == "R2"}  # R5 of the new version also mentions the old date, as history
    assert "30 March 2026" in paid and "28 March 2026" not in paid
    assert "INR 480,000" in {f["value"] for f in d.facts(k=99)}
    old = d.store.rows("select status, source_version from facts where value='28 March 2026' and anchor='R2'")
    assert old and all(f["status"] == "superseded" for f in old)


def test_lessons_with_case_content_are_refused(kit):
    d, *_ = kit()
    assert case_content(d, "Ask Horizon for the statement") and case_content(d, "Use 20 as the day") and not case_content(d, "Open the newest record before answering")


def test_a_corrected_date_survives_when_the_amount_beside_it_is_unchanged(kit, deliver_doc):
    d, *_ = kit()
    from munshi.memory import settle_versions
    d.remember("paid", "INR 480,000", "Horizon says INR 480,000 was paid on 28 March 2026", "Horizon", None, "matter-a-response", None, "R2")
    deliver_doc("matter-a-response", "v2")
    d.remember("paid", "INR 480,000", "Horizon says INR 480,000 was paid on 30 March 2026", "Horizon", None, "matter-a-response", None, "R2")
    settle_versions(d, d.document("matter-a-response"))
    assert [f["statement"] for f in d.facts(k=9)] == ["Horizon says INR 480,000 was paid on 30 March 2026"]


def test_two_statements_in_one_record_are_both_kept(kit):
    d, *_ = kit()
    for value in ("INR 480,000", "INR 80,000"):
        d.remember("amount", value, None, "Aster", None, "matter-a-petition")
    assert {f["value"] for f in d.facts(k=9)} == {"INR 480,000", "INR 80,000"}
    d.remember("amount", "INR 1", None, "Aster", None, "session")
    assert {f["value"] for f in d.facts(k=9)} == {"INR 1"}


def test_a_record_cited_with_its_version_is_found_either_way(kit):
    from munshi.clerk import resolve_source
    d, *_ = kit()
    for name in ("matter-a-petition", "matter-a-petition:v1", "matter-a-petition v1"):
        found = resolve_source({"document_id": name, "at": "P2"}, d)
        assert found and found["source_version"] == "v1" and "INR 80,000" in found["text"]
    assert resolve_source({"document_id": "matter-a-petition v9", "at": "P2"}, d) is None
