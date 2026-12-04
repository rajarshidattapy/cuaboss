"""Latency and outcome metrics shared by the server, the agent loop and the benchmarks."""
from __future__ import annotations

import threading
import time
from contextlib import contextmanager
from typing import Dict, List


def _pct(sorted_vals: List[float], p: float) -> float:
    if not sorted_vals:
        return 0.0
    i = min(len(sorted_vals) - 1, max(0, int(round(p / 100.0 * (len(sorted_vals) - 1)))))
    return sorted_vals[i]


class Metrics:
    """Thread-safe collector. Categories: action, screenshot, perception, llm, settle, ..."""

    def __init__(self):
        self._lock = threading.Lock()
        self._lat: Dict[str, List[float]] = {}
        self._count: Dict[str, int] = {}

    def observe(self, category: str, seconds: float):
        with self._lock:
            self._lat.setdefault(category, []).append(seconds)

    def incr(self, name: str, n: int = 1):
        with self._lock:
            self._count[name] = self._count.get(name, 0) + n

    @contextmanager
    def timer(self, category: str):
        t0 = time.perf_counter()
        try:
            yield
        finally:
            self.observe(category, time.perf_counter() - t0)

    def summary(self) -> dict:
        with self._lock:
            out = {"latency_ms": {}, "counts": dict(self._count)}
            for k, v in self._lat.items():
                s = sorted(v)
                out["latency_ms"][k] = {
                    "n": len(s),
                    "mean": round(1000 * sum(s) / len(s), 2),
                    "p50": round(1000 * _pct(s, 50), 2),
                    "p95": round(1000 * _pct(s, 95), 2),
                    "max": round(1000 * s[-1], 2),
                }
            return out


GLOBAL = Metrics()
