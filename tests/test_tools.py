import json

import pytest

from cuaboss import tools as T
from cuaboss.reliability import ApprovalDenied, ApprovalGate


def test_original_tools_unchanged_and_return_screenshot(desk):
    text, png = T.call(desk, "click", {"x": 70, "y": 35})
    assert text == "clicked" and png and desk.scene == "editor"
    assert T.call(desk, "screen_size", {}) == ("320x200", None)
    assert T.call(desk, "screenshot", {})[1]


def test_screenshot_can_be_skipped(desk):
    text, png = T.call(desk, "click", {"x": 70, "y": 35, "screenshot": False})
    assert png is None


def test_click_element_and_type_into(desk):
    T.call(desk, "click_element", {"query": "New note button"})
    assert desk.scene == "editor"
    T.call(desk, "type_into", {"query": "Title", "text": "hello"})
    T.call(desk, "type_into", {"query": "Body", "text": "world"})
    assert desk.fields == {"Title": "hello", "Body": "world"}
    T.call(desk, "type_into", {"query": "Title", "text": "redo"})  # replaces by default
    assert desk.fields["Title"] == "redo"
    T.call(desk, "click_element", {"query": "Save"})
    assert desk.notes == ["redo"]


def test_type_into_refocuses_after_a_dropped_click(desk):
    T.call(desk, "click_element", {"query": "New note"})
    real = desk.click
    state = {"dropped": False}

    def flaky(x, y, *a, **k):
        if not state["dropped"]:
            state["dropped"] = True
            return  # the first click vanishes
        return real(x, y, *a, **k)
    desk.click = flaky
    T.call(desk, "type_into", {"query": "Title", "text": "x"})
    assert desk.fields["Title"] == "x"


def test_missing_element_is_an_error(desk):
    with pytest.raises(T.ToolError):
        T.call(desk, "click_element", {"query": "Nonexistent thing"})


def test_find_and_ui_elements_are_json(desk):
    hits = json.loads(T.call(desk, "find_element", {"query": "settings"})[0])
    assert hits[0]["name"] == "Settings" and hits[0]["x"] == 190
    els = json.loads(T.call(desk, "ui_elements", {"interactive_only": True})[0])
    assert {e["name"] for e in els} == {"New note", "Settings"}


def test_batch_one_screenshot_and_stop_on_error(desk):
    acts = [{"tool": "click_element", "args": {"query": "New note"}},
            {"tool": "type_into", "args": {"query": "Title", "text": "t"}},
            {"tool": "click_element", "args": {"query": "Save"}}]
    text, png = T.call(desk, "batch", {"actions": acts})
    assert png and text.count("\n") == 2 and desk.notes == ["t"]
    text, png = T.call(desk, "batch", {"actions": [{"tool": "click_element", "args": {"query": "Nope"}},
                                                    {"tool": "click_element", "args": {"query": "Back"}}]})
    assert "STOPPED" in text and "2." not in text and png  # still returns a screenshot of where it stopped
    text, _ = T.call(desk, "batch", {"actions": [{"tool": "screenshot"}, {"tool": "click_element", "args": {"query": "Back"}}],
                                     "stop_on_error": False})
    assert "not allowed" in text and "2. click_element" in text


def test_approval_gate_blocks_sensitive_actions(desk):
    desk.guard = ApprovalGate()  # fail closed
    T.call(desk, "click_element", {"query": "New note"})  # harmless
    with pytest.raises(ApprovalDenied):
        T.call(desk, "type", {"text": "my password is hunter2"})
    desk.guard = ApprovalGate(lambda r: True)
    T.call(desk, "type", {"text": "my password is hunter2"})


def test_type_into_never_types_when_a_dialog_covers_the_field(desk):
    T.call(desk, "click_element", {"query": "New note"})
    T.call(desk, "type_into", {"query": "Title", "text": "keep me"})
    desk.inject_modal()
    with pytest.raises(T.ToolError):
        T.call(desk, "type_into", {"query": "Body", "text": "x"})
    assert desk.fields["Title"] == "keep me"  # was not wiped by a stray select-all
