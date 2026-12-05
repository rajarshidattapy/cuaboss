# cuaboss

**One bridge. Three assistants. Your desktop.**

<img width="2172" height="724" alt="Cuaboss Blue Pixel Puzzle Banner" src="https://github.com/user-attachments/assets/e76bf9bf-48dd-4cd2-8b1e-a902c7cb2f3a" />


## Demo

https://github.com/user-attachments/assets/0fe8b7e7-9e0c-42fd-8572-302fcfcd1a11

&nbsp;

&nbsp;

## Why

ChatGPT, Claude and Gemini live in the browser. Your computer doesn't. cuaboss closes the gap: a tiny local server that gives any of them computer use (screenshot, click, type, keys, scroll) on *your* machine, through a single tunnel.

```
ChatGPT web ─┐
Claude      ─┼─►  public HTTPS tunnel  ─►  cuaboss (localhost)  ─►  your desktop
Gemini      ─┘        secret URL              MCP + OpenAPI
```

## Why

Every assistant has its own plugin format. cuaboss speaks the one they all converge on, MCP, and adds an OpenAPI door for the rest. Build the desktop tools once, plug in all three.


| Assistant | How it connects                                                  |
| --------- | ---------------------------------------------------------------- |
| ChatGPT   | Developer mode connector, MCP URL                                |
| Claude    | Custom connector, same MCP URL                                   |
| Gemini    | Gemini CLI via `gemini mcp add`, or OpenAPI for function calling |


## Run it

```bash
pip install cuaboss
winget install cloudflared      # or: winget install cloudflared / apt install cloudflared. ngrok also works
cuaboss
```

It prints one shared MCP endpoint and shows where to paste it for each assistant. macOS: grant your terminal Screen Recording and Accessibility. Linux: X11 session (plus `xclip` for non-ASCII typing).

Then, in ChatGPT: *Plugins &gt; + &gt; Add custom MCP server*, paste `https://<tunnel>/<secret>/mcp`, auth none. Ask: "take a screenshot and open my browser."

## Tools

`screenshot` `click` `move` `drag` `type` `key` `scroll` `wait` `screen_size`

Every action returns a fresh screenshot so the model sees what happened. Coordinates live in the screenshot's space and are scaled to your real screen.

## Long-horizon runtime (branch `runtime-upgrade`)

cuaboss is still the same MCP + OpenAPI bridge, with every original tool and schema intact. On top of it:

**Faster.** Actions wait for the screen to stop changing (`settle`) instead of a fixed 0.4 s, reuse the frame it just captured for the response screenshot, and encode PNGs without the slow `optimize` pass. `mss` is used for capture when installed (`pip install cuaboss[fast]`). Every action tool takes optional `screenshot: false` and `settle: false`. New `batch` tool runs a list of actions in one round trip and returns one screenshot.

**Semantic targeting.** `find_element`, `click_element`, `type_into`, `ui_elements` resolve "Save button" through accessibility trees (Windows UIA, macOS AX, Linux AT-SPI), OCR (pytesseract) and visual grounding (OmniParser, via `--omniparser-url` or an in-process callable), ranked with accessibility first. `type_into` confirms keyboard focus when the backend reports it and refuses to type if a dialog covers the field.

**Long-horizon runtime.** `cuaboss run "goal"` plans milestones once, executes steps with postconditions, retries locally with backoff, asks a reasoning model to diagnose only after a local retry fails, replans when the plan is wrong, and verifies completion with a separate verifier prompt. State lives in SQLite (`~/.cuaboss/tasks.db`): milestones form a tree, every action is logged, and `cuaboss run --resume TASK_ID` continues after a crash from the failing step. Budgets cap actions, retries and replans.

**Model routing.** Model-agnostic: reasoning tier (plan, replan, diagnose, verify) and fast tier (choose next batch). Set `CUABOSS_REASONING_MODEL` and `CUABOSS_FAST_MODEL` to `anthropic:<model>`, `openai:<model>` or `ollama:<model>` (any OpenAI-compatible server via `CUABOSS_*_BASE_URL`), or pass your own callable in Python. Steps that already name a tool run with no model call.

**Safety.** `cuaboss --approve-sensitive` asks in your terminal before payments, deletes, passwords, destructive key combos and similar. In `cuaboss run` approval is on by default and fails closed.

**Benchmarks and tests.** `python -m cuaboss.bench` and [docs/BENCHMARKS.md](docs/BENCHMARKS.md) (simulated desktop, read the caveats there). `python -m pytest -q` runs 50+ tests against a mock desktop, including crash-and-resume and dialog recovery.

**Not done / unverified.** The UIA, AX and AT-SPI providers and OCR were written against those libraries' APIs but never run on a real Windows, macOS or Linux desktop. OmniParser needs a small HTTP wrapper you host (contract in `perception.py`). Settle is a heuristic: a page that stays blank while loading can look stable, so use postconditions. Approval patterns are keyword based. No real-model task-success numbers exist yet.

## Safety (read this)

- The secret in the URL is the only auth. Anyone with it controls your machine. `cuaboss --rotate-secret` makes a new one.
- Fail-safe: slam the mouse into a screen corner to abort.
- Stop the process and the tunnel dies with it.
- Per-action approval: `cuaboss --approve-sensitive` (keyword based). No app allowlist yet.

## Roadmap

- OAuth instead of a path secret
- Per-action approval prompt and app allowlist
- Named tunnel for a stable URL
- Window-level capture, not just full screen

## Development and releases

Install the development dependencies and run the tests:

```powershell
python -m pip install -e ".[dev]"
python -m pytest -q
```

Build and validate the wheel and source distribution:

```powershell
.\scripts\build.ps1
```

For releases after `0.1.0`, update both version declarations together:

```powershell
.\scripts\set-version.ps1 -Version 0.1.1
```

Publishing uses GitHub Actions and PyPI Trusted Publishing, so the repository does not store a PyPI API token. Configure these publishers once:


| Index    | Project   | Owner             | Repository | Workflow       | Environment |
| -------- | --------- | ----------------- | ---------- | -------------- | ----------- |
| PyPI     | `cuaboss` | `rajarshidattapy` | `cuaboss`  | `release.yml`  | `pypi`      |
| TestPyPI | `cuaboss` | `rajarshidattapy` | `cuaboss`  | `testpypi.yml` | `testpypi`  |


Create matching `pypi` and `testpypi` environments under the GitHub repository's **Settings &gt; Environments** page. Configure the publishers in the [PyPI](https://pypi.org/manage/account/publishing/) and [TestPyPI](https://test.pypi.org/manage/account/publishing/) account settings.

After committing and pushing the release changes, test the package on TestPyPI:

```powershell
.\scripts\publish-testpypi.ps1 -Watch
```

Validate a production release without publishing anything:

```powershell
.\scripts\release.ps1 -Version 0.1.0
```

When ready, create the GitHub Release and trigger the production PyPI workflow:

```powershell
.\scripts\release.ps1 -Version 0.1.0 -Publish
```

Alternatively, publish directly from PowerShell with a PyPI API token. The script prompts privately for it (or reads `PYPI_TOKEN` from the current process), never commits or prints it:

```powershell
.\scripts\publish-pypi.ps1 -Publish
```

Use a project-scoped token for `cuaboss` after the project exists. For the very first upload, an account-scoped token is required; create it in [PyPI API token settings](https://pypi.org/manage/account/token/). Do not paste the token into chat, source code, or a `.env` file.

The publishing scripts require the authenticated [GitHub CLI](https://cli.github.com/). Every new release must use a version that has never previously been uploaded to that package index; keep `pyproject.toml` and `cuaboss/__init__.py` in sync.

MIT
