"""Action reliability: the fraction of actions whose intended effect actually happened.

    python benchmarks/bench_reliability.py                    # mock, 300 trials per tool per flake level
    python benchmarks/bench_reliability.py --flake 0,0.05,0.15
    python benchmarks/bench_reliability.py --target real      # OS-level check: move the mouse, read the position back

An action counts as ok only if the effect is verified, not if the call returned. Mock: the next scene or the typed
value is visible in the app state. Real: the cursor lands within --tolerance px of the target.
Reported with a 95% Wilson interval. Mock flake levels inject silently dropped clicks, so the "blind" row
(raw coordinates, no verification) shows what verify-and-retry buys. "overall" = single-try click_element and type_into across the flake levels.
"""
import argparse
import random
import time

import common  # noqa: F401
from common import add_target_args, make_desktop, rate, record

from cuaboss import tools
from cuaboss.mock import LAYOUT
from cuaboss.perception import Perceiver


def centre(scene, name):
    for n, _, (x, y, w, h) in LAYOUT[scene]:
        if n == name:
            return x + w // 2, y + h // 2


def reset(d):
    d.scene, d.focus, d.modal = "home", None, False
    d.fields = {"Title": "", "Body": ""}
    d._busy_until = 0.0


def mock_trials(flake, n, seed):
    results = {"blind click (raw coordinates)": [0, 0], "click_element, single try": [0, 0],
               "click_element + verify + 2 retries": [0, 0], "type_into, single try": [0, 0]}
    d = make_desktop("mock", flake_rate=flake, seed=seed, action_latency=0.0, render_delay=0.0, capture_latency=0.0)
    d.perceiver = Perceiver(d, d.perceiver.providers, ttl=0.0)
    retries = 2  # a local verify-and-retry loop, a stand-in for the runtime's postcondition retry
    for _ in range(n):
        reset(d)
        x, y = centre("home", "New note")
        tools.call(d, "click", {"x": x, "y": y, "screenshot": False, "settle": False})
        results["blind click (raw coordinates)"][0] += d.scene == "editor"
        results["blind click (raw coordinates)"][1] += 1

        reset(d)
        try:
            tools.call(d, "click_element", {"query": "New note", "screenshot": False, "settle": False})
        except Exception:
            pass
        results["click_element, single try"][0] += d.scene == "editor"
        results["click_element, single try"][1] += 1

        reset(d)
        for _try in range(1 + retries):
            try:
                tools.call(d, "click_element", {"query": "New note", "screenshot": False, "settle": False})
            except Exception:
                pass
            if d.scene == "editor":
                break
        results["click_element + verify + 2 retries"][0] += d.scene == "editor"
        results["click_element + verify + 2 retries"][1] += 1

        d.scene, d._busy_until = "editor", 0.0
        d.fields = {"Title": "", "Body": ""}
        try:
            tools.call(d, "type_into", {"query": "Title", "text": "abc", "screenshot": False, "settle": False})
        except Exception:
            pass
        results["type_into, single try"][0] += d.fields.get("Title") == "abc"
        results["type_into, single try"][1] += 1
    return results, retries


def real_trials(n, tol, seed):
    d = make_desktop("real")
    rng = random.Random(seed)
    ok = 0
    errs = []
    for _ in range(n):
        x, y = rng.randint(20, d.w - 20), rng.randint(20, d.h - 20)
        try:
            tools.call(d, "move", {"x": x, "y": y, "screenshot": False, "settle": False})
            time.sleep(0.02)
            px, py = d.pg.position()
            ex, ey = int(x / d.scale), int(y / d.scale)
            err = max(abs(px - ex), abs(py - ey))
            errs.append(err)
            ok += err <= tol / max(d.scale, 0.01)
        except Exception:
            errs.append(9999)
    return {"mouse move lands on target": [ok, n]}, errs


def main():
    ap = argparse.ArgumentParser()
    add_target_args(ap)
    ap.add_argument("-n", "--trials", type=int, default=300)
    ap.add_argument("--flake", default="0,0.05,0.15", help="mock only: comma separated dropped-click probabilities")
    ap.add_argument("--tolerance", type=int, default=3, help="real only: allowed cursor error in px")
    ap.add_argument("--seed", type=int, default=1)
    a = ap.parse_args()

    groups, tot_ok, tot_n = {}, 0, 0
    if a.target == "mock":
        for f in [float(x) for x in a.flake.split(",")]:
            res, retries = mock_trials(f, a.trials, a.seed)
            groups[f"flake_rate={f}"] = {k: rate(*v) for k, v in res.items()}
            groups[f"flake_rate={f}"]["_retries_used"] = retries
        extra = {}
        # overall = single-try tool actions (click_element, type_into) across all flake levels
        for g in groups.values():
            for k in ("click_element, single try", "type_into, single try"):
                tot_ok += g[k]["ok"]; tot_n += g[k]["n"]
    else:
        res, errs = real_trials(a.trials, a.tolerance, a.seed)
        groups["real"] = {k: rate(*v) for k, v in res.items()}
        extra = {"cursor_error_px_max": max(errs) if errs else None}
        for g in groups.values():
            for v in g.values():
                tot_ok += v["ok"]; tot_n += v["n"]

    print(f"\n{'group':18} {'action':52} {'ok/n':>10} {'rate':>7}  95% CI")
    for gname, g in groups.items():
        for k, v in g.items():
            if k.startswith("_"):
                continue
            print(f"{gname:18} {k:52} {str(v['ok'])+'/'+str(v['n']):>10} {100*v['rate']:6.1f}%  {v['ci95']}")
    record("reliability", a.target, {"trials": a.trials, "flake": a.flake, "tolerance_px": a.tolerance, "seed": a.seed},
           {"groups": groups, "overall": rate(tot_ok, tot_n), **extra}, a.note, not a.no_record)


if __name__ == "__main__":
    main()
