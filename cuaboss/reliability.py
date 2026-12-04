"""Reliability primitives: cancellation, timeouts, bounded retries, approval gate, postconditions."""
from __future__ import annotations

import re
import threading
import time
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, List, Optional


class Cancelled(Exception):
    pass


class ActionTimeout(Exception):
    pass


class ApprovalDenied(Exception):
    pass


class CancelToken:
    def __init__(self):
        self._ev = threading.Event()
        self.reason = ""

    def cancel(self, reason: str = "cancelled"):
        self.reason = reason
        self._ev.set()

    @property
    def cancelled(self) -> bool:
        return self._ev.is_set()

    def check(self):
        if self._ev.is_set():
            raise Cancelled(self.reason or "cancelled")

    def sleep(self, seconds: float):
        """Interruptible sleep."""
        if self._ev.wait(seconds):
            raise Cancelled(self.reason or "cancelled")


def run_with_timeout(fn: Callable[[], Any], timeout: float, token: Optional[CancelToken] = None):
    """Run fn in a worker thread. A hung desktop call cannot be killed, but the caller is released
    and the late result is discarded."""
    box: Dict[str, Any] = {}
    done = threading.Event()

    def work():
        try:
            box["value"] = fn()
        except BaseException as e:  # noqa: BLE001 - re-raised in the caller
            box["error"] = e
        finally:
            done.set()

    threading.Thread(target=work, daemon=True).start()
    end = time.monotonic() + timeout
    while not done.wait(0.05):
        if token is not None:
            token.check()
        if time.monotonic() >= end:
            raise ActionTimeout(f"timed out after {timeout:.1f}s")
    if "error" in box:
        raise box["error"]
    return box.get("value")


@dataclass
class RetryPolicy:
    max_attempts: int = 3
    base_delay: float = 0.2
    factor: float = 2.0
    max_delay: float = 2.0

    def delay(self, attempt: int) -> float:
        return min(self.max_delay, self.base_delay * (self.factor ** max(0, attempt - 1)))


# --- approval ---------------------------------------------------------------------------------

SENSITIVE_WORDS = re.compile(
    r"\b(pay|payment|purchase|buy now|place order|checkout|transfer|wire|send money|delete|remove|erase|"
    r"format|uninstall|sign out|log ?out|password|passcode|credit card|cvv|ssn|submit|confirm|send|"
    r"publish|post|sudo|rm -rf|drop table|empty trash|factory reset)\b", re.I)

SENSITIVE_KEYS = {"delete", "ctrl+shift+delete", "command+delete", "ctrl+alt+delete"}


@dataclass
class ApprovalRequest:
    tool: str
    args: dict
    reason: str
    target: str = ""


@dataclass
class ApprovalPolicy:
    extra_patterns: List[str] = field(default_factory=list)
    allow_all: bool = False

    def assess(self, tool: str, args: dict, target_name: str = "") -> Optional[ApprovalRequest]:
        """Return an ApprovalRequest if this action looks sensitive, else None."""
        if self.allow_all:
            return None
        text = ""
        if tool == "type":
            text = str(args.get("text", ""))
        elif tool in ("click", "click_element", "type_into"):
            text = " ".join(filter(None, [target_name, str(args.get("query", ""))]))
        elif tool == "key":
            combo = str(args.get("combo", "")).lower().replace(" ", "")
            if combo in SENSITIVE_KEYS:
                return ApprovalRequest(tool, args, f"destructive key combo {combo}", target_name)
            return None
        else:
            return None
        pats = [SENSITIVE_WORDS] + [re.compile(p, re.I) for p in self.extra_patterns]
        for p in pats:
            m = p.search(text)
            if m:
                return ApprovalRequest(tool, args, f"matches sensitive term '{m.group(0)}'", target_name)
        return None


class ApprovalGate:
    """Fail-closed: if a sensitive action has no approver, it is denied."""

    def __init__(self, approver: Optional[Callable[[ApprovalRequest], bool]] = None,
                 policy: Optional[ApprovalPolicy] = None):
        self.approver = approver
        self.policy = policy or ApprovalPolicy()
        self.log: List[dict] = []

    def check(self, tool: str, args: dict, target_name: str = ""):
        req = self.policy.assess(tool, args, target_name)
        if req is None:
            return
        ok = bool(self.approver(req)) if self.approver else False
        self.log.append({"tool": tool, "reason": req.reason, "approved": ok, "ts": time.time()})
        if not ok:
            raise ApprovalDenied(f"approval required and not granted: {req.reason}")


def terminal_approver(req: ApprovalRequest) -> bool:
    """Interactive approver for the host machine's terminal."""
    try:
        ans = input(f"\n[cuaboss] APPROVE {req.tool} {req.args} ({req.reason})? [y/N] ")
    except EOFError:
        return False
    return ans.strip().lower() in ("y", "yes")


# --- postconditions -----------------------------------------------------------------------------

@dataclass
class Postcondition:
    """kind: element_visible | element_gone | text_visible | screen_changed | screen_stable | custom"""
    kind: str
    query: str = ""
    timeout: float = 2.0
    fn: Optional[Callable[[], bool]] = None

    @classmethod
    def from_dict(cls, d: dict) -> "Postcondition":
        return cls(kind=d["type"], query=d.get("query", d.get("text", "")), timeout=float(d.get("timeout", 2.0)))

    def to_dict(self) -> dict:
        return {"type": self.kind, "query": self.query, "timeout": self.timeout}


def check_postcondition(post: Postcondition, desktop, perceiver, before_sig=None,
                        token: Optional[CancelToken] = None, interval: float = 0.1) -> bool:
    """Poll until the condition holds or its timeout expires (adaptive: returns as soon as true)."""
    end = time.monotonic() + post.timeout
    delay = interval
    while True:
        if token is not None:
            token.check()
        try:
            ok = _eval(post, desktop, perceiver, before_sig)
        except Cancelled:
            raise
        except Exception:
            ok = False
        if ok:
            return True
        if time.monotonic() >= end:
            return False
        time.sleep(delay)
        delay = min(delay * 1.5, 0.4)


def _eval(post: Postcondition, desktop, perceiver, before_sig) -> bool:
    k = post.kind
    if k == "custom":
        return bool(post.fn and post.fn())
    if k == "screen_changed":
        return before_sig is not None and desktop.frame_diff(before_sig, desktop.frame_signature()) > 0.5
    if k == "screen_stable":
        a = desktop.frame_signature()
        time.sleep(0.05)
        return desktop.frame_diff(a, desktop.frame_signature()) < 0.5
    if perceiver is None:
        return False
    if k == "element_visible":
        return bool(perceiver.find(post.query, limit=1, refresh=True))
    if k == "element_gone":
        return not perceiver.find(post.query, limit=1, refresh=True, min_score=0.8)
    if k == "text_visible":
        return perceiver.text_visible(post.query, refresh=True)
    raise ValueError(f"unknown postcondition {k}")
