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
