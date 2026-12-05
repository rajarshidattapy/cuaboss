"""Idle CPU and memory on the real target: what cuaboss costs while it is just waiting for a request.

    python benchmarks/bench_idle.py                 # 3 phases x 30 s
    python benchmarks/bench_idle.py --seconds 60 --server

Phases, each sampled every 100 ms for --seconds after a short warm-up that is thrown away:
  control   a sampler thread and nothing else. This is the measurement floor: psutil polling itself costs CPU, so
            anything the other phases show above this is cuaboss, not the sampler.
  desktop   the real Desktop + production Perceiver (a11y/OCR providers) built, then left alone.
  server    (--server) `python -m cuaboss.cli --no-tunnel` as a subprocess, with its children, waiting for a client.

CPU is reported two ways: % of one core (what psutil gives, >100 means several cores) and % of the whole machine
(that divided by core count), plus the machine-wide CPU during the phase so a busy laptop is visible in the numbers.
Close other apps first for a clean read. Needs psutil:  pip install psutil
"""
import argparse
import os
import subprocess
import sys
import threading
import time

import common  # noqa: F401
from common import add_target_args, percentile, record

try:
    import psutil
except ImportError:
    raise SystemExit("psutil is required: pip install psutil")

CORES = os.cpu_count() or 1


def family(proc):
    try:
        return [proc] + proc.children(recursive=True)
    except psutil.Error:
        return [proc]


class Sampler(threading.Thread):
    """Samples one process (plus its children if tree=True) and the machine-wide CPU."""

    def __init__(self, proc, tree=False, interval=0.1):
        super().__init__(daemon=True)
        self.proc, self.tree, self.interval = proc, tree, interval
        self.stop_ev = threading.Event()
        self.rss, self.cpu, self.machine, self.threads = [], [], [], []
        self._known = {}

    def _procs(self):
        procs = family(self.proc) if self.tree else [self.proc]
        for p in procs:
            if p.pid not in self._known:
                self._known[p.pid] = p
                try:
                    p.cpu_percent(None)  # prime
                except psutil.Error:
                    pass
        return [self._known[p.pid] for p in procs]

    def run(self):
        psutil.cpu_percent(None)
        self._procs()
        while not self.stop_ev.wait(self.interval):
            rss = cpu = thr = 0.0
            for p in self._procs():
                try:
                    rss += p.memory_info().rss / 2 ** 20
                    cpu += p.cpu_percent(None)
                    thr += p.num_threads()
                except psutil.Error:
                    pass
            self.rss.append(rss); self.cpu.append(cpu); self.threads.append(thr)
            self.machine.append(psutil.cpu_percent(None))

    def stop(self):
        self.stop_ev.set()
        self.join()


def summarize(s):
    if not s.rss:
        return {}
    cpu = s.cpu
    return {"samples": len(cpu),
            "rss_mb": {"mean": round(sum(s.rss) / len(s.rss), 1), "peak": round(max(s.rss), 1)},
            "cpu_core_percent": {"mean": round(sum(cpu) / len(cpu), 2), "p50": round(percentile(cpu, 50), 2),
                                 "p95": round(percentile(cpu, 95), 2), "max": round(max(cpu), 2)},
            "cpu_machine_percent_mean": round(sum(cpu) / len(cpu) / CORES, 2),
            "system_cpu_percent_mean": round(sum(s.machine) / len(s.machine), 1),
            "threads_max": int(max(s.threads))}


def measure(proc, seconds, warmup, tree=False):
    time.sleep(warmup)
    s = Sampler(proc, tree=tree)
    s.start()
    time.sleep(seconds)
    s.stop()
    return summarize(s)


def show(name, r):
    c = r["cpu_core_percent"]
    print(f"{name:8} CPU mean {c['mean']:6.2f}%  p50 {c['p50']:6.2f}%  p95 {c['p95']:6.2f}%  max {c['max']:6.1f}%  "
          f"(= {r['cpu_machine_percent_mean']:.2f}% of machine; system busy {r['system_cpu_percent_mean']}%)  "
          f"RSS {r['rss_mb']['mean']} MB  threads {r['threads_max']}", flush=True)


def main():
    ap = argparse.ArgumentParser()
    add_target_args(ap)
    ap.add_argument("--seconds", type=float, default=30, help="sampling time per phase")
    ap.add_argument("--warmup", type=float, default=3, help="seconds to let startup settle before sampling")
    ap.add_argument("--server", action="store_true", help="also measure the `cuaboss` server process while idle")
    ap.add_argument("--port", type=int, default=8791, help="port for the --server phase")
    a = ap.parse_args()
    if a.target != "real":
        raise SystemExit("bench_idle.py measures the real desktop (--target real); mock idle just measures Python.")

    me = psutil.Process()
    res = {"cores": CORES}
    print(f"idle benchmark: {a.seconds:.0f}s per phase on {CORES} cores. Leave the machine alone.", flush=True)

    res["control"] = measure(me, a.seconds, 1)
    show("control", res["control"])

    d = common.make_desktop("real")
    d.screen_size()
    res["desktop"] = measure(me, a.seconds, a.warmup)
    show("desktop", res["desktop"])

    if a.server:
        env = dict(os.environ, CUABOSS_SECRET="bench-idle-secret")
        p = subprocess.Popen([sys.executable, "-m", "cuaboss.cli", "--no-tunnel", "--port", str(a.port)],
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, env=env)
        try:
            res["server"] = measure(psutil.Process(p.pid), a.seconds, max(a.warmup, 5), tree=True)
            show("server", res["server"])
        finally:
            p.terminate()
            try:
                p.wait(5)
            except subprocess.TimeoutExpired:
                p.kill()

    floor = res["control"]["cpu_core_percent"]["mean"]
    for ph in ("desktop", "server"):
        if ph in res:
            res[ph]["cpu_over_control_core_percent"] = round(res[ph]["cpu_core_percent"]["mean"] - floor, 2)
            print(f"{ph}: {res[ph]['cpu_over_control_core_percent']:+.2f}% of a core above the measurement floor")
    # headline phase for RESULTS.md: the server if measured, else the desktop
    head = res.get("server") or res["desktop"]
    res["headline"] = {"phase": "server" if "server" in res else "desktop",
                       "cpu_core_percent_mean": head["cpu_core_percent"]["mean"],
                       "cpu_core_percent_p95": head["cpu_core_percent"]["p95"],
                       "rss_mb_mean": head["rss_mb"]["mean"], "floor_core_percent_mean": floor}
    record("idle", a.target, {"seconds": a.seconds, "warmup": a.warmup, "server": a.server}, res, a.note, not a.no_record)


if __name__ == "__main__":
    main()
