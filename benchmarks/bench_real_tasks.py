"""End-to-end completion on the REAL desktop with a real model: drives cuaboss.agent.Runtime like `cuaboss run` does.

    set CUABOSS_REASONING_MODEL=anthropic:claude-sonnet-4-5     (and/or CUABOSS_FAST_MODEL, same as `cuaboss run`)
    python benchmarks/bench_real_tasks.py --list
    python benchmarks/bench_real_tasks.py                        # every built-in task once
    python benchmarks/bench_real_tasks.py -n 3 --only notes      # 3 attempts of the matching tasks
    python benchmarks/bench_real_tasks.py --tasks-file my_tasks.json

A task counts as completed only if the Runtime reports "done" AND the success check passes. Checks read the result
(a file the task had to create), so the runtime saying "done" is not taken on trust. A task with no automatic check
asks you y/N after the run; with --no-prompt it is recorded as "unverified" and left out of the completion rate.

This takes over the mouse and keyboard. Do not touch the machine while a task runs. Move the mouse into a screen
corner to abort (pyautogui failsafe). Files are written under a fresh temp folder, never your own documents.

Tasks file (JSON): [{"name": "...", "goal": "... use {dir} for the scratch folder ...",
                     "expect_files": {"a.txt": "text that must be inside"}, "manual": "question to ask you"}]
"""
import argparse
import json
import platform
import shutil
import sys
import tempfile
import time
from pathlib import Path

import common  # noqa: F401
from common import add_target_args, latency_stats, rate, record

SYS = platform.system()
EDITOR = {"Windows": "Notepad", "Darwin": "TextEdit (plain text mode)"}.get(SYS, "a plain text editor such as gedit")
CALC = {"Windows": "Calculator", "Darwin": "Calculator"}.get(SYS, "the calculator app")

BUILTIN = [
    {"name": "notes: one file",
     "goal": f"Open {EDITOR}, type exactly: cuaboss benchmark one. Save the file as {{dir}}/note1.txt, then close {EDITOR}.",
     "expect_files": {"note1.txt": "cuaboss benchmark one"}},
    {"name": "notes: three files",
     "goal": (f"Using {EDITOR}, create three separate text files in {{dir}}: note_a.txt containing exactly 'alpha', "
              "note_b.txt containing exactly 'beta', and note_c.txt containing exactly 'gamma'. "
              f"Close {EDITOR} when all three are saved."),
     "expect_files": {"note_a.txt": "alpha", "note_b.txt": "beta", "note_c.txt": "gamma"}},
    {"name": "calculator: 123 x 456",
     "goal": f"Open {CALC} and compute 123 * 456. Leave the result showing on screen.",
     "manual": "Does the calculator show 56088 (or 56,088)?"},
]


def check_files(folder: Path, expect: dict):
    missing, wrong = [], []
    for fname, needle in expect.items():
        p = folder / fname
        if not p.exists():
            missing.append(fname)
            continue
        try:
            body = p.read_text(encoding="utf-8-sig", errors="replace")
        except OSError as e:
            wrong.append(f"{fname} unreadable: {e}")
            continue
        if needle.strip().lower() not in body.lower():
            wrong.append(f"{fname} has {body.strip()[:40]!r}")
    if missing or wrong:
        return False, "; ".join(([f"missing {', '.join(missing)}"] if missing else []) + wrong)
    return True, "all expected files present"


def run_one(task, folder: Path, router, args):
    """Returns a result dict for one attempt."""
    from cuaboss.agent import Config, Runtime
    from cuaboss.desktop import Desktop
    from cuaboss.memory import TaskStore
    from cuaboss.perception import Perceiver, default_providers
    from cuaboss.reliability import ApprovalGate, CancelToken, terminal_approver

    desk = Desktop()
    desk.perceiver = Perceiver(desk, default_providers())
    gate = ApprovalGate(None if args.yes_sensitive else terminal_approver)
    if args.yes_sensitive:
        gate.policy.allow_all = True
    db = folder / "tasks.db"
    rt = Runtime(desk, router, TaskStore(str(db)), gate=gate, config=Config(max_actions=args.max_actions))
    token = CancelToken()
    timer = None
    if args.timeout:
        import threading
        timer = threading.Timer(args.timeout, token.cancel, args=(f"benchmark timeout after {args.timeout}s",))
        timer.daemon = True
        timer.start()
    goal = task["goal"].replace("{dir}", str(folder))
    t0 = time.perf_counter()
    try:
        res = rt.run(goal, cancel=token)
        status, summary, extra = res.status, res.summary, {
            "actions": res.actions, "failures": res.failures, "recoveries": res.recoveries,
            "replans": res.replans, "llm_calls": res.llm_calls}
    except Exception as e:  # a crash is a failed attempt, not a reason to lose the other results
        status, summary, extra = "crashed", f"{type(e).__name__}: {e}", {}
    finally:
        if timer:
            timer.cancel()
    elapsed = time.perf_counter() - t0

    if "expect_files" in task:
        ok_check, detail = check_files(folder, task["expect_files"])
        verified = True
    elif "manual" in task and not args.no_prompt:
        try:
            ans = input(f"\n  CHECK: {task['manual']} [y/N] ")
        except EOFError:
            ans = ""
        ok_check, detail, verified = ans.strip().lower() in ("y", "yes"), "manual check", True
    else:
        ok_check, detail, verified = False, "no automatic check (use without --no-prompt to answer it yourself)", False
    completed = bool(verified and status == "done" and ok_check)
    return dict(status=status, summary=summary[:300], check_ok=ok_check if verified else None, check_detail=detail,
                verified=verified, completed=completed, elapsed_s=round(elapsed, 2), **extra)


def main():
    ap = argparse.ArgumentParser()
    add_target_args(ap)
    ap.add_argument("-n", "--runs", type=int, default=1, help="attempts per task (default 1; real model calls cost money)")
    ap.add_argument("--only", help="run tasks whose name contains this")
    ap.add_argument("--tasks-file", help="JSON list of tasks instead of the built-in ones")
    ap.add_argument("--list", action="store_true", help="show the tasks and exit")
    ap.add_argument("--countdown", type=int, default=5, help="seconds to wait before the first task so you can step away")
    ap.add_argument("--timeout", type=float, default=300, help="cancel an attempt after this many seconds (0 = none)")
    ap.add_argument("--max-actions", type=int, default=150, help="action budget per attempt")
    ap.add_argument("--no-prompt", action="store_true", help="do not ask y/N for tasks without an automatic check")
    ap.add_argument("--yes-sensitive", action="store_true", help="skip approval prompts (dangerous)")
    ap.add_argument("--keep-files", action="store_true", help="do not delete the scratch folders afterwards")
    a = ap.parse_args()
    if a.target != "real":
        raise SystemExit("bench_real_tasks.py only runs on the real desktop (--target real). "
                         "The mock end-to-end benchmark is bench_e2e.py.")

    tasks = json.loads(Path(a.tasks_file).read_text(encoding="utf-8")) if a.tasks_file else BUILTIN
    tasks = [t for t in tasks if not a.only or a.only in t["name"]]
    if a.list or not tasks:
        for t in tasks:
            kind = "auto-check" if "expect_files" in t else "manual y/N" if "manual" in t else "no check"
            print(f"{t['name']:28} [{kind}]  {t['goal'][:90]}")
        raise SystemExit(0 if tasks else "no task matches --only")

    from cuaboss.models import from_env
    router = from_env()
    if router is None:
        raise SystemExit("Set CUABOSS_REASONING_MODEL and/or CUABOSS_FAST_MODEL "
                         "(e.g. anthropic:claude-sonnet-4-5, openai:gpt-4.1, ollama:qwen2.5vl).")

    total = len(tasks) * a.runs
    print(f"{total} attempt(s) on the real desktop. Hands off the keyboard and mouse; mouse to a screen corner aborts.")
    for s in range(a.countdown, 0, -1):
        print(f"  starting in {s}...", end="\r", flush=True)
        time.sleep(1)
    print(" " * 30)

    out, ok_all, n_verified = {}, 0, 0
    print(f"{'task':28} {'run':>3}  {'status':9} {'check':6} {'time s':>7} {'acts':>5} {'fail':>4} {'replan':>6}  detail")
    for t in tasks:
        attempts = []
        for i in range(a.runs):
            folder = Path(tempfile.mkdtemp(prefix="cuaboss_bench_"))
            try:
                r = run_one(t, folder, router, a)
            finally:
                if not a.keep_files:
                    shutil.rmtree(folder, ignore_errors=True)
            attempts.append(r)
            chk = "n/a" if not r["verified"] else "ok" if r["check_ok"] else "FAIL"
            print(f"{t['name']:28} {i + 1:>3}  {r['status']:9} {chk:6} {r['elapsed_s']:>7.1f} {r.get('actions', 0):>5} "
                  f"{r.get('failures', 0):>4} {r.get('replans', 0):>6}  {r['check_detail'][:60]}", flush=True)
            time.sleep(2)  # let the previous app window finish closing
        ver = [x for x in attempts if x["verified"]]
        done = sum(x["completed"] for x in ver)
        ok_all += done
        n_verified += len(ver)
        el = [x["elapsed_s"] for x in attempts if x["completed"]]
        out[t["name"]] = dict(rate(done, len(ver)) if ver else {"ok": 0, "n": 0, "rate": None, "ci95": None},
                              unverified=len(attempts) - len(ver),
                              elapsed_s_completed=latency_stats(el) if el else None, attempts=attempts)

    print(f"\ncompleted {ok_all}/{n_verified} verified attempts" + (f" ({100 * ok_all / n_verified:.1f}%)" if n_verified else ""))
    print("note: with this few attempts the confidence interval is wide; read the rate as a smoke test, not a benchmark.")
    record("e2e", "real", {"runs_per_task": a.runs, "only": a.only, "timeout_s": a.timeout, "max_actions": a.max_actions,
                           "reasoning_model": __import__("os").environ.get("CUABOSS_REASONING_MODEL"),
                           "fast_model": __import__("os").environ.get("CUABOSS_FAST_MODEL")},
           {"scenarios": out, "overall": rate(ok_all, n_verified)}, a.note, not a.no_record)


if __name__ == "__main__":
    main()
