# Benchmarks

Four scripts, one per metric. Each prints a table and records the run in `benchmarks/results/`.

| Metric | Script | What it measures |
|---|---|---|
| Latency p50/p95/p99 | `bench_latency.py` | Time per tool call (screenshot, find_element, click_element, move, batch) through `cuaboss.tools.call` |
| Action reliability | `bench_reliability.py` | Share of actions whose effect is verified, with a 95% Wilson interval. Mock: at 0/5/15% dropped clicks. Real: the cursor lands where told |
| End-to-end completion | `bench_e2e.py` | Share of full plan/act/verify runs that end in the correct final state (clean, flaky, blocking dialog, long horizon, crash + resume) |
| Memory and CPU | `bench_resources.py` | RSS (mean, peak, growth) and CPU% (mean, p95, max) idle and under load, sampled every 100 ms |

## Run

```
pip install -e ".[dev,bench]"
python benchmarks/run_all.py                 # all four on the mock desktop (~10 min)
python benchmarks/run_all.py --quick         # smoke run (~1-2 min)
python benchmarks/run_all.py --target real   # latency, reliability, resources on this machine's desktop
python benchmarks/run_all.py --note "after OCR change"
```

Or run one: `python benchmarks/bench_latency.py -n 500`, `python benchmarks/bench_e2e.py -n 30 --only flaky --baseline`.

## Where results go

- `results/RESULTS.md`: table of every run, newest first (commit, machine, headline numbers).
- `results/history.jsonl`: one JSON object per run, appended.
- `results/<UTC time>_<target>_<benchmark>.json`: full detail of each run.

Use `--no-record` to print only. Set `CUABOSS_BENCH_DIR` to write somewhere else. Commit `results/` when you want a run kept in the repo.

## Mock vs real

`--target mock` (default) uses the simulated notes app with injected latencies (10 ms per OS action, 50 ms render, 10 ms capture)
and a scripted model. It is deterministic enough for CI and shows runtime overhead and failure handling. It says nothing about
a real OS, a real accessibility tree, OCR accuracy or real model latency. Every mock run is tagged with that caveat.

`--target real` talks to your actual desktop. Safe by default: latency uses screenshot, screen_size, ui_elements and mouse move
(add `--query "Save button"` for find_element, and `--allow-input --click-xy X,Y` to also time clicks). Reliability moves the
mouse to random points and reads the position back. Resources uses real capture and your real a11y/OCR providers.
Grant Screen Recording and Accessibility on macOS first.

## Real-desktop extras (not part of `run_all.py`)

```
python benchmarks/bench_idle.py --target real --server --note "laptop idle"
set CUABOSS_REASONING_MODEL=anthropic:claude-sonnet-4-5
python benchmarks/bench_real_tasks.py --target real --list
python benchmarks/bench_real_tasks.py --target real -n 3 --note "laptop real tasks"
```

- `bench_idle.py`: CPU/RSS while cuaboss waits for a request (desktop + perceiver, and with `--server` the real server process).
  It also samples a control phase with nothing running. On Windows `psutil` CPU readings are quantised to the ~15 ms timer tick,
  so the control alone shows several percent: judge cuaboss by the difference from the control, not the raw number.
- `bench_real_tasks.py`: runs full tasks through `Runtime` with your real model. Completed = Runtime says done AND the result
  checks out (expected files, or a y/N question for the calculator task). Takes over mouse and keyboard; custom tasks via `--tasks-file`.
  Costs model calls: start with `-n 1`.
