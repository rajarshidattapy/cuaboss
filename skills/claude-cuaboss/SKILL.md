---
name: cuaboss
description: Use the user's own desktop (screenshot, click, type, keys, scroll) through the cuaboss MCP connector. Use when the task needs a native app or a logged-in desktop browser that you cannot reach otherwise.
---

# cuaboss desktop control

Requires the `cuaboss` connector to be added (see the repo README).

Loop: `screenshot`, decide one action, act, read the screenshot that comes back, repeat.

- Coordinates are in the screenshot's pixel space. Never guess them without a fresh screenshot.
- Do one action at a time. Use `key` for shortcuts (`ctrl+l`, `command+space`, `enter`).
- Click a text field before `type`.
- If the screen did not change, wait 1 second and screenshot again before retrying.
- Stop and ask the user before anything irreversible: sending, buying, deleting, posting.
