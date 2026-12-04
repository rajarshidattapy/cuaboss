import pytest

from cuaboss.metrics import Metrics
from cuaboss.models import CallableModel, ModelError, ModelRouter, extract_json, from_env


def test_extract_json_variants():
    assert extract_json('{"a": 1}') == {"a": 1}
    assert extract_json('Sure!\n```json\n{"a": [1,2]}\n```') == {"a": [1, 2]}
    assert extract_json('prefix {"a": 2} suffix') == {"a": 2}
    with pytest.raises(ValueError):
        extract_json("no json here")


def test_tier_routing_and_escalation():
    calls = []
    big = CallableModel(lambda **k: calls.append("big") or "{}")
    small = CallableModel(lambda **k: calls.append("small") or "{}")
    r = ModelRouter(reasoning=big, fast=small, metrics=Metrics())
    r.complete("act", "s", "u")
    r.complete("plan", "s", "u")
    r.complete("verify", "s", "u")
    r.complete("act", "s", "u", escalate=True)  # repeated failure: use the strong model
    assert calls == ["small", "big", "big", "big"]
    assert r.usage == {"reasoning": 3, "fast": 1, "local": 0}


def test_single_model_serves_both_tiers_and_missing_model_errors():
    only = CallableModel(lambda **k: "{}")
    r = ModelRouter(fast=only, metrics=Metrics())
    r.complete("plan", "s", "u")
    with pytest.raises(ModelError):
        ModelRouter(metrics=Metrics()).complete("plan", "s", "u")


def test_complete_json_retries_once():
    replies = iter(["not json", '{"ok": true}'])
    r = ModelRouter(fast=CallableModel(lambda **k: next(replies)), metrics=Metrics())
    assert r.complete_json("act", "s", "u") == {"ok": True}
    r2 = ModelRouter(fast=CallableModel(lambda **k: "nope"), metrics=Metrics())
    with pytest.raises(ModelError):
        r2.complete_json("act", "s", "u")


def test_from_env(monkeypatch):
    monkeypatch.delenv("CUABOSS_REASONING_MODEL", raising=False)
    monkeypatch.delenv("CUABOSS_FAST_MODEL", raising=False)
    assert from_env() is None
    monkeypatch.setenv("CUABOSS_REASONING_MODEL", "anthropic:claude-x")
    monkeypatch.setenv("CUABOSS_FAST_MODEL", "ollama:qwen")
    r = from_env()
    assert r.models["reasoning"].name == "anthropic:claude-x"
    assert r.models["fast"].base_url.startswith("http://127.0.0.1:11434")
