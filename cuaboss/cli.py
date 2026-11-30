import argparse
import os
import secrets
import sys
from pathlib import Path

from . import tunnel
from .desktop import Desktop
from .server import serve

CONF = Path.home() / ".cuaboss" / "secret"


def get_secret(rotate=False):
    if os.environ.get("CUABOSS_SECRET"):
        return os.environ["CUABOSS_SECRET"]
    if CONF.exists() and not rotate:
        return CONF.read_text().strip()
    s = secrets.token_urlsafe(24)
    CONF.parent.mkdir(parents=True, exist_ok=True)
    CONF.write_text(s)
    try:
        CONF.chmod(0o600)
    except OSError:
        pass
    return s


def main(argv=None):
    ap = argparse.ArgumentParser(prog="cuaboss", description="Let ChatGPT, Claude and Gemini use this desktop.")
    ap.add_argument("--port", type=int, default=8765)
    ap.add_argument("--no-tunnel", action="store_true", help="local only, bring your own tunnel")
    ap.add_argument("--rotate-secret", action="store_true", help="new secret URL")
    a = ap.parse_args(argv)

    secret = get_secret(a.rotate_secret)
    desk = Desktop()
    srv = serve(desk, secret, a.port)
    local = f"http://127.0.0.1:{a.port}/{secret}"
    base, proc = (None, None) if a.no_tunnel else tunnel.start(a.port)

    print("\n  cuaboss is running. Screen:", desk.screen_size())
    print("  Move the mouse into a screen corner to abort any action.\n")
    if base:
        pub = f"{base}/{secret}"
        print("  ChatGPT  Settings > Connectors > Advanced > Developer mode > Create:")
        print(f"           MCP server URL: {pub}/mcp   (auth: none)")
        print("  Claude   Settings > Connectors > Add custom connector:")
        print(f"           {pub}/mcp")
        print(f"  Gemini   gemini mcp add --transport http cuaboss {pub}/mcp")
        print(f"           (or OpenAPI: {pub}/openapi.json)")
        print(f"  Check    {pub}/screenshot.png\n")
    else:
        print(f"  Local MCP URL: {local}/mcp")
        if not a.no_tunnel:
            print("  No tunnel started. Install cloudflared (or ngrok) and rerun, or run:")
            print(f"    cloudflared tunnel --url http://127.0.0.1:{a.port}")
    print("  The URL contains your secret. Anyone with it controls this machine.\n")
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        if proc:
            proc.terminate()
    return 0


if __name__ == "__main__":
    sys.exit(main())
