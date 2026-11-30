import argparse
import ctypes
import os
import secrets
import shutil
import sys
from pathlib import Path

from . import tunnel
from .desktop import Desktop
from .server import serve

CONF = Path.home() / ".cuaboss" / "secret"


class _Style:
    """Small ANSI styling helper with a clean plain-text fallback."""

    def __init__(self, enabled):
        self.enabled = enabled

    def __call__(self, text, code):
        return f"\033[{code}m{text}\033[0m" if self.enabled else text

    def bold(self, text):
        return self(text, "1")

    def cyan(self, text):
        return self(text, "1;36")

    def green(self, text):
        return self(text, "1;32")

    def yellow(self, text):
        return self(text, "1;33")

    def dim(self, text):
        return self(text, "2")


def _enable_color():
    if os.environ.get("NO_COLOR") is not None or not sys.stdout.isatty():
        return False
    if not sys.platform.startswith("win"):
        return os.environ.get("TERM") != "dumb"
    try:
        kernel32 = ctypes.windll.kernel32
        handle = kernel32.GetStdHandle(-11)  # STD_OUTPUT_HANDLE
        mode = ctypes.c_ulong()
        if not kernel32.GetConsoleMode(handle, ctypes.byref(mode)):
            return False
        return bool(kernel32.SetConsoleMode(handle, mode.value | 0x0004))
    except (AttributeError, OSError):
        return False


def startup_text(screen, mcp_url, *, public, tunnel_failed=False, color=None, width=None):
    """Render the startup card. Kept separate so it stays easy to snapshot-test."""
    style = _Style(_enable_color() if color is None else color)
    columns = width or shutil.get_terminal_size((100, 24)).columns
    rule_width = max(36, min(columns - 4, 112))
    rule = "=" * rule_width
    soft_rule = "-" * rule_width
    size = f"{screen['width']} x {screen['height']}"
    scope = "PUBLIC HTTPS" if public else "LOCAL ONLY"

    lines = [
        "",
        f"  {style.cyan('CUABOSS')}  {style.dim('One bridge. Three assistants. Your desktop.')}",
        f"  {rule}",
        f"  {style.green('[ LIVE ]')}  Screen {style.bold(size)}  |  {style.bold(scope)}",
        f"  {rule}",
        "",
        f"  {style.bold('MCP ENDPOINT')}",
        f"  {style.dim('Use this one URL for ChatGPT, Claude, and Gemini.')}",
        f"  {style.cyan(mcp_url)}",
        "",
        f"  {style.bold('CONNECT')}",
        f"  {soft_rule}",
        f"  {style.bold('[1] ChatGPT')}  Plugins > + > Add custom MCP server",
        "               Paste the endpoint above  |  Authentication: None",
        "",
        f"  {style.bold('[2] Claude')}   Settings > Connectors > Add custom connector",
        "               Paste the endpoint above",
        "",
        f"  {style.bold('[3] Gemini')}   Run in Gemini CLI:",
        '               gemini mcp add --transport http cuaboss "<endpoint above>"',
        f"  {soft_rule}",
    ]

    if not public:
        if tunnel_failed:
            lines.extend([
                "",
                f"  {style.yellow('[ TUNNEL NOT FOUND ]')} Install cloudflared or ngrok, then rerun.",
                "  Or keep this server local and connect it through Secure MCP Tunnel.",
            ])
        else:
            lines.extend([
                "",
                f"  {style.yellow('[ LOCAL MODE ]')} Web assistants need your own HTTPS or Secure MCP Tunnel.",
            ])

    lines.extend([
        "",
        f"  {style.yellow('[ SECURITY ]')} This endpoint is a password. Anyone with it controls this machine.",
        "  Move the mouse into a screen corner to abort. Press Ctrl+C to stop.",
        "",
    ])
    return "\n".join(lines)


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

    if base:
        pub = f"{base}/{secret}"
        output = startup_text(desk.screen_size(), f"{pub}/mcp", public=True)
    else:
        output = startup_text(
            desk.screen_size(),
            f"{local}/mcp",
            public=False,
            tunnel_failed=not a.no_tunnel,
        )
    print(output)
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
