from cuaboss.memory import TaskStore


def test_hierarchy_order_and_rollup():
    s = TaskStore()
    t = s.create_task("g")
    s.add_plan(t, [{"title": "A", "children": [{"title": "A1"}, {"title": "A2"}]}, {"title": "B"}])
    seen = []
    while True:
        m = s.next_milestone(t)
        if not m:
            break
        seen.append(m["title"])
        s.set_milestone(m["id"], "done")
    assert seen == ["A1", "A2", "B"]
    parents = {m["title"]: m["status"] for m in s.milestones(t)}
    assert parents["A"] == "done"


def test_history_checkpoint_and_resume(tmp_path):
    path = str(tmp_path / "t.db")
    s = TaskStore(path)
    t = s.create_task("g")
    ids = s.add_plan(t, [{"title": "one", "steps": [{"tool": "click"}]}, {"title": "two"}])
    s.record_action(t, "click", {"x": 1}, True, "ok", 12.5, ids[0])
    s.set_milestone(ids[0], "done")
    s.checkpoint(t, "m1", {"n": 1})
    s.set_milestone(ids[1], "active")
    s.close()
    s2 = TaskStore(path)  # "restart"
    assert s2.recover() == [t]
    st = s2.resume_state(t)
    assert st["task"]["status"] == "interrupted" and st["next"]["title"] == "two"
    assert st["next"]["status"] == "pending"  # active milestones rewind
    assert st["checkpoint"] == {"n": 1} and st["recent_actions"][0]["args"] == {"x": 1}
    assert s2.checkpoint_named(t, "m1")["state"] == {"n": 1}


def test_replace_pending_keeps_finished_work():
    s = TaskStore()
    t = s.create_task("g")
    a, b = s.add_plan(t, [{"title": "done one"}, {"title": "bad"}])
    s.set_milestone(a, "done")
    s.set_milestone(b, "failed")
    s.replace_pending(t, [{"title": "new1"}, {"title": "new2"}])
    assert [m["title"] for m in s.milestones(t)] == ["done one", "new1", "new2"]
    assert s.progress(t) == {"done": 1, "pending": 2}


def test_replanning_preserves_completed_children():
    s = TaskStore()
    t = s.create_task("g")
    s.add_plan(t, [{"title": "parent", "children": [{"title": "finished"}, {"title": "unfinished"}]}])
    child = s.next_milestone(t)
    s.set_milestone(child["id"], "done")
    s.replace_pending(t, [{"title": "replacement"}])
    assert [m["title"] for m in s.tree(t)] == ["finished", "replacement"]
    assert s.next_milestone(t)["title"] == "replacement"


def test_recover_one_task_does_not_interrupt_another():
    s = TaskStore()
    first, second = s.create_task("first"), s.create_task("second")
    s.recover(first)
    assert s.get_task(first)["status"] == "interrupted"
    assert s.get_task(second)["status"] == "running"


def test_resolving_uncertain_completed_action_advances_cursor(tmp_path):
    path = str(tmp_path / "durable.db")
    s = TaskStore(path)
    t = s.create_task("g")
    mid = s.add_milestone(t, "m")
    s.begin_action(t, mid, "click", {"x": 1}, 2)
    s.close()
    s = TaskStore(path)
    assert s.pending_action(t)["step_index"] == 2
    s.resolve_action(t, "completed")
    assert s.pending_action(t) is None
    assert s.checkpoint_named(t, f"step:{mid}")["state"] == {"i": 3}
    assert s.action_count(t) == 1


def test_worker_drains_queued_task_and_holds_exclusive_lock(tmp_path):
    from cuaboss.agent import Config, Runtime
    from cuaboss.mock import MockDesktop
    from cuaboss.worker import desktop_lock, work
    import pytest
    path = str(tmp_path / "queue.db")
    s = TaskStore(path)
    tid = s.create_task("g", status="queued")
    s.add_plan(tid, [{"title": "one", "steps": [{"tool": "type", "args": {"text": "ok"}}]}])
    with desktop_lock(path):
        with pytest.raises(RuntimeError):
            with desktop_lock(path):
                pass
        results = work(Runtime(MockDesktop(), store=s, config=Config(verify_final=False)), once=True)
    assert results[0].status == "done"
    assert s.next_queued() is None


def test_saved_context_persists_and_can_be_forgotten(tmp_path):
    path = str(tmp_path / "context.db")
    s = TaskStore(path)
    first = s.remember("Project atlas uses the blue folder")
    s.remember("Email drafts need a subject")
    s.close()
    s = TaskStore(path)
    assert [x["id"] for x in s.recall("Open atlas project")] == [first]
    assert s.forget(first)
    assert s.recall("atlas") == []


def test_result_and_fixed_step_progress_are_committed_together(tmp_path):
    path = str(tmp_path / "action.db")
    s = TaskStore(path)
    t = s.create_task("g")
    mid = s.add_milestone(t, "m")
    intent = s.begin_action(t, mid, "click", {}, 0)
    s.finish_action(intent, True, "ok", 3, 1)
    s.close()
    s = TaskStore(path)
    assert s.pending_action(t) is None
    assert s.action_count(t) == 1
    assert s.checkpoint_named(t, f"step:{mid}")["state"]["i"] == 1
