"""SQLite-backed persistent task state: tasks, hierarchical milestones, checkpoints, execution history.

Everything the agent loop needs to survive a crash lives here. On startup, `recover()` marks tasks that
were running when the process died as `interrupted`; `resume_state()` then returns the last checkpoint and
the next pending milestone so the loop continues instead of restarting.
"""
from __future__ import annotations

import json
import sqlite3
import threading
import time
import uuid
from typing import Any, Dict, List, Optional

SCHEMA = """
CREATE TABLE IF NOT EXISTS tasks(
  id TEXT PRIMARY KEY, goal TEXT NOT NULL, status TEXT NOT NULL, created REAL, updated REAL,
  summary TEXT DEFAULT '', meta TEXT DEFAULT '{}');
CREATE TABLE IF NOT EXISTS milestones(
  id INTEGER PRIMARY KEY AUTOINCREMENT, task_id TEXT NOT NULL, parent_id INTEGER, ord INTEGER NOT NULL,
  title TEXT NOT NULL, criteria TEXT DEFAULT '', steps TEXT DEFAULT '[]', status TEXT NOT NULL DEFAULT 'pending',
  attempts INTEGER DEFAULT 0, result TEXT DEFAULT '', updated REAL);
CREATE TABLE IF NOT EXISTS actions(
  id INTEGER PRIMARY KEY AUTOINCREMENT, task_id TEXT NOT NULL, milestone_id INTEGER, seq INTEGER,
  tool TEXT, args TEXT, ok INTEGER, result TEXT, latency_ms REAL, attempt INTEGER DEFAULT 1, ts REAL);
CREATE TABLE IF NOT EXISTS checkpoints(
  id INTEGER PRIMARY KEY AUTOINCREMENT, task_id TEXT NOT NULL, name TEXT, state TEXT, ts REAL);
CREATE INDEX IF NOT EXISTS ix_ms ON milestones(task_id, parent_id, ord);
CREATE INDEX IF NOT EXISTS ix_act ON actions(task_id, id);
"""

TERMINAL = ("done", "failed", "cancelled")


class TaskStore:
    def __init__(self, path: str = ":memory:"):
        self.path = path
        self._lock = threading.RLock()
        self.db = sqlite3.connect(path, check_same_thread=False)
        self.db.row_factory = sqlite3.Row
        with self._lock:
            if path != ":memory:":
                self.db.execute("PRAGMA journal_mode=WAL")
                self.db.execute("PRAGMA synchronous=NORMAL")
            self.db.executescript(SCHEMA)
            self.db.commit()

    def _x(self, sql, args=()):
        with self._lock:
            cur = self.db.execute(sql, args)
            self.db.commit()
            return cur

    def _q(self, sql, args=()):
        with self._lock:
            return [dict(r) for r in self.db.execute(sql, args).fetchall()]

    # tasks
    def create_task(self, goal: str, meta: Optional[dict] = None) -> str:
        tid = uuid.uuid4().hex[:12]
        now = time.time()
        self._x("INSERT INTO tasks(id,goal,status,created,updated,meta) VALUES(?,?,?,?,?,?)",
                (tid, goal, "running", now, now, json.dumps(meta or {})))
        return tid

    def get_task(self, tid: str) -> Optional[dict]:
        r = self._q("SELECT * FROM tasks WHERE id=?", (tid,))
        return r[0] if r else None

    def set_task_status(self, tid: str, status: str, summary: str = ""):
        self._x("UPDATE tasks SET status=?, summary=COALESCE(NULLIF(?,''),summary), updated=? WHERE id=?",
                (status, summary, time.time(), tid))

    def recover(self) -> List[str]:
        """Call on startup: tasks left `running` by a crashed process become `interrupted`."""
        ids = [r["id"] for r in self._q("SELECT id FROM tasks WHERE status='running'")]
        for i in ids:
            self.set_task_status(i, "interrupted")
            self._x("UPDATE milestones SET status='pending' WHERE task_id=? AND status='active'", (i,))
        return ids

    def list_tasks(self, status: Optional[str] = None) -> List[dict]:
        if status:
            return self._q("SELECT * FROM tasks WHERE status=? ORDER BY created", (status,))
        return self._q("SELECT * FROM tasks ORDER BY created")

    # milestones (tree)
    def add_milestone(self, tid: str, title: str, criteria: str = "", steps: Optional[list] = None,
                      parent_id: Optional[int] = None) -> int:
        n = self._q("SELECT COUNT(*) c FROM milestones WHERE task_id=? AND parent_id IS ?", (tid, parent_id))[0]["c"]
        cur = self._x("INSERT INTO milestones(task_id,parent_id,ord,title,criteria,steps,updated) VALUES(?,?,?,?,?,?,?)",
                      (tid, parent_id, n, title, criteria, json.dumps(steps or []), time.time()))
        return cur.lastrowid

    def add_plan(self, tid: str, plan: List[dict], parent_id: Optional[int] = None) -> List[int]:
        """plan: [{title, criteria, steps, children:[...]}]"""
        ids = []
        for m in plan:
            mid = self.add_milestone(tid, m["title"], m.get("criteria", ""), m.get("steps"), parent_id)
            ids.append(mid)
            if m.get("children"):
                self.add_plan(tid, m["children"], mid)
        return ids

    def replace_pending(self, tid: str, plan: List[dict]):
        """Dynamic replanning: drop everything not yet finished and append the new plan."""
        self._x("DELETE FROM milestones WHERE task_id=? AND status IN ('pending','active','failed')", (tid,))
        self.add_plan(tid, plan)

    def milestones(self, tid: str) -> List[dict]:
        rows = self._q("SELECT * FROM milestones WHERE task_id=? ORDER BY id", (tid,))
        for r in rows:
            r["steps"] = json.loads(r["steps"] or "[]")
        return rows

    def tree(self, tid: str) -> List[dict]:
        rows = self.milestones(tid)
        by: Dict[Any, list] = {}
        for r in rows:
            by.setdefault(r["parent_id"], []).append(r)

        def build(pid):
            out = []
            for r in sorted(by.get(pid, []), key=lambda r: r["ord"]):
                r = dict(r)
                r["children"] = build(r["id"])
                out.append(r)
            return out
        return build(None)

    def next_milestone(self, tid: str) -> Optional[dict]:
        """First pending *leaf* in depth-first order. A parent completes when all its children are done."""
        def walk(nodes):
            for n in nodes:
                if n["status"] in ("done", "skipped"):
                    continue
                if n["children"]:
                    r = walk(n["children"])
                    if r:
                        return r
                    continue
                return n
            return None
        return walk(self.tree(tid))

    def set_milestone(self, mid: int, status: str, result: str = "", attempts: Optional[int] = None):
        self._x("UPDATE milestones SET status=?, result=COALESCE(NULLIF(?,''),result), updated=?, "
                "attempts=COALESCE(?,attempts) WHERE id=?", (status, result, time.time(), attempts, mid))
        row = self._q("SELECT task_id,parent_id FROM milestones WHERE id=?", (mid,))[0]
        pid = row["parent_id"]
        while pid is not None and status == "done":  # roll completion up the tree
            kids = self._q("SELECT status FROM milestones WHERE parent_id=?", (pid,))
            if all(k["status"] in ("done", "skipped") for k in kids):
                self._x("UPDATE milestones SET status='done', updated=? WHERE id=?", (time.time(), pid))
                pid = self._q("SELECT parent_id FROM milestones WHERE id=?", (pid,))[0]["parent_id"]
            else:
                break

    def progress(self, tid: str) -> dict:
        rows = self._q("SELECT status, COUNT(*) c FROM milestones WHERE task_id=? GROUP BY status", (tid,))
        return {r["status"]: r["c"] for r in rows}

    # history
    def record_action(self, tid: str, tool: str, args: dict, ok: bool, result: str, latency_ms: float,
                      milestone_id: Optional[int] = None, attempt: int = 1) -> int:
        n = self._q("SELECT COUNT(*) c FROM actions WHERE task_id=?", (tid,))[0]["c"]
        cur = self._x("INSERT INTO actions(task_id,milestone_id,seq,tool,args,ok,result,latency_ms,attempt,ts) "
                      "VALUES(?,?,?,?,?,?,?,?,?,?)",
                      (tid, milestone_id, n + 1, tool, json.dumps(args, default=str), int(ok), result[:2000],
                       latency_ms, attempt, time.time()))
        return cur.lastrowid

    def history(self, tid: str, limit: int = 20) -> List[dict]:
        rows = self._q("SELECT * FROM actions WHERE task_id=? ORDER BY id DESC LIMIT ?", (tid, limit))
        for r in rows:
            r["args"] = json.loads(r["args"])
        return list(reversed(rows))

    def action_count(self, tid: str) -> int:
        return self._q("SELECT COUNT(*) c FROM actions WHERE task_id=?", (tid,))[0]["c"]

    # checkpoints
    def checkpoint(self, tid: str, name: str, state: dict) -> int:
        return self._x("INSERT INTO checkpoints(task_id,name,state,ts) VALUES(?,?,?,?)",
                       (tid, name, json.dumps(state, default=str), time.time())).lastrowid

    def latest_checkpoint(self, tid: str) -> Optional[dict]:
        r = self._q("SELECT * FROM checkpoints WHERE task_id=? ORDER BY id DESC LIMIT 1", (tid,))
        if not r:
            return None
        r[0]["state"] = json.loads(r[0]["state"])
        return r[0]

    def checkpoint_named(self, tid: str, name: str) -> Optional[dict]:
        r = self._q("SELECT * FROM checkpoints WHERE task_id=? AND name=? ORDER BY id DESC LIMIT 1", (tid, name))
        if not r:
            return None
        r[0]["state"] = json.loads(r[0]["state"])
        return r[0]

    def resume_state(self, tid: str) -> dict:
        t = self.get_task(tid)
        if not t:
            raise KeyError(tid)
        cp = self.latest_checkpoint(tid)
        return {"task": t, "checkpoint": cp["state"] if cp else {}, "next": self.next_milestone(tid),
                "progress": self.progress(tid), "recent_actions": self.history(tid, 10)}

    def close(self):
        with self._lock:
            self.db.close()
