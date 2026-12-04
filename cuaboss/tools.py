"""Tool registry shared by the MCP endpoint and the REST/OpenAPI endpoint.

Original tools (screenshot, click, ...) keep their names, schemas and behaviour. New tools are additive:
  batch          run many actions in one round trip, one screenshot at the end
  find_element   semantic lookup (accessibility tree, OCR, visual grounding)
  click_element  click what you mean ("Save button") instead of guessing pixels
  type_into      click a field by name, then type
  ui_elements    compact list of what is on screen, no image needed
Every action tool also accepts optional `screenshot: false` to skip the image and `settle: false` to skip the wait.
"""
from __future__ import annotations

import sys
import time

from .metrics import GLOBAL as METRICS
from .reliability import ApprovalGate


def _obj(props, required=()):
    return {"type": "object", "properties": props, "required": list(required)}


_N = {"type": "integer"}
_S = {"type": "string"}
_B = {"type": "boolean"}
_OPTS = {"screenshot": _B, "settle": _B}

TOOLS = {
    "screenshot": ("Take a screenshot of the desktop. Coordinates for every other tool refer to this image.", _obj({})),
    "screen_size": ("Width and height of the screenshot coordinate space.", _obj({})),
    "click": ("Click at x,y. button: left|right|middle. Set double=true for a double click.",
              _obj({"x": _N, "y": _N, "button": {"type": "string", "enum": ["left", "right", "middle"]}, "double": _B, **_OPTS}, ["x", "y"])),
    "move": ("Move the mouse to x,y.", _obj({"x": _N, "y": _N, **_OPTS}, ["x", "y"])),
    "drag": ("Press at x1,y1 and drag to x2,y2.", _obj({"x1": _N, "y1": _N, "x2": _N, "y2": _N, **_OPTS}, ["x1", "y1", "x2", "y2"])),
    "type": ("Type text at the current focus.", _obj({"text": _S, **_OPTS}, ["text"])),
    "key": ("Press a key or combo, e.g. 'enter', 'ctrl+l', 'command+space'.", _obj({"combo": _S, **_OPTS}, ["combo"])),
    "scroll": ("Scroll by amount (positive up, negative down), optionally at x,y.", _obj({"amount": _N, "x": _N, "y": _N, **_OPTS}, ["amount"])),
    "wait": ("Wait up to 10 seconds.", _obj({"seconds": {"type": "number"}, **_OPTS}, ["seconds"])),
    "find_element": ("Find UI elements by meaning, e.g. 'Save button'. Returns ranked matches with click coordinates.",
                     _obj({"query": _S, "role": _S, "limit": _N}, ["query"])),
    "click_element": ("Click the best match for a description such as 'Save button'. Fails if nothing matches well.",
                      _obj({"query": _S, "role": _S, "button": {"type": "string", "enum": ["left", "right", "middle"]}, "double": _B, **_OPTS}, ["query"])),
    "type_into": ("Click the field matching `query`, confirm it has focus, replace its contents with text. replace=false appends; submit=true presses enter after.",
                  _obj({"query": _S, "text": _S, "submit": _B, "replace": _B, **_OPTS}, ["query", "text"])),
    "ui_elements": ("List visible UI elements (accessibility tree + OCR) as compact JSON, no screenshot.",
                    _obj({"max_items": _N, "interactive_only": _B})),
    "batch": ("Run several actions in order in ONE call and get one screenshot at the end. "
              "actions: [{tool, args}]. Stops at the first failure unless stop_on_error=false. "
              "Use it for predictable sequences (click field, type, press enter).",
              _obj({"actions": {"type": "array", "items": _obj({"tool": _S, "args": {"type": "object"}}, ["tool"])},
                    "stop_on_error": _B, **_OPTS}, ["actions"])),
}

SAYS = {
    "click": "clicked", "move": "moved", "drag": "dragged", "type": "typed",
    "key": "pressed", "scroll": "scrolled", "wait": "waited",
    "click_element": "clicked element", "type_into": "typed into element",
}
_ACTIONS = {"click", "move", "drag", "type", "key", "scroll", "wait", "click_element", "type_into"}


class ToolError(Exception):
    pass


def _perceiver(desktop):
    from .perception import Perceiver
    p = getattr(desktop, "perceiver", None)
    return p if isinstance(p, Perceiver) else None


def _settle(desktop, args):
    if args.get("settle") is False:
        return
    s = getattr(desktop, "settle", None)
    if callable(s):
        s()
    else:
        desktop.wait(0.4)  # backends without adaptive settle keep the original fixed wait


def _guard(desktop):
    g = getattr(desktop, "guard", None)
    return g if isinstance(g, ApprovalGate) else None


def _need_perceiver(desktop):
    p = _perceiver(desktop)
    if p is None:
        raise ToolError("perception is not available on this backend; use coordinates instead")
    return p


def _resolve(desktop, query, role=None):
    p = _need_perceiver(desktop)
    hits = p.find(query, role=role, limit=3, refresh=True)
    if not hits:
        raise ToolError(f"no element matches {query!r}; try ui_elements or a screenshot")
    return hits[0]


def _focus(desktop, el, args):
    """Click a field and confirm it took keyboard focus (when the backend reports focus); re-click up to twice.
    A click that silently lands nowhere is the most common way typed text ends up in the wrong place."""
    p = _need_perceiver(desktop)
    for attempt in range(3):
        cx, cy = el.center
        desktop.click(cx, cy)
        desktop.settle(timeout=0.5) if hasattr(desktop, "settle") else None
        again = p.find(el.name, role=args.get("role"), limit=1, refresh=True, min_score=0.9)
        if not again:
            # the field vanished after the click (dialog, navigation): do not select-all/type into whatever has focus
            raise ToolError(f"{el.name!r} disappeared after clicking it; the screen changed")
        if again[0].focused is not False:
            return  # focused, or the backend cannot tell (None): trust the click
        el = again[0]
    raise ToolError(f"could not focus {el.name!r} after 3 clicks")


def _run_action(desktop, name, args):
    g = _guard(desktop)
    target = ""
    if name == "click" and g is not None and _perceiver(desktop) is not None:
        hit = _perceiver(desktop).element_at(args["x"], args["y"])
        target = hit.name if hit else ""
    if name == "click_element":
        el = _resolve(desktop, args["query"], args.get("role"))
        target = el.name
        if g:
            g.check(name, args, target)
        cx, cy = el.center
        desktop.click(cx, cy, args.get("button", "left"), bool(args.get("double", False)))
        return f"clicked element [{el.name}] at {cx},{cy}"
    if name == "type_into":
        el = _resolve(desktop, args["query"], args.get("role"))
        if g:
            g.check("type", {"text": args["text"]}, el.name)
        _focus(desktop, el, args)
        if args.get("replace", True):
            desktop.key("command+a" if sys.platform == "darwin" else "ctrl+a")
        desktop.type_text(args["text"])
        if args.get("submit"):
            desktop.key("enter")
        return f"typed into [{el.name}]"
    if g:
        g.check(name, args, target)
    if name == "click":
        desktop.click(args["x"], args["y"], args.get("button", "left"), bool(args.get("double", False)))
    elif name == "move":
        desktop.move(args["x"], args["y"])
    elif name == "drag":
        desktop.drag(args["x1"], args["y1"], args["x2"], args["y2"])
    elif name == "type":
        desktop.type_text(args["text"])
    elif name == "key":
        desktop.key(args["combo"])
    elif name == "scroll":
        desktop.scroll(args["amount"], args.get("x"), args.get("y"))
    elif name == "wait":
        desktop.wait(args["seconds"])
    return SAYS[name]


def _shot(desktop):
    try:
        return desktop.screenshot_b64(0.25)
    except TypeError:  # backends whose screenshot_b64 takes no max_age
        return desktop.screenshot_b64()


def call(desktop, name, args):
    """Returns (text, png_b64_or_None). Actions return a fresh screenshot so the model sees the result."""
    if name not in TOOLS:
        raise KeyError(name)
    args = args or {}
    t0 = time.perf_counter()
    try:
        return _call(desktop, name, args)
    finally:
        METRICS.observe("tool:" + name, time.perf_counter() - t0)


def _call(desktop, name, args):
    if name == "screenshot":
        with METRICS.timer("screenshot"):
            return "ok", desktop.screenshot_b64()
    if name == "screen_size":
        s = desktop.screen_size()
        return f"{s['width']}x{s['height']}", None
    if name == "find_element":
        hits = _need_perceiver(desktop).find(args["query"], role=args.get("role"), limit=int(args.get("limit", 5)), refresh=True)
        import json
        return json.dumps([h.to_dict() for h in hits]), None
    if name == "ui_elements":
        import json
        return json.dumps(_need_perceiver(desktop).snapshot(int(args.get("max_items", 80)), bool(args.get("interactive_only", False)))), None
    if name == "batch":
        return _batch(desktop, args)
    text = _run_action(desktop, name, args)
    _settle(desktop, args)
    if args.get("screenshot") is False:
        return text, None
    return text, _shot(desktop)


def _batch(desktop, args):
    actions = args.get("actions") or []
    if not actions:
        raise ToolError("batch needs at least one action")
    stop = args.get("stop_on_error", True)
    lines = []
    failed = False
    for i, a in enumerate(actions, 1):
        n, ar = a.get("tool"), dict(a.get("args") or {})
        if n not in _ACTIONS:
            lines.append(f"{i}. {n}: error: not allowed in batch")
            failed = True
            if stop:
                break
            continue
        try:
            msg = _run_action(desktop, n, ar)
            # intermediate steps only need a short settle, the last one gets the full adaptive wait
            if i < len(actions):
                if n not in ("wait",) and ar.get("settle") is not False:
                    s = getattr(desktop, "settle", None)
                    if callable(s):
                        s(timeout=1.0, stable_frames=2)
            lines.append(f"{i}. {n}: {msg}")
        except Exception as e:
            lines.append(f"{i}. {n}: error: {type(e).__name__}: {e}")
            failed = True
            if stop:
                break
    _settle(desktop, args)
    text = "\n".join(lines) + ("\nSTOPPED: a step failed" if failed and stop else "")
    return text, (None if args.get("screenshot") is False else _shot(desktop))
