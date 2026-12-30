"""Provider code with stubbed replies: accounting, retries and safe error messages. No request leaves the machine."""
import httpx
import pytest

from munshi import llm
from munshi.config import ModelSpec
from munshi.llm import Meter, Model, ModelUnavailable, cost_usd


def answers(monkeypatch, *replies):
    queue, sent = list(replies), []

    def post(url, json, timeout, headers):
        sent.append(json)
        status, body, more = queue.pop(0)
        return httpx.Response(status, json=body, headers=more, request=httpx.Request("POST", url))
    monkeypatch.setattr(llm.httpx, "post", post)
    monkeypatch.setattr(llm.time, "sleep", lambda s: None)
    return sent


def ok(text, used=(10, 5)):
    return 200, {"choices": [{"message": {"content": text}}], "usage": {"prompt_tokens": used[0], "completion_tokens": used[1]}}, {}


SPEC = ModelSpec("groq", "openai/gpt-oss-20b")


def test_a_busy_provider_is_retried_and_every_attempt_is_counted(monkeypatch):
    answers(monkeypatch, (429, {}, {"retry-after": "2"}), ok('{"a": 1}'))
    meter = Meter()
    assert Model(SPEC, meter).ask("x", "s", "u") == {"a": 1}
    assert meter.model_calls == 2 and (meter.input_tokens, meter.output_tokens, meter.unmeasured) == (10, 5, 1)


def test_unreadable_json_gets_one_repair_only(monkeypatch):
    sent = answers(monkeypatch, ok("no json"), ok("still none"))
    with pytest.raises(ValueError):
        Model(SPEC, Meter()).ask("x", "s", "u")
    assert len(sent) == 2 and "could not be read as JSON" in sent[1]["messages"][1]["content"]


def test_errors_do_not_repeat_keys_or_account_ids(monkeypatch):
    answers(monkeypatch, (401, {"error": {"message": "Invalid key gsk_abcdef123 for org_998877"}}, {}))
    with pytest.raises(ModelUnavailable) as problem:
        Model(SPEC, Meter()).ask("x", "s", "u")
    assert "abcdef123" not in str(problem.value) and "998877" not in str(problem.value) and "401" in str(problem.value)


def test_cost_is_reported_only_where_a_rate_is_known():
    assert cost_usd("claude-haiku-5-5", 1_000_000, 0) == 0.1 and cost_usd("openai/gpt-oss-20b", 1000, 1000) is None


@pytest.mark.parametrize("model", ["claude-opus-5-6", "claude-haiku-5-5"])
def test_claude_requests_fit_the_installed_sdk(monkeypatch, model):
    """The real SDK builds and signs the request; a local transport answers it."""
    anthropic, httpx2, seen = pytest.importorskip("anthropic"), pytest.importorskip("httpx2"), []

    def answer(request):
        import json
        seen.append(json.loads(request.content))
        return httpx2.Response(200, json={"id": "m", "type": "message", "role": "assistant", "model": model, "content": [{"type": "text", "text": '{"ok": true}'}], "stop_reason": "end_turn", "stop_sequence": None, "usage": {"input_tokens": 7, "output_tokens": 3}})
    real = anthropic.Anthropic
    monkeypatch.setattr(anthropic, "Anthropic", lambda **kw: real(api_key="test-value", http_client=httpx2.Client(transport=httpx2.MockTransport(answer)), **kw))
    meter = Meter()
    assert Model(ModelSpec("anthropic", model), meter).ask("x", "s", "u") == {"ok": True}
    assert seen[0]["output_config"] == {"effort": "medium"} and ("fallbacks" in seen[0]) == ("opus" in model) and "temperature" not in seen[0] and meter.input_tokens == 7


def test_a_daily_limit_stops_at_once_and_is_never_saved_as_a_result(monkeypatch, tmp_path):
    from experiments import common
    monkeypatch.setattr(common, "RAW", tmp_path)
    monkeypatch.setattr(common, "PAUSED", common.threading.Event())
    sent = answers(monkeypatch, (429, {"error": {"details": [{"violations": [{"quotaId": "GenerateRequestsPerDayPerProjectPerModel-FreeTier"}]}]}}, {}))
    job = common.Job("t1", "C", "solo", lambda j: Model(SPEC, Meter()).ask("x", "s", "u"), spec=SPEC)
    assert job.run() == "waiting" and job.run() == "waiting" and len(sent) == 1 and not job.path.exists()


def test_waiting_for_the_provider_is_not_counted_as_work(monkeypatch):
    answers(monkeypatch, (503, {}, {}), ok("{}"))
    clock = iter(range(0, 1000, 10))
    monkeypatch.setattr(llm.time, "time", lambda: next(clock))
    meter = Meter()
    Model(SPEC, meter).ask("x", "s", "u")
    assert meter.snapshot()["waited_seconds"] > 0


def test_thinking_tokens_are_counted_and_effort_is_sent_only_when_set(monkeypatch):
    hidden = (200, {"choices": [{"message": {"content": '{"n": 2}'}}], "usage": {"prompt_tokens": 37, "completion_tokens": 6, "total_tokens": 3596}}, {})
    sent, meter = answers(monkeypatch, hidden, hidden), Meter()
    Model(ModelSpec("groq", "m", effort="high"), meter).ask("x", "s", "u")
    assert (meter.input_tokens, meter.output_tokens) == (37, 3559) and sent[0]["reasoning_effort"] == "high"
    Model(ModelSpec("groq", "m", effort=""), Meter()).ask("x", "s", "u")
    assert "reasoning_effort" not in sent[1]
