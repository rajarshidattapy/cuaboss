"""End-to-end task completion rate: full plan -> act -> verify runs through cuaboss.agent.Runtime.

    python benchmarks/bench_e2e.py                    # all mock scenarios, 10 runs each (~8 min)
    python benchmarks/bench_e2e.py -n 50 --only flaky
    python benchmarks/bench_e2e.py --baseline         # also run the old one-call-per-action loop for comparison

A run counts as completed only if the final desktop state is correct (all notes exist), not merely if the runtime
reports "done". Mock target only: the scripted model needs no API key, so this measures the runtime's planning,
recovery and resume logic, not a real model's accuracy. For real tasks use `cuaboss run` and record outcomes by hand.
Each run uses a different random seed so flaky scenarios are not the same dice roll every time.
"""
import argparse
import os
import tempfile
import time

import common  # noqa: F401
from common import add_target_args, latency_stats, rate, record

from cuaboss import bench
from cuaboss.memory import TaskStore

KW = dict(action_latency=0.01, render_delay=0.05, capture_latency=0.01)
SCEN = {
    "clean (8 notes)": (8, dict(KW), None),
    "flaky clicks 15% (8 notes)": (8, dict(KW, flake_rate=0.15), None),
    "blocking dialog mid-task (8 notes)": (8, dict(KW), 12),
    "long horizon (20 notes)": (20, dict(KW), None),
}


def one(n, kw, modal_at, seed, baseline):
    kw = dict(kw, seed=seed)
    if baseline:
        r = bench._baseline_with_modal(n, kw, 0.05, modal_at) if modal_at else bench.run_baseline(n, kw, 0.05)
    else:
        r = bench.run_runtime(n, kw, 0.05, True, modal_at)
    return r["ok"], r["elapsed"], r["actions"], r["llm_calls"]


def main():
    ap = argparse.ArgumentParser()
    add_target_args(ap)
    ap.add_argument("-n", "--runs", type=int, default=10, help="runs per scenario (a run is 10-25 s; default is ~8 min total)")
    ap.add_argument("--only", help="scenario name substring")
    ap.add_argument("--baseline", action="store_true", help="also run the original blind loop")
    a = ap.parse_args()
    if a.target != "mock":
        raise SystemExit("e2e on the real desktop needs a real model and app: use `cuaboss run` for that. "
                         "This script runs the mock target.")
    variants = [("runtime", False)] + ([("baseline", True)] if a.baseline else [])
    scen = {k: v for k, v in SCEN.items() if not a.only or a.only in k}
    out, tot_ok, tot_n = {}, 0, 0
    print(f"{'scenario':38} {'variant':9} {'completed':>10} {'rate':>7}  95% CI            elapsed p50/p95 s")
    for name, (n, kw, modal) in scen.items():
        for label, base in variants:
            oks, els, acts, llms = 0, [], [], []
            for i in range(a.runs):
                ok, el, ac, ll = one(n, kw, modal, 1000 + i, base)
                oks += bool(ok); els.append(el); acts.append(ac); llms.append(ll)
            r = rate(oks, a.runs)
            st = latency_stats(els)
            out.setdefault(name, {})[label] = dict(r, elapsed_s={"p50": round(st["p50"] / 1000, 2), "p95": round(st["p95"] / 1000, 2)},
                                                 mean_actions=round(sum(acts) / len(acts), 1), mean_llm_calls=round(sum(llms) / len(llms), 1))
            print(f"{name:38} {label:9} {str(oks)+'/'+str(a.runs):>10} {100*r['rate']:6.1f}%  {r['ci95']}   "
                  f"{st['p50']/1000:.2f}/{st['p95']/1000:.2f}", flush=True)
            if label == "runtime":
                tot_ok += oks; tot_n += a.runs
    # crash + resume
    if not a.only or "crash" in a.only:
        oks, els = 0, []
        for i in range(max(3, a.runs // 4)):
            r = bench._restart_scenario(8, 0.05)
            oks += bool(r["ok"]); els.append(r["elapsed_s"])
        k = max(3, a.runs // 4)
        out["crash + restart recovery (8 notes)"] = {"runtime": dict(rate(oks, k), elapsed_s={"p50": sorted(els)[len(els) // 2]})}
        tot_ok += oks; tot_n += k
        print(f"{'crash + restart recovery (8 notes)':38} {'runtime':9} {str(oks)+'/'+str(k):>10} {100*oks/k:6.1f}%")
    record("e2e", a.target, {"runs_per_scenario": a.runs, "baseline": a.baseline, "only": a.only},
           {"scenarios": out, "overall": rate(tot_ok, tot_n)}, a.note, not a.no_record)


if __name__ == "__main__":
    main()
