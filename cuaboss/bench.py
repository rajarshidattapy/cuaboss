"""Benchmarks on the mock desktop: action latency, screenshot latency, task success, recovery, end-to-end time.

    python -m cuaboss.bench            # full suite (about 2-3 minutes), writes docs/BENCHMARKS.md
    python -m cuaboss.bench --quick    # small suite, ~20 seconds

These numbers measure the runtime's own overhead and its failure handling against a *simulated* desktop with
fixed injected latencies. They are not measurements of a real OS, a real accessibility tree or a real model.
The simulated model latency is deliberately small (real LLM calls take seconds), which favours the baseline.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import tempfile
import time
from typing import List

from .agent import Config, Runtime
from .memory import TaskStore
from .metrics import Metrics
from .mock import MockA11y, MockDesktop
from .models import CallableModel, ModelRouter
from .perception import Perceiver


class Crash(BaseException):
    """Simulates the process dying mid-run (not an Exception, so nothing in the runtime swallows it)."""


class ScriptedModel:
    """Deterministic stand-in for an LLM, so tests and benchmarks need no API key."""

    def __init__(self, latency=0.0):
        self.latency, self.calls = latency, []

    def __call__(self, system, user, image_b64=None, max_tokens=0):
        time.sleep(self.latency)
        if "plan desktop tasks" in system:
            kind = "plan"
        elif "diagnose" in system:
            kind = "diagnose"
        elif "independent verifier" in system:
            kind = "verify"
        else:
            kind = "act"
        self.calls.append(kind)
        return json.dumps(getattr(self, "_" + kind)(user))

    @staticmethod
    def titles(goal: str) -> List[str]:
        m = re.search(r"GOAL: create notes: ([^\n]*)", goal)
        return [t.strip() for t in m.group(1).split(",")] if m else []

    def _plan(self, user):
        titles = self.titles(user)
        done = re.search(r"ALREADY DONE: ([^\n]*)", user)
        done_titles = set(re.findall(r"Create note (\S+)", done.group(1))) if done else set()
        ms = []
        for k, t in enumerate(titles, 1):
            if t in done_titles:
                continue
            ms.append({"title": f"Create note {t}", "criteria": f"text '{k} notes' visible", "steps": [
                {"tool": "click_element", "args": {"query": "New note"}, "post": [{"type": "element_visible", "query": "Title", "timeout": 1.0}]},
                {"tool": "type_into", "args": {"query": "Title", "text": t},
                 "post": [{"type": "text_visible", "query": "Title value: " + t, "timeout": 1.0}]},
                {"tool": "type_into", "args": {"query": "Body", "text": "body of " + t},
                 "post": [{"type": "text_visible", "query": "Body value: body of " + t, "timeout": 1.0}]},
                {"tool": "click_element", "args": {"query": "Save"}, "post": [{"type": "text_visible", "query": "Note saved: " + t, "timeout": 1.0}]},
                {"tool": "click_element", "args": {"query": "Back"}, "post": [{"type": "text_visible", "query": f"{k} notes", "timeout": 1.0}]},
            ]})
        return {"milestones": ms}

    def _diagnose(self, user):
        if "Later" in user:
            return {"cause": "blocking dialog", "strategy": "alternative",
                    "actions": [{"tool": "click_element", "args": {"query": "Later"}}], "note": "dismiss dialog"}
        return {"cause": "unknown", "strategy": "retry"}

    def _verify(self, user):
        m = re.search(r"text '([^']+)' visible", user)
        if m:
            ok = m.group(1) in user.split("SCREEN ELEMENTS:")[-1]
            return {"satisfied": ok, "evidence": m.group(1) + (" found" if ok else " not found")}
        titles = self.titles(user)
        ok = f"{len(titles)} notes" in user.split("SCREEN ELEMENTS:")[-1]
        return {"satisfied": ok, "evidence": "final count " + ("matches" if ok else "differs")}

    def _act(self, user):
        return {"actions": [], "done": True}


def make_runtime(desktop, latency=0.0, store=None, config=None, metrics=None):
    desktop.perceiver = Perceiver(desktop, [MockA11y(desktop)], ttl=0.0)
    model = ScriptedModel(latency)
    router = ModelRouter(reasoning=CallableModel(model), fast=CallableModel(model), metrics=metrics or Metrics())
    rt = Runtime(desktop, router, store or TaskStore(), config=config or Config(), metrics=metrics or router.metrics,
                 sleep=lambda s: None)
    return rt, model


def goal_for(n):
    return "create notes: " + ", ".join(f"N{i}" for i in range(1, n + 1))


def run_runtime(n, desktop_kw=None, latency=0.0, verify_milestones=True, modal_at=None, store=None):
    d = MockDesktop(**(desktop_kw or {}))
    d.modal_at = modal_at
    m = Metrics()
    d.metrics = m
    rt, model = make_runtime(d, latency, store, Config(verify_milestones=verify_milestones), m)
    t0 = time.perf_counter()
    res = rt.run(goal_for(n))
    el = time.perf_counter() - t0
    ok = d.notes == [f"N{i}" for i in range(1, n + 1)] and res.status == "done"
    return {"ok": ok, "elapsed": el, "actions": res.actions, "llm_calls": sum(res.llm_calls.values()),
            "failures": res.failures, "recoveries": res.recoveries, "replans": res.replans,
            "metrics": m.summary(), "desktop": d}


def run_baseline(n, desktop_kw=None, latency=0.0):
    """What the original server did for a model: one LLM round trip per action, fixed 0.4s wait, a full
    screenshot after every action, coordinates only, no postconditions (a dropped click is never noticed)."""
    d = MockDesktop(**(desktop_kw or {}))
    d.modal_at = None
    m = Metrics()
    d.metrics = m
    llm = 0
    t0 = time.perf_counter()
    lay = {k: {n_: r for n_, _, r in v} for k, v in __import__("cuaboss.mock", fromlist=["LAYOUT"]).LAYOUT.items()}

    def center(scene, name):
        x, y, w, h = lay[scene][name]
        return x + w // 2, y + h // 2

    def act(fn, *a):
        nonlocal llm
        time.sleep(latency)
        llm += 1
        with m.timer("action"):
            fn(*a)
            d.wait(d.fixed_wait)
        d.mark_dirty()
        with m.timer("screenshot"):
            d.screenshot_b64()

    for i in range(1, n + 1):
        t = f"N{i}"
        act(d.click, *center("home", "New note"))
        act(d.click, *center("editor", "Title"))
        act(d.type_text, t)
        act(d.click, *center("editor", "Body"))
        act(d.type_text, "body of " + t)
        act(d.click, *center("editor", "Save"))
        act(d.click, *center("saved", "Back"))
    el = time.perf_counter() - t0
    ok = d.notes == [f"N{i}" for i in range(1, n + 1)]
    return {"ok": ok, "elapsed": el, "actions": llm, "llm_calls": llm, "metrics": m.summary(), "desktop": d}


SCENARIOS = [
    ("clean", 8, dict(action_latency=0.01, render_delay=0.05, capture_latency=0.01), None),
    ("flaky clicks (15% dropped)", 8, dict(action_latency=0.01, render_delay=0.05, capture_latency=0.01, flake_rate=0.15), None),
    ("blocking dialog mid-task", 8, dict(action_latency=0.01, render_delay=0.05, capture_latency=0.01), 12),
    ("long horizon (20 notes)", 20, dict(action_latency=0.01, render_delay=0.05, capture_latency=0.01), None),
]


def run_suite(quick=False, latency=0.05, only=None):
    rows = []
    scen = [(n, 3 if quick else k, kw, ma) for n, k, kw, ma in SCENARIOS if not (quick and "long" in n)]
    if only is not None:
        scen = [x for x in scen if only in x[0]]
    for name, k, kw, modal_at in scen:
        for label, fn in (("baseline", lambda: run_baseline(k, kw, latency)),
                          ("runtime", lambda: run_runtime(k, kw, latency, True, modal_at)),
                          ("runtime, final verify only", lambda: run_runtime(k, kw, latency, False, modal_at))):
            if label == "baseline" and modal_at:
                kw2 = dict(kw)
                r = run_baseline(k, kw2, latency)
                # baseline cannot dismiss the dialog: replay with the same dialog to show the outcome
                r = _baseline_with_modal(k, kw2, latency, modal_at)
            else:
                r = fn()
            rows.append({"scenario": name, "variant": label, "ok": r["ok"], "elapsed_s": round(r["elapsed"], 2),
                         "actions": r["actions"], "llm_calls": r["llm_calls"], "failures": r.get("failures", 0),
                         "recoveries": r.get("recoveries", 0), "replans": r.get("replans", 0),
                         "action_p50_ms": r["metrics"]["latency_ms"].get("action", {}).get("p50"),
                         "action_p95_ms": r["metrics"]["latency_ms"].get("action", {}).get("p95"),
                         "screenshot_p50_ms": r["metrics"]["latency_ms"].get("screenshot", {}).get("p50"),
                         "settle_p50_ms": r["metrics"]["latency_ms"].get("settle", {}).get("p50")})
    if only is None or only in "crash restart":
        rows.append(_restart_scenario(6 if quick else 20, latency))
    return rows


def _baseline_with_modal(n, kw, latency, modal_at):
    d = MockDesktop(**kw)
    d.modal_at = modal_at
    # same blind coordinate loop; the modal swallows clicks and nothing notices
    m = Metrics()
    t0 = time.perf_counter()
    from .mock import LAYOUT
    lay = {k: {n_: r for n_, _, r in v} for k, v in LAYOUT.items()}
    c = lambda s, nme: (lay[s][nme][0] + lay[s][nme][2] // 2, lay[s][nme][1] + lay[s][nme][3] // 2)
    llm = 0
    for i in range(1, n + 1):
        for fn, a in ((d.click, c("home", "New note")), (d.click, c("editor", "Title")), (d.type_text, (f"N{i}",)),
                      (d.click, c("editor", "Body")), (d.type_text, (f"b{i}",)), (d.click, c("editor", "Save")),
                      (d.click, c("saved", "Back"))):
            time.sleep(latency)
            llm += 1
            with m.timer("action"):
                fn(*a)
                d.wait(d.fixed_wait)
            d.mark_dirty()
            with m.timer("screenshot"):
                d.screenshot_b64()
    ok = d.notes == [f"N{i}" for i in range(1, n + 1)]
    return {"ok": ok, "elapsed": time.perf_counter() - t0, "actions": llm, "llm_calls": llm, "metrics": m.summary()}


def _restart_scenario(n, latency):
    """Kill the 'process' mid-task, start a fresh Runtime on the same SQLite file and finish the task."""
    path = os.path.join(tempfile.mkdtemp(), "tasks.db")
    d = MockDesktop(action_latency=0.01, render_delay=0.05, capture_latency=0.01)
    d.modal_at = None
    orig = d.click
    count = {"n": 0}

    def crashing_click(*a, **k):
        count["n"] += 1
        if count["n"] == (n * 4) // 2 + 1:
            raise Crash()
        return orig(*a, **k)
    d.click = crashing_click
    t0 = time.perf_counter()
    rt, _ = make_runtime(d, latency, TaskStore(path))
    tid = None
    try:
        rt.run(goal_for(n))
    except Crash:
        tid = rt.store.list_tasks()[0]["id"]
    d.click = orig
    rt2, _ = make_runtime(d, latency, TaskStore(path))
    # The injected crash occurs before the click, so retry is known to be safe here.
    rt2.store.resolve_action(tid, "retry")
    res = rt2.run("", task_id=tid)
    ok = res.status == "done" and d.notes == [f"N{i}" for i in range(1, n + 1)]
    return {"scenario": f"crash + restart recovery ({n} notes)", "variant": "runtime", "ok": ok,
            "elapsed_s": round(time.perf_counter() - t0, 2), "actions": rt.store.action_count(tid) if tid else 0,
            "llm_calls": 0, "failures": res.failures, "recoveries": 1 if ok else 0, "replans": res.replans,
            "action_p50_ms": None, "action_p95_ms": None, "screenshot_p50_ms": None, "settle_p50_ms": None}


def markdown(rows):
    cols = ["scenario", "variant", "ok", "elapsed_s", "actions", "llm_calls", "failures", "recoveries", "replans",
            "action_p50_ms", "action_p95_ms", "screenshot_p50_ms", "settle_p50_ms"]
    out = ["| " + " | ".join(cols) + " |", "|" + "---|" * len(cols)]
    for r in rows:
        out.append("| " + " | ".join("" if r[c] is None else str(r[c]) for c in cols) + " |")
    rt = [r for r in rows if r["variant"] != "baseline"]
    out += ["", f"Task success: baseline {sum(r['ok'] for r in rows if r['variant']=='baseline')}/"
            f"{sum(1 for r in rows if r['variant']=='baseline')}, runtime {sum(r['ok'] for r in rt)}/{len(rt)}."]
    return "\n".join(out)


def main(argv=None):
    ap = argparse.ArgumentParser(prog="python -m cuaboss.bench")
    ap.add_argument("--quick", action="store_true")
    ap.add_argument("--llm-latency", type=float, default=0.05, help="simulated seconds per model call")
    ap.add_argument("--out", help="write markdown table here")
    ap.add_argument("--only", help="run only scenarios whose name contains this")
    ap.add_argument("--json-out", help="write raw rows as JSON here")
    ap.add_argument("--merge", nargs="+", help="merge JSON row files into one markdown table and exit")
    a = ap.parse_args(argv)
    if a.merge:
        rows = [r for f in a.merge for r in json.load(open(f))]
        md = markdown(rows)
        print(md)
        if a.out:
            open(a.out, "w").write(md + "\n")
        return 0
    rows = run_suite(a.quick, a.llm_latency, a.only)
    if a.json_out:
        json.dump(rows, open(a.json_out, "w"))
    md = markdown(rows)
    print(md)
    if a.out:
        with open(a.out, "w") as f:
            f.write(md + "\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
