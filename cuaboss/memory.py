"""SQLite-backed persistent task state: tasks, hierarchical milestones, checkpoints, execution history.

Everything the agent loop needs to survive a crash lives here. On startup, `recover()` marks tasks that
were running when the process died as `interrupted`; `resume_state()` then returns the last checkpoint and
the next pending milestone so the loop continues instead of restarting.
"""
from __future__ import annotations

import json
import re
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
CREATE TABLE IF NOT EXISTS action_intents(
  id INTEGER PRIMARY KEY AUTOINCREMENT, task_id TEXT NOT NULL, milestone_id INTEGER NOT NULL,
  tool TEXT NOT NULL, args TEXT NOT NULL, step_index INTEGER, status TEXT NOT NULL,
  created REAL NOT NULL, updated REAL NOT NULL);
CREATE INDEX IF NOT EXISTS ix_intents ON action_intents(task_id, status);
CREATE TABLE IF NOT EXISTS memories(
  id INTEGER PRIMARY KEY AUTOINCREMENT, content TEXT NOT NULL, created REAL NOT NULL);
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
    def create_task(self, goal: str, meta: Optional[dict] = None, status: str = "running") -> str:
        tid = uuid.uuid4().hex[:12]
        now = time.time()
        self._x("INSERT INTO tasks(id,goal,status,created,updated,meta) VALUES(?,?,?,?,?,?)",
                (tid, goal, status, now, now, json.dumps(meta or {})))
        return tid

    def get_task(self, tid: str) -> Optional[dict]:
        r = self._q("SELECT * FROM tasks WHERE id=?", (tid,))
        return r[0] if r else None

    def set_task_status(self, tid: str, status: str, summary: str = ""):
        self._x("UPDATE tasks SET status=?, summary=COALESCE(NULLIF(?,''),summary), updated=? WHERE id=?",
                (status, summary, time.time(), tid))

    def recover(self, task_id: Optional[str] = None) -> List[str]:
        """Call on startup: tasks left `running` by a crashed process become `interrupted`."""
        ids = [r["id"] for r in self._q("SELECT id FROM tasks WHERE status='running'" +
               (" AND id=?" if task_id else ""), (task_id,) if task_id else ())]
        for i in ids:
            self.set_task_status(i, "interrupted")
            self._x("UPDATE milestones SET status='pending' WHERE task_id=? AND status='active'", (i,))
        return ids

    def list_tasks(self, status: Optional[str] = None) -> List[dict]:
        if status:
            return self._q("SELECT * FROM tasks WHERE status=? ORDER BY created", (status,))
        return self._q("SELECT * FROM tasks ORDER BY created")

    def next_queued(self) -> Optional[dict]:
        rows = self._q("SELECT * FROM tasks WHERE status IN ('queued','running') ORDER BY created LIMIT 1")
        return rows[0] if rows else None

    def remember(self, content: str) -> int:
        if not content.strip():
            raise ValueError("memory cannot be empty")
        return self._x("INSERT INTO memories(content,created) VALUES(?,?)", (content.strip(), time.time())).lastrowid

    def memories(self) -> List[dict]:
        return self._q("SELECT * FROM memories ORDER BY id DESC")

    def forget(self, memory_id: int) -> bool:
        return self._x("DELETE FROM memories WHERE id=?", (memory_id,)).rowcount > 0

    def recall(self, query: str, limit: int = 8) -> List[dict]:
        words = set(re.findall(r"[a-z0-9]{3,}", query.lower()))
        ranked = []
        for row in self.memories():
            score = len(words.intersection(re.findall(r"[a-z0-9]{3,}", row["content"].lower())))
            if score:
                ranked.append((score, row["id"], row))
        ranked.sort(key=lambda x: (x[0], x[1]), reverse=True)
        return [row for _, _, row in ranked[:limit]]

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
        with self._lock, self.db:
            self.db.execute("UPDATE milestones SET parent_id=NULL WHERE task_id=? AND status IN ('done','skipped') "
                            "AND parent_id IN (SELECT id FROM milestones WHERE task_id=? AND status NOT IN ('done','skipped'))", (tid, tid))
            self.db.execute("DELETE FROM milestones WHERE task_id=? AND status NOT IN ('done','skipped')", (tid,))
            self._add_plan_transaction(tid, plan)

    def _add_plan_transaction(self, tid, plan, parent_id=None):
        for m in plan:
            n = self.db.execute("SELECT COUNT(*) FROM milestones WHERE task_id=? AND parent_id IS ?", (tid, parent_id)).fetchone()[0]
            cur = self.db.execute("INSERT INTO milestones(task_id,parent_id,ord,title,criteria,steps,updated) VALUES(?,?,?,?,?,?,?)",
                                  (tid, parent_id, n, m["title"], m.get("criteria", ""), json.dumps(m.get("steps") or []), time.time()))
            self._add_plan_transaction(tid, m.get("children") or [], cur.lastrowid)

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

    def begin_action(self, tid: str, mid: int, tool: str, args: dict, step_index: Optional[int]) -> int:
        now = time.time()
        return self._x("INSERT INTO action_intents(task_id,milestone_id,tool,args,step_index,status,created,updated) "
                       "VALUES(?,?,?,?,?,'started',?,?)",
                       (tid, mid, tool, json.dumps(args, default=str), step_index, now, now)).lastrowid

    def pending_action(self, tid: str) -> Optional[dict]:
        rows = self._q("SELECT * FROM action_intents WHERE task_id=? AND status='started' ORDER BY id LIMIT 1", (tid,))
        if rows:
            rows[0]["args"] = json.loads(rows[0]["args"])
        return rows[0] if rows else None

    def finish_action(self, intent_id: int, ok: bool, result: str, latency_ms: float, attempt: int):
        """Commit the action result and fixed-step cursor together."""
        with self._lock, self.db:
            row = self.db.execute("SELECT * FROM action_intents WHERE id=? AND status='started'", (intent_id,)).fetchone()
            if row is None:
                raise ValueError("action is not pending")
            n = self.db.execute("SELECT COUNT(*) FROM actions WHERE task_id=?", (row["task_id"],)).fetchone()[0]
            self.db.execute("INSERT INTO actions(task_id,milestone_id,seq,tool,args,ok,result,latency_ms,attempt,ts) VALUES(?,?,?,?,?,?,?,?,?,?)",
                            (row["task_id"], row["milestone_id"], n + 1, row["tool"], row["args"], int(ok), result[:2000], latency_ms, attempt, time.time()))
            if ok and row["step_index"] is not None:
                self.db.execute("INSERT INTO checkpoints(task_id,name,state,ts) VALUES(?,?,?,?)",
                                (row["task_id"], f"step:{row['milestone_id']}", json.dumps({"i": row["step_index"] + 1}), time.time()))
            self.db.execute("UPDATE action_intents SET status=?,updated=? WHERE id=?", ("done" if ok else "failed", time.time(), intent_id))

    def resolve_action(self, tid: str, resolution: str):
        """Resolve an uncertain action after inspecting the desktop: retry or completed."""
        if resolution not in ("retry", "completed"):
            raise ValueError("resolution must be 'retry' or 'completed'")
        with self._lock, self.db:
            row = self.db.execute("SELECT * FROM action_intents WHERE task_id=? AND status='started' ORDER BY id LIMIT 1", (tid,)).fetchone()
            if row is None:
                raise ValueError("task has no uncertain action")
            if resolution == "completed" and row["step_index"] is not None:
                self.db.execute("INSERT INTO checkpoints(task_id,name,state,ts) VALUES(?,?,?,?)",
                                (tid, f"step:{row['milestone_id']}", json.dumps({"i": row["step_index"] + 1}), time.time()))
            n = self.db.execute("SELECT COUNT(*) FROM actions WHERE task_id=?", (tid,)).fetchone()[0]
            self.db.execute("INSERT INTO actions(task_id,milestone_id,seq,tool,args,ok,result,latency_ms,attempt,ts) VALUES(?,?,?,?,?,?,?,?,?,?)",
                            (tid, row["milestone_id"], n + 1, row["tool"], row["args"], int(resolution == "completed"),
                             f"manually resolved: {resolution}", 0, 1, time.time()))
            self.db.execute("UPDATE action_intents SET status=?,updated=? WHERE id=?", (resolution, time.time(), row["id"]))
            self.db.execute("UPDATE tasks SET status='queued',updated=? WHERE id=? AND status='blocked'", (time.time(), tid))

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
