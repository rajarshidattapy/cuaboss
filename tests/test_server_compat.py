import json
import threading
import urllib.request

from cuaboss.server import serve


def _post(url, body):
    req = urllib.request.Request(url, json.dumps(body).encode(), {"Content-Type": "application/json"})
    return json.load(urllib.request.urlopen(req))


def test_mcp_and_openapi_expose_old_and_new_tools(desk):
    srv = serve(desk, "k", 0)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{srv.server_address[0 + 1]}/k"
    tools = _post(base + "/mcp", {"jsonrpc": "2.0", "id": 1, "method": "tools/list"})["result"]["tools"]
    names = {t["name"] for t in tools}
    assert {"screenshot", "screen_size", "click", "move", "drag", "type", "key", "scroll", "wait"} <= names
    assert {"batch", "find_element", "click_element", "type_into", "ui_elements"} <= names
    click = next(t for t in tools if t["name"] == "click")
    assert click["inputSchema"]["required"] == ["x", "y"]  # original contract preserved
    r = _post(base + "/mcp", {"jsonrpc": "2.0", "id": 2, "method": "tools/call",
                              "params": {"name": "batch", "arguments": {"actions": [
                                  {"tool": "click_element", "args": {"query": "New note"}}]}}})["result"]
    assert [c["type"] for c in r["content"]] == ["text", "image"] and desk.scene == "editor"
    err = _post(base + "/mcp", {"jsonrpc": "2.0", "id": 3, "method": "tools/call",
                                "params": {"name": "click_element", "arguments": {"query": "zzz"}}})["result"]
    assert err["isError"] is True
    spec = json.load(urllib.request.urlopen(base + "/openapi.json"))
    assert "/tools/batch" in spec["paths"] and "/tools/click" in spec["paths"]
    out = _post(base + "/tools/ui_elements", {})
    assert "Back" in out["text"]
    srv.shutdown()
