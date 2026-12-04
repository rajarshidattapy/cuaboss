"""A fake desktop for tests and benchmarks: a tiny notes app rendered with PIL, with injectable latency,
dropped clicks and blocking modals. It subclasses the real Desktop so settle(), capture reuse, frame
signatures and encoding run the production code paths; only the OS calls (pyautogui) are replaced."""
from __future__ import annotations

import random
import threading
import time
from typing import Dict, List, Optional

from PIL import Image, ImageDraw

from .desktop import Desktop
from .perception import Element, Provider

W, H = 320, 200

LAYOUT = {
    "home": [("New note", "button", (20, 20, 100, 30)), ("Settings", "button", (140, 20, 100, 30))],
    "editor": [("Title", "edit", (20, 20, 200, 28)), ("Body", "edit", (20, 60, 200, 60)),
               ("Save", "button", (20, 140, 80, 30)), ("Back", "button", (120, 140, 80, 30))],
    "saved": [("Back", "button", (20, 140, 80, 30))],
}


class MockDesktop(Desktop):
    def __init__(self, action_latency=0.0, render_delay=0.0, capture_latency=0.0, flake_rate=0.0,
                 seed=1, fixed_wait=0.4):
        self.real_w, self.real_h, self.scale, self.w, self.h = W, H, 1.0, W, H
        self._frame, self._dirty = None, True
        self._flock, self._glock = threading.Lock(), threading.Lock()
        self._mss = None
        self.perceiver = None
        self.guard = None
        self.action_latency, self.render_delay = action_latency, render_delay
        self.capture_latency, self.flake_rate, self.fixed_wait = capture_latency, flake_rate, fixed_wait
        self.rng = random.Random(seed)
        self.scene = "home"
        self.fields: Dict[str, str] = {"Title": "", "Body": ""}
        self.focus: Optional[str] = None
        self.notes: List[str] = []
        self.modal = False
        self._busy_until = 0.0
        self.log: List[tuple] = []
        self.dropped = 0
        self.modal_at: Optional[int] = None  # inject the modal once this many actions have happened

    # --- simulated OS ---
    @property
    def busy(self) -> bool:
        return time.monotonic() < self._busy_until

    def _go(self, scene):
        self.scene = scene
        self.focus = None
        self._busy_until = time.monotonic() + self.render_delay

    def inject_modal(self):
        self.modal = True

    def visible(self):
        if self.busy:
            return []
        if self.modal:
            return [("Later", "button", (100, 100, 80, 30)), ("Update available", "text", (60, 60, 200, 20))]
        els = list(LAYOUT[self.scene])
        if self.scene == "editor":
            for fname, val in self.fields.items():
                if val:
                    y = 20 + 30 if fname == "Title" else 125
                    els.append((f"{fname} value: {val}", "text", (230, y if fname == "Body" else 22, 80, 14)))
        if self.scene == "saved":
            els.append((f"Note saved: {self.notes[-1]}", "text", (20, 60, 260, 20)))
        if self.scene == "home":
            els.append((f"{len(self.notes)} notes", "text", (20, 80, 100, 20)))
        return els

    def _grab(self):
        if self.capture_latency:
            time.sleep(self.capture_latency)
        img = Image.new("RGB", (W, H), (240, 240, 240) if not self.busy else (200, 200, 255))
        d = ImageDraw.Draw(img)
        if self.busy:  # a spinner, like real loading UIs: the frame keeps changing until the page is ready
            x = int(time.monotonic() * 900) % 250
            d.rectangle([x, 90, x + 60, 110], fill=(0, 0, 0))
        for name, role, (x, y, w, h) in self.visible():
            d.rectangle([x, y, x + w, y + h], outline=(0, 0, 0), fill=(255, 255, 255) if role != "button" else (180, 200, 255))
            label = self.fields.get(name) or name if role == "edit" else name
            d.text((x + 4, y + 4), str(label), fill=(0, 0, 0))
        if self.modal:
            d.rectangle([40, 40, 280, 160], outline=(255, 0, 0), width=3)
        return img

    def _hit(self, x, y):
        for name, role, (ex, ey, w, h) in self.visible():
            if ex <= x <= ex + w and ey <= y <= ey + h:
                return name, role
        return None

    def click(self, x, y, button="left", double=False):
        self._dirty = True
        time.sleep(self.action_latency)
        self.log.append(("click", x, y))
        if self.modal_at is not None and len(self.log) >= self.modal_at and not self.modal and not getattr(self, "_modal_done", False):
            self.modal = self._modal_done = True
        if self.busy:
            return
        if self.rng.random() < self.flake_rate:
            self.dropped += 1
            return
        hit = self._hit(x, y)
        if not hit:
            return
        name, role = hit
        if name == "Later":
            self.modal = False
        elif name == "New note":
            self.fields = {"Title": "", "Body": ""}
            self._go("editor")
        elif role == "edit":
            self.focus = name
        elif name == "Save" and self.fields["Title"]:
            self.notes.append(self.fields["Title"])
            self._go("saved")
        elif name == "Back":
            self._go("home")

    def type_text(self, text):
        self._dirty = True
        time.sleep(self.action_latency)
        self.log.append(("type", text))
        if self.scene == "editor" and self.focus and not self.busy and not self.modal:
            self.fields[self.focus] += text

    def key(self, combo):
        self._dirty = True
        time.sleep(self.action_latency)
        self.log.append(("key", combo))
        if combo in ("ctrl+a", "command+a"):
            self._selected = True
        if combo == "ctrl+a" and self.scene == "editor" and self.focus:
            self.fields[self.focus] = ""  # select-all then type replaces; modelled as clear

    def move(self, x, y):
        self._dirty = True

    def drag(self, *a):
        self._dirty = True

    def scroll(self, amount, x=None, y=None):
        self._dirty = True

    def wait(self, seconds):
        time.sleep(min(float(seconds), 10))


class MockA11y(Provider):
    name = "mock-a11y"

    def __init__(self, desktop: MockDesktop):
        self.d = desktop

    def elements(self, desktop):
        return [Element(n, r, x, y, w, h, "a11y", focused=(self.d.focus == n) if r == "edit" else None)
                for n, r, (x, y, w, h) in self.d.visible()]
