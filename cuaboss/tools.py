"""Tool registry shared by the MCP endpoint and the REST/OpenAPI endpoint."""

def _obj(props, required=()):
    return {"type": "object", "properties": props, "required": list(required)}

_N = {"type": "integer"}
_S = {"type": "string"}

TOOLS = {
    "screenshot": ("Take a screenshot of the desktop. Coordinates for every other tool refer to this image.", _obj({})),
    "screen_size": ("Width and height of the screenshot coordinate space.", _obj({})),
    "click": ("Click at x,y. button: left|right|middle. Set double=true for a double click.",
              _obj({"x": _N, "y": _N, "button": {"type": "string", "enum": ["left", "right", "middle"]}, "double": {"type": "boolean"}}, ["x", "y"])),
    "move": ("Move the mouse to x,y.", _obj({"x": _N, "y": _N}, ["x", "y"])),
    "drag": ("Press at x1,y1 and drag to x2,y2.", _obj({"x1": _N, "y1": _N, "x2": _N, "y2": _N}, ["x1", "y1", "x2", "y2"])),
    "type": ("Type text at the current focus.", _obj({"text": _S}, ["text"])),
    "key": ("Press a key or combo, e.g. 'enter', 'ctrl+l', 'command+space'.", _obj({"combo": _S}, ["combo"])),
    "scroll": ("Scroll by amount (positive up, negative down), optionally at x,y.", _obj({"amount": _N, "x": _N, "y": _N}, ["amount"])),
    "wait": ("Wait up to 10 seconds.", _obj({"seconds": {"type": "number"}}, ["seconds"])),
}

SAYS = {
    "click": "clicked", "move": "moved", "drag": "dragged", "type": "typed",
    "key": "pressed", "scroll": "scrolled", "wait": "waited",
}


def call(desktop, name, args):
    """Returns (text, png_b64_or_None). Actions return a fresh screenshot so the model sees the result."""
    if name not in TOOLS:
        raise KeyError(name)
    if name == "screenshot":
        return "ok", desktop.screenshot_b64()
    if name == "screen_size":
        s = desktop.screen_size()
        return f"{s['width']}x{s['height']}", None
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
    desktop.wait(0.4)
    return SAYS[name], desktop.screenshot_b64()
