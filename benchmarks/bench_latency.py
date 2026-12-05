"""Latency p50/p95/p99 per tool call, measured through cuaboss.tools.call (the path the MCP server uses).

    python benchmarks/bench_latency.py                       # mock desktop, 200 samples per op
    python benchmarks/bench_latency.py --target real         # your desktop: read-only ops + mouse move
    python benchmarks/bench_latency.py --target real --allow-input --click-xy 400,300
    python benchmarks/bench_latency.py --target real --query "Save button"

Real target is safe by default: screenshot, screen_size, ui_elements, find_element (with --query) and move.
Clicks and typing run only with --allow-input, at the point you give with --click-xy.
"""
import argparse
import time

import common  # noqa: F401  (sets sys.path)
from common import add_target_args, latency_stats, make_desktop, record

from cuaboss import tools


def timed(desktop, name, args, n, warmup):
    out, errors = [], 0
    for i in range(n + warmup):
        t0 = time.perf_counter()
        try:
            tools.call(desktop, name, args)
            ok = True
        except Exception:
            ok = False
        dt_ = time.perf_counter() - t0
        if i >= warmup:
            out.append(dt_)
            errors += (not ok)
    s = latency_stats(out)
    s["errors"] = errors
    return s


def main():
    ap = argparse.ArgumentParser()
    add_target_args(ap)
    ap.add_argument("-n", "--samples", type=int, default=200)
    ap.add_argument("--warmup", type=int, default=5)
    ap.add_argument("--query", default=None, help="element description for find_element on the real target")
    ap.add_argument("--allow-input", action="store_true", help="real target: also time click and type")
    ap.add_argument("--click-xy", default="400,300", help="real target, with --allow-input: where to click (screenshot coords)")
    a = ap.parse_args()

    d = make_desktop(a.target)
    ops = {}
    plan = [("screenshot", {}), ("screen_size", {}), ("ui_elements", {"max_items": 80})]
    if a.target == "mock":
        plan += [("find_element", {"query": "New note"}),
                 ("move", {"x": 30, "y": 30, "screenshot": False})]
    else:
        if a.query:
            plan.append(("find_element", {"query": a.query}))
        w, h = d.w, d.h
        plan.append(("move", {"x": w // 2, "y": h // 2, "screenshot": False}))
    for name, args in plan:
        print(f"timing {name} ...", flush=True)
        ops[name] = timed(d, name, args, a.samples, a.warmup)
    if a.target == "mock":
        # click_element on the mock toggles scenes, so reset between samples
        out, errs = [], 0
        for i in range(a.samples + a.warmup):
            d.scene, d.focus = "home", None
            d._busy_until = 0.0
            t0 = time.perf_counter()
            try:
                tools.call(d, "click_element", {"query": "New note"})
            except Exception:
                errs += i >= a.warmup
            if i >= a.warmup:
                out.append(time.perf_counter() - t0)
        ops["click_element"] = dict(latency_stats(out), errors=errs)
        d.scene, d._busy_until = "home", 0.0
        ops["batch(click,click,type)"] = timed(d, "batch", {"actions": [
            {"tool": "move", "args": {"x": 20, "y": 20}}, {"tool": "move", "args": {"x": 30, "y": 30}},
            {"tool": "type", "args": {"text": "x"}}]}, a.samples, a.warmup)
    elif a.allow_input:
        x, y = (int(v) for v in a.click_xy.split(","))
        ops["click"] = timed(d, "click", {"x": x, "y": y}, a.samples, a.warmup)
        ops["click (no screenshot, no settle)"] = timed(d, "click", {"x": x, "y": y, "screenshot": False, "settle": False}, a.samples, a.warmup)

    print(f"\n{'op':34} {'n':>5} {'p50':>9} {'p95':>9} {'p99':>9} {'max':>9}  errors  (ms)")
    for k, s in ops.items():
        print(f"{k:34} {s['n']:>5} {s['p50']:>9} {s['p95']:>9} {s['p99']:>9} {s['max']:>9}  {s['errors']}")
    record("latency", a.target, {"samples": a.samples, "warmup": a.warmup, "allow_input": a.allow_input},
           {"unit": "ms", "ops": ops}, a.note, not a.no_record)


if __name__ == "__main__":
    main()
