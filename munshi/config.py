"""Paths, environment and model choice. Nothing here holds a secret."""
import json
import os
import re
from dataclasses import dataclass
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def _load_env():
    path = ROOT / ".env"
    if not path.exists():
        return
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if line and not line.startswith("#") and "=" in line:
            key, value = line.split("=", 1)
            if value.strip():
                os.environ.setdefault(key.strip(), value.strip().strip('"'))


_load_env()
DATA = Path(os.environ.get("MUNSHI_DATA", ROOT / "VAIDH_Agentic_AI_Data_230"))
RUNTIME = Path(os.environ.get("MUNSHI_RUNTIME", ROOT / "runtime"))
RESULTS = ROOT / "results"
FIRST_MODEL = "gemini-3.5-flash-lite"  # its results sit directly in results/
SHORT = {"gemini-3.1-flash-lite": "lite-3.1"}  # short, because Windows limits how long a path may be
ENCODER_PORT = int(os.environ.get("MUNSHI_ENCODER_PORT", "8791"))

# provider -> (key variable, base URL, default model, second model)
PROVIDERS = {
    "anthropic": ("ANTHROPIC_API_KEY", None, "claude-opus-5-6", "claude-haiku-5-5"),
    "gemini": ("GEMINI_API_KEY", "https://generativelanguage.googleapis.com/v1beta/openai",
               "gemini-3.5-flash-lite", "gemini-3.1-flash-lite"),
    "groq": ("GROQ_API_KEY", "https://api.groq.com/openai/v1", "openai/gpt-oss-120b", "openai/gpt-oss-20b"),
    "local": ("LOCAL_API_KEY", os.environ.get("LOCAL_BASE_URL", "http://127.0.0.1:11434/v1"), "", ""),
}
# Requests a minute, kept just under the free limit of 15 that Gemini reported on 28 December 2026. MUNSHI_RPM overrides it.
RPM = {"gemini": 14}
# USD per million tokens (input, output). Only rates with a source are listed; anything else reports null.
PRICES = {"claude-opus-5-6": (4.0, 20.0), "claude-sonnet-5-6": (2.0, 10.0), "claude-haiku-5-5": (0.10, 0.50)}


@dataclass(frozen=True)
class ModelSpec:
    provider: str
    model: str
    temperature: float = 0.0
    effort: str = "medium"  # "" sends nothing, so the provider's own default applies

    @property
    def label(self):
        return f"{self.provider}:{self.model}"


def model_spec(which="main"):
    """Pick the model: explicit settings first, then whichever key is present."""
    if os.environ.get("MUNSHI_SCRIPTED") == "1":
        return ModelSpec("scripted", "scripted-test-double")
    provider = os.environ.get("MUNSHI_PROVIDER")
    if not provider:
        provider = next((p for p, v in PROVIDERS.items() if os.environ.get(v[0])), None)
    if not provider:
        return None
    if provider not in PROVIDERS:
        raise ValueError(f"MUNSHI_PROVIDER must be one of {', '.join(PROVIDERS)}")
    _, _, main, second = PROVIDERS[provider]
    model = os.environ.get("MUNSHI_MODEL", main) if which == "main" else os.environ.get("MUNSHI_MODEL_B", second)
    if not model:
        raise ValueError("Set MUNSHI_MODEL (and MUNSHI_MODEL_B) for this provider")
    effort = os.environ.get("MUNSHI_EFFORT", "medium" if provider == "anthropic" else "")
    return ModelSpec(provider, model, effort=effort if which == "main" else os.environ.get("MUNSHI_EFFORT_B", effort))


def results_folder(spec):
    """Each model has its own results folder, so figures from two models are never overwritten or pooled."""
    if spec and spec.provider == "scripted":
        return RESULTS / "dry-run"
    if spec is None or spec.model == FIRST_MODEL:
        return RESULTS
    return RESULTS / SHORT.get(spec.model, re.sub(r"[^a-z0-9.]+", "-", spec.model.lower())[-24:])


def jsonl(path):
    with open(path, encoding="utf-8") as handle:
        return [json.loads(line) for line in handle if line.strip()]
