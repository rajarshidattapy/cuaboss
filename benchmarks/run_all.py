"""Run all four benchmarks and record each one.

    python benchmarks/run_all.py                  # mock desktop, a few minutes
    python benchmarks/run_all.py --quick          # smoke run, about a minute
    python benchmarks/run_all.py --target real    # latency, reliability and resources on your real desktop
    python benchmarks/run_all.py --target real --allow-input --click-xy 400,300   # also time real clicks/typing
    python benchmarks/run_all.py --note "after OCR change"

Results land in benchmarks/results/ (RESULTS.md is the table, history.jsonl and per-run JSON are the raw data).
"""
import argparse
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--target", choices=["mock", "real"], default="mock")
    ap.add_argument("--quick", action="store_true")
    ap.add_argument("--note", default="")
    ap.add_argument("--no-record", action="store_true")
    ap.add_argument("--allow-input", action="store_true", help="real target: let the latency bench click and type")
    ap.add_argument("--click-xy", default="400,300", help="with --allow-input: where to click")
    a = ap.parse_args()
    q = a.quick
    common = ["--target", a.target, "--note", a.note] + (["--no-record"] if a.no_record else [])
    latency_args = ["-n", "30" if q else "200"]
    if a.allow_input:
        latency_args += ["--allow-input", "--click-xy", a.click_xy]
    jobs = [("bench_latency.py", latency_args),
            ("bench_reliability.py", ["-n", "40" if q else "300"]),
            ("bench_resources.py", ["--seconds", "10" if q else "60", "--idle-seconds", "2" if q else "5"])]
    if a.target == "mock":
        jobs.append(("bench_e2e.py", ["-n", "2" if q else "10"]))
    else:
        print("note: e2e completion needs a real model and app, skipped on --target real (run `cuaboss run` for that).")
    bad = 0
    for script, args in jobs:
        print(f"\n===== {script} =====", flush=True)
        bad += subprocess.call([sys.executable, str(HERE / script), *common, *args]) != 0
    sys.exit(1 if bad else 0)


if __name__ == "__main__":
    main()
