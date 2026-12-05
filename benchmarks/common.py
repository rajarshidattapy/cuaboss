"""Shared helpers for the benchmark scripts: targets, percentiles, environment info and result recording.

Every script appends its result to benchmarks/results/ (one JSON file per run, plus history.jsonl and RESULTS.md),
so running a script is all it takes to record it.
"""
from __future__ import annotations

import datetime as dt
import json
import math
import os
import platform
import subprocess
import sys
from pathlib import Path
from typing import Dict, List, Optional

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

RESULTS = Path(os.environ.get("CUABOSS_BENCH_DIR", ROOT / "benchmarks" / "results"))


def percentile(values: List[float], p: float) -> float:
    """Nearest-rank percentile (p in 0..100). With few samples p99 equals the max, so read it with n in mind."""
    if not values:
        return 0.0
    s = sorted(values)
    k = max(1, math.ceil(p / 100.0 * len(s)))
    return s[min(k, len(s)) - 1]


def latency_stats(seconds: List[float]) -> Dict[str, float]:
    ms = [x * 1000.0 for x in seconds]
    if not ms:
        return {"n": 0}
    return {"n": len(ms), "min": round(min(ms), 3), "mean": round(sum(ms) / len(ms), 3),
            "p50": round(percentile(ms, 50), 3), "p95": round(percentile(ms, 95), 3),
            "p99": round(percentile(ms, 99), 3), "max": round(max(ms), 3)}


def wilson(successes: int, n: int, z: float = 1.96):
    """95% Wilson score interval for a success rate. Returns (low, high) as fractions."""
    if n == 0:
        return (0.0, 0.0)
    p = successes / n
    d = 1 + z * z / n
    c = p + z * z / (2 * n)
    m = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n))
    return (round((c - m) / d, 4), round((c + m) / d, 4))


def rate(successes: int, n: int) -> dict:
    lo, hi = wilson(successes, n)
    return {"ok": successes, "n": n, "rate": round(successes / n, 4) if n else None, "ci95": [lo, hi]}


def _git(*args) -> Optional[str]:
    try:
        return subprocess.check_output(["git", *args], cwd=ROOT, stderr=subprocess.DEVNULL, text=True).strip()
    except Exception:
        return None


def environment() -> dict:
    env = {"python": platform.python_version(), "platform": platform.platform(), "machine": platform.machine(),
           "processor": platform.processor(), "cpu_count": os.cpu_count(),
           "git_commit": _git("rev-parse", "--short", "HEAD"), "git_branch": _git("rev-parse", "--abbrev-ref", "HEAD"),
           "git_dirty": bool(_git("status", "--porcelain"))}
    try:
        import psutil
        env["ram_gb"] = round(psutil.virtual_memory().total / 2 ** 30, 1)
    except Exception:
        pass
    return env


def add_target_args(ap):
    ap.add_argument("--target", choices=["mock", "real"], default="mock",
                    help="mock: simulated notes app (runs anywhere, CI-safe). real: this machine's actual desktop")
    ap.add_argument("--no-record", action="store_true", help="print only, do not write to benchmarks/results/")
    ap.add_argument("--note", default="", help="free text stored with the run, e.g. 'after OCR change'")


def make_desktop(target: str, **mock_kw):
    """Returns a desktop. The real one gets the production perceiver, so find_element hits the real a11y tree."""
    if target == "real":
        from cuaboss.desktop import Desktop
        from cuaboss.perception import Perceiver, default_providers
        d = Desktop()
        d.perceiver = Perceiver(d, default_providers())
        return d
    from cuaboss.mock import MockA11y, MockDesktop
    from cuaboss.perception import Perceiver
    kw = dict(action_latency=0.01, render_delay=0.05, capture_latency=0.01)
    kw.update(mock_kw)
    d = MockDesktop(**kw)
    d.perceiver = Perceiver(d, [MockA11y(d)], ttl=0.0)
    return d


def record(name: str, target: str, params: dict, results: dict, note: str = "", save: bool = True) -> dict:
    now = dt.datetime.now(dt.timezone.utc)
    run = {"benchmark": name, "target": target, "timestamp": now.isoformat(timespec="seconds"),
           "note": note, "params": params, "environment": environment(), "results": results}
    if target == "mock":
        run["caveat"] = ("Simulated desktop with injected latencies: measures runtime overhead and failure handling, "
                         "not a real OS, a real accessibility tree or a real model.")
    if save:
        RESULTS.mkdir(parents=True, exist_ok=True)
        stamp = now.strftime("%Y%m%dT%H%M%SZ")
        path = RESULTS / f"{stamp}_{target}_{name}.json"
        path.write_text(json.dumps(run, indent=2) + "\n")
        with open(RESULTS / "history.jsonl", "a") as f:
            f.write(json.dumps(run) + "\n")
        render_results_md()
        print(f"\nrecorded: {path.relative_to(ROOT) if path.is_relative_to(ROOT) else path}")
    return run


def _headline(r: dict) -> str:
    b, res = r["benchmark"], r["results"]
    try:
        if b == "latency":
            parts = []
            for op in ("screenshot", "find_element", "click_element", "click"):
                s = res["ops"].get(op)
                if s:
                    parts.append(f"{op} {s['p50']}/{s['p95']}/{s['p99']} ms")
            return "; ".join(parts)
        if b == "reliability":
            o = res["overall"]
            return f"{o['ok']}/{o['n']} actions ok ({100 * o['rate']:.1f}%, CI {o['ci95'][0]:.3f}-{o['ci95'][1]:.3f})"
        if b == "e2e":
            o = res["overall"]
            return f"{o['ok']}/{o['n']} tasks completed ({100 * o['rate']:.1f}%, CI {o['ci95'][0]:.3f}-{o['ci95'][1]:.3f})"
        if b == "idle":
            h = res["headline"]
            return (f"idle {h['phase']}: CPU mean {h['cpu_core_percent_mean']}% p95 {h['cpu_core_percent_p95']}% of a core "
                    f"(floor {h['floor_core_percent_mean']}%), RSS {h['rss_mb_mean']} MB")
        if b == "resources":
            return (f"RSS peak {res['rss_mb']['peak']} MB, CPU mean {res['cpu_percent']['mean']}% "
                    f"p95 {res['cpu_percent']['p95']}%")
    except Exception:
        pass
    return ""


def render_results_md():
    hist = RESULTS / "history.jsonl"
    if not hist.exists():
        return
    runs = [json.loads(x) for x in hist.read_text().splitlines() if x.strip()]
    lines = ["# Benchmark results", "", "Generated by `benchmarks/common.py` after each run. Newest first.",
             "mock = simulated desktop (runtime overhead only). real = actual desktop of the machine named.", "",
             "| time (UTC) | benchmark | target | commit | machine | headline | note |", "|---|---|---|---|---|---|---|"]
    for r in reversed(runs):
        e = r["environment"]
        lines.append("| {} | {} | {} | {}{} | {} | {} | {} |".format(
            r["timestamp"].replace("T", " ").replace("+00:00", ""), r["benchmark"], r["target"],
            e.get("git_commit") or "?", "*" if e.get("git_dirty") else "", e.get("platform", "")[:40],
            _headline(r).replace("|", "/"), r.get("note", "").replace("|", "/")))
    lines += ["", "`*` = uncommitted changes when the run happened. Raw data: `history.jsonl` and one JSON per run."]
    (RESULTS / "RESULTS.md").write_text("\n".join(lines) + "\n")
