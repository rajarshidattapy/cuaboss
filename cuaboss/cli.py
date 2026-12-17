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


STATE_DB = Path.home() / ".cuaboss" / "tasks.db"


def _build_perceiver(desk, omniparser_url=None):
    from .perception import OmniParserProvider, Perceiver, default_providers
    providers = default_providers()
    if omniparser_url:
        providers.append(OmniParserProvider(endpoint=omniparser_url))
    return Perceiver(desk, providers)


def run_cmd(argv):
    """`cuaboss run "goal"`: run a long-horizon task locally with your own models (see README)."""
    import json
    from .agent import Runtime
    from .memory import TaskStore
    from .models import from_env
    from .reliability import ApprovalGate, terminal_approver
    ap = argparse.ArgumentParser(prog="cuaboss run")
    ap.add_argument("goal", nargs="?", default="")
    ap.add_argument("--resume", metavar="TASK_ID", help="continue a task that was interrupted")
    ap.add_argument("--db", default=str(STATE_DB))
    ap.add_argument("--omniparser-url")
    ap.add_argument("--yes-sensitive", action="store_true", help="skip approval prompts (dangerous)")
    a = ap.parse_args(argv)
    router = from_env()
    if router is None:
        print("Set CUABOSS_REASONING_MODEL and/or CUABOSS_FAST_MODEL (e.g. anthropic:claude-sonnet-4-5, openai:gpt-4.1, ollama:qwen2.5vl).")
        return 2
    if not (a.goal or a.resume):
        ap.error("give a goal or --resume TASK_ID")
    Path(a.db).parent.mkdir(parents=True, exist_ok=True)
    desk = Desktop()
    desk.perceiver = _build_perceiver(desk, a.omniparser_url)
    gate = ApprovalGate(None if a.yes_sensitive else terminal_approver)
    if a.yes_sensitive:
        gate.policy.allow_all = True
    rt = Runtime(desk, router, TaskStore(a.db), gate=gate)
    from .worker import desktop_lock
    with desktop_lock(a.db):
        res = rt.run(a.goal, task_id=a.resume)
    print(json.dumps({k: v for k, v in res.to_dict().items() if k != "metrics"}, indent=2))
    return 0 if res.status == "done" else 1


def task_cmd(argv):
    """Submit, inspect, resolve, or run durable desktop tasks."""
    import json
    from .memory import TaskStore
    ap = argparse.ArgumentParser(prog="cuaboss task")
    ap.add_argument("--db", default=str(STATE_DB))
    sub = ap.add_subparsers(dest="command", required=True)
    submit = sub.add_parser("submit")
    submit.add_argument("goal")
    status = sub.add_parser("status")
    status.add_argument("task_id", nargs="?")
    resolve = sub.add_parser("resolve")
    resolve.add_argument("task_id")
    resolve.add_argument("resolution", choices=["retry", "completed"])
    worker = sub.add_parser("work")
    worker.add_argument("--once", action="store_true")
    worker.add_argument("--omniparser-url")
    remember = sub.add_parser("remember")
    remember.add_argument("content")
    sub.add_parser("memories")
    forget = sub.add_parser("forget")
    forget.add_argument("memory_id", type=int)
    a = ap.parse_args(argv)
    Path(a.db).parent.mkdir(parents=True, exist_ok=True)
    store = TaskStore(a.db)
    try:
        if a.command == "submit":
            print(json.dumps({"task_id": store.create_task(a.goal, status="queued"), "status": "queued"}))
        elif a.command == "status":
            value = store.resume_state(a.task_id) if a.task_id else store.list_tasks()
            if a.task_id:
                value["uncertain_action"] = store.pending_action(a.task_id)
            print(json.dumps(value, indent=2))
        elif a.command == "resolve":
            from .worker import desktop_lock
            with desktop_lock(a.db):
                store.resolve_action(a.task_id, a.resolution)
            print(json.dumps({"task_id": a.task_id, "resolution": a.resolution}))
        elif a.command == "remember":
            print(json.dumps({"memory_id": store.remember(a.content)}))
        elif a.command == "memories":
            print(json.dumps(store.memories(), indent=2))
        elif a.command == "forget":
            print(json.dumps({"deleted": store.forget(a.memory_id)}))
        else:
            from .agent import Runtime
            from .models import from_env
            from .reliability import ApprovalGate, terminal_approver
            from .worker import desktop_lock, work
            router = from_env()
            if router is None:
                print("Set CUABOSS_REASONING_MODEL and/or CUABOSS_FAST_MODEL.")
                return 2
            desk = Desktop()
            desk.perceiver = _build_perceiver(desk, a.omniparser_url)
            runtime = Runtime(desk, router, store, gate=ApprovalGate(terminal_approver))
            try:
                results = work(runtime, once=a.once, db_path=a.db,
                               on_result=lambda r: print(json.dumps(r.to_dict(), default=str), flush=True))
            except KeyboardInterrupt:
                return 130
            return 0 if all(r.status == "done" for r in results) else 1
        return 0
    finally:
        store.close()


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    if argv and argv[0] == "run":
        return run_cmd(argv[1:])
    if argv and argv[0] == "task":
        return task_cmd(argv[1:])
    if argv and argv[0] == "bench":
        from .bench import main as bench_main
        return bench_main(argv[1:])
    ap = argparse.ArgumentParser(prog="cuaboss", description="Let ChatGPT, Claude and Gemini use this desktop.")
    ap.add_argument("--port", type=int, default=8765)
    ap.add_argument("--approve-sensitive", action="store_true",
                    help="ask in this terminal before sensitive actions (payments, deletes, passwords...)")
    ap.add_argument("--no-perception", action="store_true", help="disable accessibility/OCR element tools")
    ap.add_argument("--omniparser-url", help="HTTP endpoint wrapping OmniParser for visual grounding")
    ap.add_argument("--no-tunnel", action="store_true", help="local only, bring your own tunnel")
    ap.add_argument("--rotate-secret", action="store_true", help="new secret URL")
    a = ap.parse_args(argv)

    secret = get_secret(a.rotate_secret)
    desk = Desktop()
    if not a.no_perception:
        desk.perceiver = _build_perceiver(desk, a.omniparser_url)
    if a.approve_sensitive:
        from .reliability import ApprovalGate, terminal_approver
        desk.guard = ApprovalGate(terminal_approver)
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
