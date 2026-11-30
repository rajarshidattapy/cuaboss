"""One HTTP server, three front doors:
  /<secret>/mcp       MCP (Streamable HTTP, stateless)  -> ChatGPT connector, Claude connector, Gemini CLI
  /<secret>/openapi.json + /<secret>/tools/<name>        -> Gemini function calling / any OpenAPI client
  /<secret>/screenshot.png                               -> quick sanity check in a browser
The secret in the path is the auth. Treat the URL like a password.
"""
import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from . import __version__
from .tools import TOOLS, call

PROTOCOL = "2025-03-26"
_lock = threading.Lock()  # one human desktop, one action at a time


def _tool_list():
    return [{"name": n, "description": d, "inputSchema": s} for n, (d, s) in TOOLS.items()]


def handle_rpc(desktop, msg):
    """Handle one JSON-RPC message. Returns a response dict or None for notifications."""
    mid, method = msg.get("id"), msg.get("method")
    params = msg.get("params") or {}
    if mid is None:
        return None  # notification

    def ok(result):
        return {"jsonrpc": "2.0", "id": mid, "result": result}

    def err(code, text):
        return {"jsonrpc": "2.0", "id": mid, "error": {"code": code, "message": text}}

    if method == "initialize":
        return ok({"protocolVersion": params.get("protocolVersion", PROTOCOL),
                   "capabilities": {"tools": {"listChanged": False}},
                   "serverInfo": {"name": "cuaboss", "version": __version__}})
    if method == "ping":
        return ok({})
    if method == "tools/list":
        return ok({"tools": _tool_list()})
    if method == "tools/call":
        name, args = params.get("name"), params.get("arguments") or {}
        try:
            with _lock:
                text, png = call(desktop, name, args)
        except KeyError:
            return err(-32602, f"unknown tool {name}")
        except Exception as e:  # surface desktop errors to the model
            return ok({"isError": True, "content": [{"type": "text", "text": f"{type(e).__name__}: {e}"}]})
        content = [{"type": "text", "text": text}]
        if png:
            content.append({"type": "image", "data": png, "mimeType": "image/png"})
        return ok({"content": content})
    return err(-32601, f"method not found: {method}")


def openapi(base):
    paths = {}
    for n, (d, s) in TOOLS.items():
        paths[f"/tools/{n}"] = {"post": {"operationId": n, "summary": d,
            "requestBody": {"required": True, "content": {"application/json": {"schema": s}}},
            "responses": {"200": {"description": "text result plus base64 PNG screenshot",
                "content": {"application/json": {"schema": {"type": "object", "properties": {
                    "text": {"type": "string"}, "image_png_base64": {"type": "string"}}}}}}}}}
    return {"openapi": "3.1.0", "info": {"title": "cuaboss", "version": __version__,
            "description": "Control the user's desktop: screenshot, click, type, keys, scroll."},
            "servers": [{"url": base}], "paths": paths}


def make_handler(desktop, secret):
    prefix = f"/{secret}"

    class H(BaseHTTPRequestHandler):
        server_version = "cuaboss"

        def log_message(self, fmt, *a):
            line = fmt % a
            print("[cuaboss]", line.replace(secret, "***"))

        def _send(self, code, body, ctype="application/json", extra=None):
            data = body if isinstance(body, bytes) else json.dumps(body).encode()
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Access-Control-Allow-Origin", "*")
            for k, v in (extra or {}).items():
                self.send_header(k, v)
            self.end_headers()
            self.wfile.write(data)

        def _path(self):
            p = self.path.split("?")[0]
            if not p.startswith(prefix + "/") and p != prefix:
                return None
            return p[len(prefix):] or "/"

        def do_OPTIONS(self):
            self._send(204, b"", extra={"Access-Control-Allow-Headers": "*", "Access-Control-Allow-Methods": "GET,POST,DELETE,OPTIONS"})

        def do_GET(self):
            p = self._path()
            if p is None:
                return self._send(404, {"error": "not found"})
            if p == "/":
                return self._send(200, {"name": "cuaboss", "version": __version__, "mcp": f"{prefix}/mcp"})
            if p == "/screenshot.png":
                with _lock:
                    return self._send(200, desktop.screenshot_png(), "image/png")
            if p == "/openapi.json":
                host = self.headers.get("X-Forwarded-Host") or self.headers.get("Host")
                proto = self.headers.get("X-Forwarded-Proto", "http")
                return self._send(200, openapi(f"{proto}://{host}{prefix}"))
            if p == "/mcp":
                return self._send(405, {"error": "use POST"})
            self._send(404, {"error": "not found"})

        def do_DELETE(self):
            self._send(200, {})

        def do_POST(self):
            p = self._path()
            if p is None:
                return self._send(404, {"error": "not found"})
            n = int(self.headers.get("Content-Length") or 0)
            try:
                body = json.loads(self.rfile.read(n) or b"{}")
            except ValueError:
                return self._send(400, {"error": "bad json"})
            if p == "/mcp":
                if isinstance(body, list):
                    out = [r for r in (handle_rpc(desktop, m) for m in body) if r]
                    return self._send(200, out) if out else self._send(202, b"")
                r = handle_rpc(desktop, body)
                return self._send(200, r) if r else self._send(202, b"")
            if p.startswith("/tools/"):
                name = p[len("/tools/"):]
                try:
                    with _lock:
                        text, png = call(desktop, name, body)
                except KeyError:
                    return self._send(404, {"error": f"unknown tool {name}"})
                except Exception as e:
                    return self._send(500, {"error": f"{type(e).__name__}: {e}"})
                return self._send(200, {"text": text, "image_png_base64": png})
            self._send(404, {"error": "not found"})

    return H


def serve(desktop, secret, port):
    srv = ThreadingHTTPServer(("127.0.0.1", port), make_handler(desktop, secret))
    return srv
