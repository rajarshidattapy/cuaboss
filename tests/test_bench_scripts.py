import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def run(script, *args, tmp):
    env = dict(os.environ, CUABOSS_BENCH_DIR=str(tmp))
    return subprocess.run([sys.executable, str(ROOT / "benchmarks" / script), *args], env=env, cwd=ROOT,
                          capture_output=True, text=True, timeout=120)


def test_latency_records(tmp_path):
    r = run("bench_latency.py", "-n", "3", "--warmup", "1", tmp=tmp_path)
    assert r.returncode == 0, r.stderr
    assert (tmp_path / "history.jsonl").exists() and (tmp_path / "RESULTS.md").exists()


def test_reliability_records(tmp_path):
    r = run("bench_reliability.py", "-n", "5", "--flake", "0", tmp=tmp_path)
    assert r.returncode == 0, r.stderr
    assert "recorded:" in r.stdout


def test_percentile_and_wilson():
    sys.path.insert(0, str(ROOT / "benchmarks"))
    from common import percentile, wilson
    assert percentile([1, 2, 3, 4], 50) == 2 and percentile([1, 2, 3, 4], 99) == 4
    lo, hi = wilson(10, 10)
    assert hi == 1.0 and 0.7 < lo < 1.0
