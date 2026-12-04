import threading
import time

import pytest

from cuaboss.reliability import (ActionTimeout, ApprovalDenied, ApprovalGate, ApprovalPolicy, Cancelled, CancelToken,
                                 Postcondition, RetryPolicy, check_postcondition, run_with_timeout)


def test_timeout_releases_caller():
    t0 = time.monotonic()
    with pytest.raises(ActionTimeout):
        run_with_timeout(lambda: time.sleep(5), 0.2)
    assert time.monotonic() - t0 < 1


def test_run_with_timeout_propagates_errors_and_values():
    assert run_with_timeout(lambda: 7, 1) == 7
    with pytest.raises(ZeroDivisionError):
        run_with_timeout(lambda: 1 / 0, 1)


def test_cancel_interrupts_running_call():
    tok = CancelToken()
    threading.Timer(0.1, tok.cancel, ["user stop"]).start()
    with pytest.raises(Cancelled, match="user stop"):
        run_with_timeout(lambda: time.sleep(5), 5, tok)
    with pytest.raises(Cancelled):
        tok.sleep(1)


def test_retry_backoff_is_bounded():
    p = RetryPolicy(base_delay=0.1, factor=2, max_delay=0.3)
    assert [round(p.delay(i), 2) for i in (1, 2, 3, 4)] == [0.1, 0.2, 0.3, 0.3]


def test_approval_policy_and_gate_fail_closed():
    pol = ApprovalPolicy()
    assert pol.assess("type", {"text": "hello"}) is None
    assert pol.assess("type", {"text": "my password is x"}) is not None
    assert pol.assess("click_element", {"query": "Delete account"}) is not None
    assert pol.assess("key", {"combo": "ctrl+shift+delete"}) is not None
    assert pol.assess("scroll", {"amount": 3}) is None
    gate = ApprovalGate()  # no approver -> deny
    with pytest.raises(ApprovalDenied):
        gate.check("click_element", {"query": "Pay now"})
    ok = ApprovalGate(lambda r: True)
    ok.check("click_element", {"query": "Pay now"})
    assert ok.log[0]["approved"] is True
    ApprovalGate(None, ApprovalPolicy(allow_all=True)).check("click_element", {"query": "Pay now"})
    custom = ApprovalGate(lambda r: False, ApprovalPolicy(extra_patterns=[r"launch codes"]))
    with pytest.raises(ApprovalDenied):
        custom.check("type", {"text": "the launch codes"})


def test_postconditions(desk):
    p = desk.perceiver
    assert check_postcondition(Postcondition("element_visible", "New note", 0.5), desk, p)
    assert not check_postcondition(Postcondition("element_visible", "Save", 0.2), desk, p)
    assert check_postcondition(Postcondition("element_gone", "Save", 0.5), desk, p)
    assert check_postcondition(Postcondition("text_visible", "0 notes", 0.5), desk, p)
    before = desk.frame_signature()
    assert not check_postcondition(Postcondition("screen_changed", "", 0.2), desk, p, before)
    desk.click(70, 35)
    assert check_postcondition(Postcondition("screen_changed", "", 1.0), desk, p, before)
    assert check_postcondition(Postcondition("custom", fn=lambda: True), desk, p)
    d = Postcondition.from_dict({"type": "text_visible", "text": "hi"})
    assert d.query == "hi"
