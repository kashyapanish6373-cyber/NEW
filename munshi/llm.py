"""One small, provider-neutral way to ask a model for JSON, with honest accounting.

Every request that leaves the machine is counted, including retries and failures. A shared
pacing table keeps separate worker processes inside a free tier's per-minute limits.
"""
import json
import os
import re
import sqlite3
import threading
import time
from contextlib import contextmanager

import httpx

from .config import PRICES, PROVIDERS, RPM, RUNTIME


class BudgetExceeded(Exception):
    pass


class ModelUnavailable(Exception):
    pass


class DailyLimit(ModelUnavailable):
    """The provider's allowance for today is used up. Waiting a minute will not help."""


class Meter:
    """Counts calls and tokens for one run and enforces its limits."""

    def __init__(self, max_calls=20, max_tools=40, start=None):
        self.max_calls, self.max_tools = max_calls, max_tools
        self.lock = threading.Lock()
        self.model_calls = self.tool_calls = self.input_tokens = self.output_tokens = 0
        self.unmeasured = 0
        self.peak_context = 0
        self.waited_seconds, self._waiting, self._since = 0.0, 0, 0.0
        for key, value in (start or {}).items():
            setattr(self, key, value)
        self.on_change = None

    def take_call(self):
        with self.lock:
            if self.model_calls >= self.max_calls:
                raise BudgetExceeded(f"model-call limit of {self.max_calls} reached")
            self.model_calls += 1
        self._saved()

    def take_tool(self):
        with self.lock:
            if self.tool_calls >= self.max_tools:
                raise BudgetExceeded(f"tool-call limit of {self.max_tools} reached")
            self.tool_calls += 1
        self._saved()

    def add_tokens(self, tokens_in, tokens_out):
        with self.lock:
            if tokens_in is None:
                self.unmeasured += 1
            else:
                self.input_tokens += tokens_in
                self.output_tokens += tokens_out or 0
                self.peak_context = max(self.peak_context, tokens_in)
        self._saved()

    @contextmanager
    def waiting(self):
        """Time spent waiting for the provider's rate limit, kept apart from work. Overlapping waits count once."""
        with self.lock:
            self._waiting += 1
            if self._waiting == 1:
                self._since = time.time()
        try:
            yield
        finally:
            with self.lock:
                self._waiting -= 1
                if not self._waiting:
                    self.waited_seconds = round(self.waited_seconds + time.time() - self._since, 3)

    def _saved(self):
        if self.on_change:
            self.on_change(self.snapshot())

    def snapshot(self):
        keys = ("model_calls", "tool_calls", "input_tokens", "output_tokens", "unmeasured", "peak_context", "waited_seconds")
        return {k: getattr(self, k) for k in keys}

    @property
    def calls_left(self):
        return self.max_calls - self.model_calls


def cost_usd(model, tokens_in, tokens_out):
    rate = PRICES.get(model)
    return None if rate is None else round((tokens_in * rate[0] + tokens_out * rate[1]) / 1e6, 6)


def parse_json(text):
    """Read the first complete JSON object in a reply, tolerating fences and stray prose."""
    text = re.sub(r"^```(?:json)?|```$", "", (text or "").strip(), flags=re.M).strip()
    start = text.find("{")
    if start < 0:
        raise ValueError("no JSON object in the reply")
    value, _ = json.JSONDecoder(strict=False).raw_decode(text[start:])
    if not isinstance(value, dict):
        raise ValueError("the reply was not a JSON object")
    return value


class Pacer:
    """Waits before a request if the last minute already used the free tier's allowance."""

    def __init__(self, default_rpm=0):
        self.rpm = int(os.environ.get("MUNSHI_RPM", default_rpm))
        self.tpm = int(os.environ.get("MUNSHI_TPM", "0"))

    def wait(self, model, estimate):
        if not (self.rpm or self.tpm):
            return
        RUNTIME.mkdir(parents=True, exist_ok=True)
        deadline = time.time() + 90
        while True:
            with sqlite3.connect(RUNTIME / "pace.sqlite", timeout=20) as db:
                db.execute("create table if not exists pace(ts real, model text, tokens int)")
                db.execute("delete from pace where ts < ?", (time.time() - 60,))
                rows = db.execute("select ts, tokens from pace where model=? order by ts", (model,)).fetchall()
                fits = (not self.rpm or len(rows) < self.rpm) and (
                    not self.tpm or not rows or sum(r[1] for r in rows) + estimate <= self.tpm)
                if fits or time.time() > deadline:
                    db.execute("insert into pace values(?,?,?)", (time.time(), model, estimate))
                    return
            time.sleep(max(0.5, min(10, rows[0][0] + 60.5 - time.time())))


class Model:
    def __init__(self, spec, meter, log=None):
        if spec is None:
            raise ModelUnavailable("No model is configured. Add a key to .env (see .env.example).")
        self.spec, self.meter, self.log, self.pacer = spec, meter, log, Pacer(RPM.get(spec.provider, 0))

    def ask(self, role, system, user, max_tokens=2000):
        """Return the model's JSON object. A malformed reply gets one repair request."""
        prompt = user
        for attempt in (1, 2):
            text = self._send(role, system, prompt, max_tokens)
            try:
                return parse_json(text)
            except ValueError as error:
                if attempt == 2:
                    raise ValueError(f"{role}: model did not return valid JSON ({error})") from None
                prompt = (user + "\n\nYour previous reply could not be read as JSON "
                          f"({error}). Reply again with one complete, shorter JSON object and nothing else.")

    def _send(self, role, system, user, max_tokens):
        estimate = (len(system) + len(user)) // 4 + max_tokens // 2
        for attempt in range(4):
            self.meter.take_call()
            if self.spec.provider != "scripted":
                with self.meter.waiting():
                    self.pacer.wait(self.spec.label, estimate)
            started, text, usage, error, wait = time.time(), "", (None, None), None, 0
            try:
                if self.spec.provider == "scripted":
                    from .scripted import reply
                    text = reply(role, user)
                    usage = ((len(system) + len(user)) // 4, len(text) // 4)
                elif self.spec.provider == "anthropic":
                    text, usage = self._claude(system, user, max_tokens)
                else:
                    text, usage = self._openai_style(system, user, max_tokens)
            except _Retry as problem:
                error, wait = str(problem), problem.wait
            except httpx.HTTPError as problem:
                error, wait = f"{type(problem).__name__}", 2 ** attempt
            self.meter.add_tokens(*usage)
            if self.log:
                self.log(role=role, model=self.spec.label, system=system, user=user, output=text,
                         input_tokens=usage[0], output_tokens=usage[1], ms=int((time.time() - started) * 1000),
                         error=error)
            if error is None:
                return text
            if attempt == 3 or self.meter.calls_left <= 0:
                raise ModelUnavailable(error)
            with self.meter.waiting():
                time.sleep(min(wait, 45))

    def _claude(self, system, user, max_tokens):
        import anthropic
        client = anthropic.Anthropic(max_retries=0, timeout=120.0)
        ask = {"model": self.spec.model, "max_tokens": max(max_tokens * 4, 8000), "system": system, "output_config": {"effort": self.spec.effort},
               "messages": [{"role": "user", "content": user}]}
        try:
            if "haiku" in self.spec.model:  # Haiku has no server-side fallback after a refusal
                reply = client.messages.create(**ask)
            else:
                reply = client.beta.messages.create(**ask, betas=["server-side-fallback-2026-07-01"], fallbacks="default")
        except anthropic.RateLimitError as problem:
            raise _Retry("rate limited", _seconds(problem.response.headers.get("retry-after"), 15)) from None
        except anthropic.APIStatusError as problem:
            if problem.status_code >= 500:
                raise _Retry(f"HTTP {problem.status_code}", 5) from None
            raise ModelUnavailable(f"HTTP {problem.status_code}: {problem.message}") from None
        except anthropic.APIConnectionError:
            raise _Retry("connection failed", 5) from None
        if reply.stop_reason == "refusal":
            raise ModelUnavailable("the model declined this request")
        text = "".join(block.text for block in reply.content if block.type == "text")
        return text, (reply.usage.input_tokens, reply.usage.output_tokens)

    def _openai_style(self, system, user, max_tokens):
        key_name, base, _, _ = PROVIDERS[self.spec.provider]
        key = os.environ.get(key_name, "")
        body = {"model": self.spec.model, "temperature": self.spec.temperature, "max_tokens": max_tokens * 2,
                "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}],
                "response_format": {"type": "json_object"}}
        if self.spec.effort:  # thinking is billed as output, so leave room for it
            body.update(reasoning_effort=self.spec.effort, max_tokens=max_tokens * 5)
        reply = httpx.post(f"{base}/chat/completions", json=body, timeout=httpx.Timeout(90, connect=15),
                           headers={"Authorization": f"Bearer {key}"} if key else {})
        if reply.status_code == 429 and re.search(r"per ?day", reply.text, re.I):
            raise DailyLimit("the provider's daily limit is used up")
        if reply.status_code == 429 or reply.status_code >= 500:
            raise _Retry(f"HTTP {reply.status_code}", _seconds(reply.headers.get("retry-after"), 12 if reply.status_code == 429 else 4))
        if reply.status_code == 400 and "json" in reply.text.lower():
            raise _Retry("the provider rejected malformed JSON", 1)
        if reply.status_code >= 400:
            raise ModelUnavailable(f"HTTP {reply.status_code}: {_public_error(reply)}")
        data = reply.json()
        usage = data.get("usage") or {}
        tokens_in, tokens_out, total = (usage.get(k) for k in ("prompt_tokens", "completion_tokens", "total_tokens"))
        if tokens_in is not None and total:  # Gemini leaves thinking tokens out of completion_tokens but not out of the total
            tokens_out = max(tokens_out or 0, total - tokens_in)
        return data["choices"][0]["message"].get("content") or "", (tokens_in, tokens_out)


class _Retry(Exception):
    def __init__(self, message, wait):
        super().__init__(message)
        self.wait = wait


def _seconds(value, default):
    try:
        return max(1.0, float(value))
    except (TypeError, ValueError):
        return default


def _public_error(reply):
    """Provider errors can carry account ids, so keep only the message with ids masked."""
    try:
        data = reply.json()
        data = data[0] if isinstance(data, list) else data
        message = data.get("error", {}).get("message", "")
    except (ValueError, AttributeError):
        message = ""
    return re.sub(r"\b(org|proj|user|key|sk|gsk)[-_][A-Za-z0-9_-]+", r"\1_hidden", message)[:240]
