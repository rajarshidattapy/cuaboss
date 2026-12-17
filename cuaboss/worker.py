"""Single-desktop worker and cross-process exclusion for the local SQLite queue."""
from contextlib import contextmanager
from contextlib import nullcontext
from pathlib import Path
import time


@contextmanager
def desktop_lock(db_path):
    """Hold an OS lock for the lifetime of a local desktop run.

    All cooperating CLI workers using the same database must hold this lock. It is
    released by the OS on process exit; it is not a distributed lease.
    """
    path = Path(str(db_path) + ".desktop.lock")
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "a+b") as f:
        f.seek(0, 2)
        if f.tell() == 0:
            f.write(b"0")
            f.flush()
        f.seek(0)
        if __import__("os").name == "nt":
            import msvcrt
            try:
                msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1)
            except OSError as e:
                raise RuntimeError("desktop is already in use by another worker") from e
        else:
            import fcntl
            try:
                fcntl.flock(f.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            except OSError as e:
                raise RuntimeError("desktop is already in use by another worker") from e
        try:
            yield
        finally:
            f.seek(0)
            if __import__("os").name == "nt":
                msvcrt.locking(f.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                fcntl.flock(f.fileno(), fcntl.LOCK_UN)


def work(runtime, once=False, poll_interval=2.0, sleep=time.sleep, on_result=None, db_path=None):
    """Drain persisted tasks serially; interrupted action intents block for review."""
    while True:
        result = None
        with desktop_lock(db_path) if db_path else nullcontext():
            task = runtime.store.next_queued()
            if task:
                result = runtime.run("", task_id=task["id"])
                if on_result:
                    on_result(result)
        if once:
            return [result] if result else []
        if not task:
            sleep(poll_interval)
