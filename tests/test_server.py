import json
import threading
import urllib.request

from cuaboss.server import serve


class FakeDesktop:
    def __init__(self): self.log = []
    def screenshot_b64(self): return "UE5H"
    def screenshot_png(self): return b"\x89PNG"
    def screen_size(self): return {"width": 10, "height": 10}
    def click(self, *a): self.log.append(("click", a))
    def wait(self, s): pass
    def __getattr__(self, n): return lambda *a, **k: self.log.append((n, a))


def rpc(base, method, params=None, i=1):
    req = urllib.request.Request(base + "/mcp", json.dumps({"jsonrpc": "2.0", "id": i, "method": method, "params": params or {}}).encode(),
                                 {"Content-Type": "application/json"})
    return json.load(urllib.request.urlopen(req))


def test_flow():
    d = FakeDesktop()
    srv = serve(d, "s3cret", 0)
    port = srv.server_address[1]
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{port}/s3cret"
    assert rpc(base, "initialize")["result"]["serverInfo"]["name"] == "cuaboss"
    names = {t["name"] for t in rpc(base, "tools/list")["result"]["tools"]}
    assert {"screenshot", "click", "type", "key", "scroll"} <= names
    r = rpc(base, "tools/call", {"name": "click", "arguments": {"x": 1, "y": 2}})["result"]
    assert r["content"][1]["type"] == "image" and d.log[0][0] == "click"
    assert json.load(urllib.request.urlopen(base + "/openapi.json"))["paths"]["/tools/click"]
    try:
        urllib.request.urlopen(f"http://127.0.0.1:{port}/wrong/mcp"); assert False
    except urllib.error.HTTPError as e:
        assert e.code == 404
    srv.shutdown()
