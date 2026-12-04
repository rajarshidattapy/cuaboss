"""Model-agnostic routing. The runtime only needs `complete(system, user, image_b64) -> str`.

Tiers
  reasoning  planning, replanning, failure diagnosis, completion verification (rare, expensive, smart)
  fast       choosing the next batch of actions from a compact screen description (frequent, cheap)
  local      no model at all: deterministic rules for routine steps (steps that already name a tool)

Adapters speak plain HTTP (stdlib only): any OpenAI-compatible server (OpenAI, Ollama, vLLM, LM Studio,
OpenRouter, ...) and the Anthropic Messages API. Anything else: pass a python callable.
"""
from __future__ import annotations

import json
import os
import re
import time
import urllib.request
from typing import Callable, Dict, Optional

from .metrics import GLOBAL as METRICS

TIERS = ("reasoning", "fast", "local")

PURPOSE_TIER = {
    "plan": "reasoning", "replan": "reasoning", "diagnose": "reasoning", "verify": "reasoning",
    "act": "fast", "ground": "fast", "summarize": "fast",
}


class ModelError(Exception):
    pass


class Model:
    name = "model"

    def complete(self, system: str, user: str, image_b64: Optional[str] = None, max_tokens: int = 1500) -> str:
        raise NotImplementedError


class CallableModel(Model):
    def __init__(self, fn: Callable[..., str], name: str = "callable"):
        self.fn, self.name = fn, name

    def complete(self, system, user, image_b64=None, max_tokens=1500):
        return self.fn(system=system, user=user, image_b64=image_b64, max_tokens=max_tokens)


def _post(url, headers, body, timeout):
    req = urllib.request.Request(url, json.dumps(body).encode(), {"Content-Type": "application/json", **headers})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return json.load(r)
    except Exception as e:
        raise ModelError(f"{type(e).__name__}: {e}") from e


class OpenAICompatModel(Model):
    def __init__(self, model: str, base_url: str = "https://api.openai.com/v1", api_key: Optional[str] = None,
                 timeout: float = 90.0, vision: bool = True):
        self.model, self.base_url, self.timeout, self.vision = model, base_url.rstrip("/"), timeout, vision
        self.api_key = api_key if api_key is not None else os.environ.get("OPENAI_API_KEY", "")
        self.name = f"openai-compat:{model}"

    def complete(self, system, user, image_b64=None, max_tokens=1500):
        content = [{"type": "text", "text": user}]
        if image_b64 and self.vision:
            content.append({"type": "image_url", "image_url": {"url": "data:image/png;base64," + image_b64}})
        body = {"model": self.model, "max_tokens": max_tokens, "temperature": 0,
                "messages": [{"role": "system", "content": system}, {"role": "user", "content": content}]}
        headers = {"Authorization": f"Bearer {self.api_key}"} if self.api_key else {}
        out = _post(self.base_url + "/chat/completions", headers, body, self.timeout)
        return out["choices"][0]["message"]["content"]


class AnthropicModel(Model):
    def __init__(self, model: str, api_key: Optional[str] = None, base_url: str = "https://api.anthropic.com",
                 timeout: float = 90.0):
        self.model, self.base_url, self.timeout = model, base_url.rstrip("/"), timeout
        self.api_key = api_key or os.environ.get("ANTHROPIC_API_KEY", "")
        self.name = f"anthropic:{model}"

    def complete(self, system, user, image_b64=None, max_tokens=1500):
        content = []
        if image_b64:
            content.append({"type": "image", "source": {"type": "base64", "media_type": "image/png", "data": image_b64}})
        content.append({"type": "text", "text": user})
        body = {"model": self.model, "max_tokens": max_tokens, "system": system,
                "messages": [{"role": "user", "content": content}]}
        out = _post(self.base_url + "/v1/messages", {"x-api-key": self.api_key, "anthropic-version": "2023-06-01"},
                    body, self.timeout)
        return "".join(b.get("text", "") for b in out["content"])


class ModelRouter:
    """Maps a purpose (plan, act, verify, ...) to a tier, and a tier to a model. Falls back down the
    chain reasoning -> fast if a tier is not configured, and escalates fast -> reasoning on repeated failure."""

    def __init__(self, reasoning: Optional[Model] = None, fast: Optional[Model] = None,
                 purpose_tier: Optional[Dict[str, str]] = None, metrics=METRICS):
        self.models = {"reasoning": reasoning or fast, "fast": fast or reasoning}
        self.purpose_tier = {**PURPOSE_TIER, **(purpose_tier or {})}
        self.metrics = metrics
        self.usage: Dict[str, int] = {t: 0 for t in TIERS}

    def tier_for(self, purpose: str, escalate: bool = False) -> str:
        t = self.purpose_tier.get(purpose, "reasoning")
        return "reasoning" if escalate and t == "fast" else t

    def complete(self, purpose: str, system: str, user: str, image_b64: Optional[str] = None,
                 escalate: bool = False, max_tokens: int = 1500) -> str:
        tier = self.tier_for(purpose, escalate)
        model = self.models.get(tier)
        if model is None:
            raise ModelError("no model configured; pass reasoning= and/or fast= to ModelRouter")
        self.usage[tier] += 1
        t0 = time.perf_counter()
        try:
            return model.complete(system, user, image_b64, max_tokens)
        finally:
            self.metrics.observe("llm:" + tier, time.perf_counter() - t0)

    def complete_json(self, purpose, system, user, image_b64=None, escalate=False, retries=1):
        """Ask for JSON, tolerate fences and prose, re-ask once on a parse failure."""
        last = ""
        for i in range(retries + 1):
            u = user if i == 0 else user + "\n\nYour last reply was not valid JSON. Reply with JSON only."
            last = self.complete(purpose, system, u, image_b64, escalate)
            try:
                return extract_json(last)
            except ValueError:
                continue
        raise ModelError(f"model did not return JSON: {last[:200]!r}")


def extract_json(text: str):
    t = text.strip()
    m = re.search(r"```(?:json)?\s*(.*?)```", t, re.S)
    if m:
        t = m.group(1).strip()
    try:
        return json.loads(t)
    except ValueError:
        pass
    for open_c, close_c in (("{", "}"), ("[", "]")):
        a, b = t.find(open_c), t.rfind(close_c)
        if a != -1 and b > a:
            try:
                return json.loads(t[a:b + 1])
            except ValueError:
                continue
    raise ValueError("no JSON found")


def from_env() -> Optional[ModelRouter]:
    """CUABOSS_REASONING_MODEL / CUABOSS_FAST_MODEL as 'openai:gpt-4.1', 'anthropic:claude-sonnet-4-5',
    or 'ollama:qwen2.5vl'. Optional CUABOSS_*_BASE_URL for any OpenAI-compatible server."""
    def build(spec, prefix):
        if not spec:
            return None
        kind, _, name = spec.partition(":")
        base = os.environ.get(f"CUABOSS_{prefix}_BASE_URL")
        if kind == "anthropic":
            return AnthropicModel(name)
        if kind == "ollama":
            return OpenAICompatModel(name, base or "http://127.0.0.1:11434/v1", api_key="ollama")
        return OpenAICompatModel(name, base or "https://api.openai.com/v1")
    r, f = build(os.environ.get("CUABOSS_REASONING_MODEL"), "REASONING"), build(os.environ.get("CUABOSS_FAST_MODEL"), "FAST")
    return ModelRouter(reasoning=r, fast=f) if (r or f) else None
