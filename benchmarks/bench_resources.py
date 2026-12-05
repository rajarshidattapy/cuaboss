"""Memory and CPU footprint of the cuaboss process under load.

    python benchmarks/bench_resources.py                       # mock desktop, 60 s steady load
    python benchmarks/bench_resources.py --seconds 120
    python benchmarks/bench_resources.py --target real         # real screen capture + real a11y/OCR providers
    python benchmarks/bench_resources.py --server              # also measure `cuaboss` server process (if installed)

Phases: idle (imports + desktop, no load), then steady load (screenshot + find_element + move in a loop with a
1 in 5 duty to batch). Samples this process with psutil every 100 ms: RSS (MB), CPU% (of one core; >100 means
several cores), thread count. Also reports RSS growth over the load phase, to catch leaks.
Needs psutil:  pip install psutil
"""
import argparse
import threading
import time

import common  # noqa: F401
from common import add_target_args, make_desktop, percentile, record

try:
    import psutil
except ImportError:
    raise SystemExit("psutil is required: pip install psutil")

from cuaboss import tools


class Sampler(threading.Thread):
    def __init__(self, proc, interval=0.1):
        super().__init__(daemon=True)
        self.proc, self.interval, self.stop_ev = proc, interval, threading.Event()
        self.rss, self.cpu, self.threads = [], [], []

    def run(self):
        self.proc.cpu_percent(None)
        while not self.stop_ev.wait(self.interval):
            try:
                self.rss.append(self.proc.memory_info().rss / 2 ** 20)
                self.cpu.append(self.proc.cpu_percent(None))
                self.threads.append(self.proc.num_threads())
            except psutil.Error:
                break

    def stop(self):
        self.stop_ev.set()
        self.join()


def summarize(s):
    if not s.rss:
        return {}
    third = max(1, len(s.rss) // 3)
    return {"samples": len(s.rss),
            "rss_mb": {"mean": round(sum(s.rss) / len(s.rss), 1), "peak": round(max(s.rss), 1),
                       "growth_first_to_last_third": round(sum(s.rss[-third:]) / third - sum(s.rss[:third]) / third, 2)},
            "cpu_percent": {"mean": round(sum(s.cpu) / len(s.cpu), 1), "p95": round(percentile(s.cpu, 95), 1),
                            "max": round(max(s.cpu), 1)},
            "threads_max": max(s.threads)}


def workload(d, seconds, query):
    end = time.monotonic() + seconds
    i = 0
    while time.monotonic() < end:
        tools.call(d, "screenshot", {})
        tools.call(d, "find_element", {"query": query})
        tools.call(d, "move", {"x": 10 + i % 50, "y": 10 + i % 40, "screenshot": False})
        if i % 5 == 0:
            tools.call(d, "batch", {"actions": [{"tool": "move", "args": {"x": 20, "y": 20}},
                                                {"tool": "move", "args": {"x": 40, "y": 40}}]})
        i += 1
    return i


def main():
    ap = argparse.ArgumentParser()
    add_target_args(ap)
    ap.add_argument("--seconds", type=float, default=60)
    ap.add_argument("--idle-seconds", type=float, default=5)
    ap.add_argument("--query", default="New note", help="find_element query (use a real on-screen label on the real target)")
    ap.add_argument("--server", action="store_true", help="also launch `cuaboss` and sample that process while idle")
    a = ap.parse_args()

    proc = psutil.Process()
    d = make_desktop(a.target)
    idle = Sampler(proc); idle.start(); time.sleep(a.idle_seconds); idle.stop()
    load = Sampler(proc); load.start()
    iters = workload(d, a.seconds, a.query)
    load.stop()
    res = {"idle": summarize(idle), "load": summarize(load), "load_iterations": iters,
           "rss_mb": summarize(load)["rss_mb"], "cpu_percent": summarize(load)["cpu_percent"]}
    if a.server:
        import subprocess, sys
        p = subprocess.Popen([sys.executable, "-m", "cuaboss.cli", "--no-tunnel"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        time.sleep(3)
        s = Sampler(psutil.Process(p.pid)); s.start(); time.sleep(a.idle_seconds); s.stop()
        p.terminate()
        res["server_idle"] = summarize(s)

    for ph in ("idle", "load"):
        r = res[ph]
        print(f"{ph:5}  RSS mean {r['rss_mb']['mean']} MB  peak {r['rss_mb']['peak']} MB  "
              f"growth {r['rss_mb']['growth_first_to_last_third']} MB  |  CPU mean {r['cpu_percent']['mean']}%  "
              f"p95 {r['cpu_percent']['p95']}%  max {r['cpu_percent']['max']}%  |  threads {r['threads_max']}")
    print(f"load iterations: {iters} in {a.seconds}s")
    record("resources", a.target, {"seconds": a.seconds, "idle_seconds": a.idle_seconds, "query": a.query}, res, a.note, not a.no_record)


if __name__ == "__main__":
    main()
