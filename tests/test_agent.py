import json
import threading
import time

import pytest

from cuaboss.agent import Config, Runtime
from cuaboss.bench import Crash, ScriptedModel, goal_for, make_runtime, run_runtime
from cuaboss.memory import TaskStore
from cuaboss.metrics import Metrics
from cuaboss.mock import MockDesktop
from cuaboss.models import CallableModel, ModelRouter
from cuaboss.reliability import ApprovalGate, CancelToken

FAST = dict(render_delay=0.02)


def notes(n):
    return [f"N{i}" for i in range(1, n + 1)]


def test_clean_run_uses_few_llm_calls():
    r = run_runtime(4, FAST, verify_milestones=False)
    assert r["ok"] and r["failures"] == 0
    assert r["llm_calls"] == 2  # one plan + one final verification for 20 actions


def test_dropped_clicks_are_retried_and_counted():
    r = run_runtime(5, dict(FAST, flake_rate=0.2, seed=3), verify_milestones=False)
    assert r["ok"] and r["desktop"].dropped > 0 and r["recoveries"] >= 1


def test_blocking_dialog_is_diagnosed_and_dismissed():
    r = run_runtime(4, FAST, modal_at=6)
    assert r["ok"] and r["failures"] >= 1 and r["recoveries"] >= 1
    assert not r["desktop"].modal


def test_long_horizon_hundreds_of_actions():
    r = run_runtime(60, FAST, verify_milestones=False)
    assert r["ok"] and r["actions"] >= 300


def test_restart_resumes_mid_task_without_redoing_work(tmp_path):
    path = str(tmp_path / "tasks.db")
    d = MockDesktop(**FAST)
    real, n = d.click, {"n": 0}

    def crashy(*a, **k):
        n["n"] += 1
        if n["n"] == 11:
            raise Crash()
        return real(*a, **k)
    d.click = crashy
    rt, _ = make_runtime(d, store=TaskStore(path))
    with pytest.raises(Crash):
        rt.run(goal_for(5))
    d.click = real
    tid = rt.store.list_tasks()[0]["id"]
    assert rt.store.get_task(tid)["status"] == "running"  # died without finalising
    done_before = len([m for m in rt.store.milestones(tid) if m["status"] == "done"])
    rt2, model2 = make_runtime(d, store=TaskStore(path))
    blocked = rt2.run("", task_id=tid)
    assert blocked.status == "blocked" and "uncertain action" in blocked.summary
    rt2.store.resolve_action(tid, "retry")  # this test knows the injected crash happened before the click
    res = rt2.run("", task_id=tid)
    assert res.status == "done" and d.notes == notes(5)  # no duplicates, nothing skipped
    assert "plan" not in model2.calls  # resumed the stored plan instead of replanning
    assert done_before >= 2


def test_crash_after_action_requires_resolution_before_continuing(tmp_path):
    path = str(tmp_path / "tasks.db")
    d = MockDesktop()
    click = d.click
    def crash_after_click(*args, **kwargs):
        click(*args, **kwargs)
        raise Crash()
    d.click = crash_after_click
    rt = Runtime(d, store=TaskStore(path), config=Config(verify_final=False))
    with pytest.raises(Crash):
        rt.run("open editor", plan=[{"title": "open", "steps": [{"tool": "click", "args": {"x": 30, "y": 30}}]}])
    tid = rt.store.list_tasks()[0]["id"]
    d.click = click
    rt2 = Runtime(d, store=TaskStore(path), config=Config(verify_final=False))
    assert rt2.run("", task_id=tid).status == "blocked"
    assert len(d.log) == 1 and d.scene == "editor"
    rt2.store.resolve_action(tid, "completed")
    assert rt2.run("", task_id=tid).status == "done"
    assert len(d.log) == 1


def test_cancellation_stops_the_run_and_marks_task():
    d = MockDesktop(**FAST)
    rt, _ = make_runtime(d)
    tok = CancelToken()
    threading.Timer(0.3, tok.cancel, ["stop please"]).start()
    res = rt.run(goal_for(30), cancel=tok)
    assert res.status == "cancelled" and "stop please" in res.summary
    assert len(d.notes) < 30
    assert rt.store.get_task(res.task_id)["status"] == "cancelled"


def test_sensitive_action_without_approval_blocks_the_task():
    d = MockDesktop(**FAST)
    rt, _ = make_runtime(d)
    rt.gate = d.guard = ApprovalGate()  # fail closed
    plan = [{"title": "delete everything", "criteria": "", "steps": [
        {"tool": "type", "args": {"text": "my password is hunter2"}}]}]
    res = rt.run("danger", plan=plan)
    assert res.status == "blocked" and "approval" in res.summary


def test_approval_granted_lets_it_through():
    d = MockDesktop(**FAST)
    rt, _ = make_runtime(d)
    asked = []
    d.guard = ApprovalGate(lambda req: asked.append(req.reason) or True)
    plan = [{"title": "new", "steps": [{"tool": "type", "args": {"text": "my password"}}]}]
    res = rt.run("typing", plan=plan)
    assert res.status == "done" and asked


def test_bad_plan_triggers_replan():
    d = MockDesktop(**FAST)
    rt, model = make_runtime(d, config=Config(max_milestone_attempts=2, verify_milestones=False))
    bad = [{"title": "Create note N1", "criteria": "x", "steps": [
        {"tool": "click_element", "args": {"query": "Frobnicate"}}]}]
    res = rt.run(goal_for(2), plan=bad)
    assert res.status == "done" and res.replans == 1 and d.notes == notes(2)
    assert model.calls.count("plan") == 1  # the replan; the first plan was injected


def test_unknown_tool_is_rejected_not_executed():
    d = MockDesktop(**FAST)
    rt, _ = make_runtime(d, config=Config(max_milestone_attempts=1, max_replans=0))
    res = rt.run(goal_for(1), plan=[{"title": "t", "steps": [{"tool": "format_disk", "args": {}}]}])
    assert res.status == "failed"
    assert d.log == []


def test_final_verifier_catches_false_success_and_replans():
    d = MockDesktop(**FAST)
    model = ScriptedModel()
    d.perceiver = None
    rt, model = make_runtime(d)
    # a plan whose steps all "pass" but only creates one of two notes
    short = ScriptedModel._plan(model, "GOAL: create notes: N1")["milestones"]
    res = rt.run(goal_for(2), plan=short)
    assert res.status == "done" and d.notes == notes(2) and res.replans == 1


def test_action_budget_is_enforced():
    d = MockDesktop(**FAST)
    rt, _ = make_runtime(d, config=Config(max_actions=7, verify_milestones=False))
    res = rt.run(goal_for(5))
    assert res.status == "failed" and "budget" in res.summary
    assert res.actions == 7


def test_action_budget_is_enforced_inside_a_single_batch():
    d = MockDesktop(**FAST)
    rt = Runtime(d, config=Config(max_actions=2, verify_final=False))
    plan = [{"title": "many", "steps": [{"tool": "type", "args": {"text": "a"}} for _ in range(5)]}]
    res = rt.run("type", plan=plan)
    assert res.status == "failed" and res.actions == 2


def test_fixed_steps_need_no_model_at_all():
    d = MockDesktop(**FAST)
    plan = ScriptedModel()._plan("GOAL: create notes: N1")["milestones"]
    rt = Runtime(d, router=None, config=Config(verify_milestones=False, verify_final=False))
    from cuaboss.mock import MockA11y
    from cuaboss.perception import Perceiver
    rt.perceiver = d.perceiver = Perceiver(d, [MockA11y(d)], ttl=0)
    res = rt.run("one note", plan=plan)
    assert res.status == "done" and d.notes == ["N1"] and res.llm_calls == {}


def test_model_driven_milestone_batches_actions():
    d = MockDesktop(**FAST)
    rt, _ = make_runtime(d)
    scripted = iter([
        {"actions": [{"tool": "click_element", "args": {"query": "New note"}},
                     {"tool": "type_into", "args": {"query": "Title", "text": "N1"}},
                     {"tool": "click_element", "args": {"query": "Save"}}], "done": False},
        {"actions": [{"tool": "click_element", "args": {"query": "Back"}}], "done": True},
    ])
    inner = ScriptedModel()
    calls = []

    def fn(system, user, image_b64=None, max_tokens=0):
        if "operate a desktop" in system:
            calls.append(1)
            return json.dumps(next(scripted))
        return inner(system, user, image_b64, max_tokens)
    rt.router = ModelRouter(reasoning=CallableModel(fn), fast=CallableModel(fn), metrics=Metrics())
    res = rt.run(goal_for(1), plan=[{"title": "make note", "criteria": "text '1 notes' visible"}])
    assert res.status == "done" and d.notes == ["N1"] and len(calls) == 2  # 4 actions, 2 model calls
