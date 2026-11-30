# cuaboss

**One bridge. Three assistants. Your desktop.**

<img width="2172" height="724" alt="Cuaboss Blue Pixel Puzzle Banner" src="https://github.com/user-attachments/assets/e76bf9bf-48dd-4cd2-8b1e-a902c7cb2f3a" />


ChatGPT, Claude and Gemini live in the browser. Your computer doesn't. cuaboss closes the gap: a tiny local server that gives any of them computer use (screenshot, click, type, keys, scroll) on *your* machine, through a single tunnel.

```
ChatGPT web ─┐
Claude      ─┼─►  public HTTPS tunnel  ─►  cuaboss (localhost)  ─►  your desktop
Gemini      ─┘        secret URL              MCP + OpenAPI
```

## Why

Every assistant has its own plugin format. cuaboss speaks the one they all converge on, MCP, and adds an OpenAPI door for the rest. Build the desktop tools once, plug in all three.

| Assistant | How it connects |
|---|---|
| ChatGPT | Developer mode connector, MCP URL |
| Claude | Custom connector, same MCP URL, plus the skill in `skills/claude-cuaboss` |
| Gemini | Gemini CLI via `gemini mcp add`, or OpenAPI for function calling |

## Run it (2 minutes)

```bash
pip install -e .
winget install cloudflared      # or: winget install cloudflared / apt install cloudflared. ngrok also works
cuaboss
```

It prints one secret URL and the exact setup line for each assistant. macOS: grant your terminal Screen Recording and Accessibility. Linux: X11 session (plus `xclip` for non-ASCII typing).

Then, in ChatGPT: *Settings > Connectors > Advanced > Developer mode > Create*, paste `https://<tunnel>/<secret>/mcp`, auth none. Ask: "take a screenshot and open my browser."

## Tools

`screenshot` `click` `move` `drag` `type` `key` `scroll` `wait` `screen_size`

Every action returns a fresh screenshot so the model sees what happened. Coordinates live in the screenshot's space and are scaled to your real screen.

## Safety (read this)

- The secret in the URL is the only auth. Anyone with it controls your machine. `cuaboss --rotate-secret` makes a new one.
- Fail-safe: slam the mouse into a screen corner to abort.
- Stop the process and the tunnel dies with it.
- MVP: no allowlists, no per-action approval yet.

## Roadmap

- OAuth instead of a path secret
- Per-action approval prompt and app allowlist
- Named tunnel for a stable URL
- Window-level capture, not just full screen

MIT
