"""Perception: accessibility trees (UIA / AX / AT-SPI), OCR and visual grounding (OmniParser).

Every provider returns Elements in *screenshot space* so they plug straight into click/drag.
The Perceiver merges providers (accessibility first, OCR and vision fill gaps) and answers
semantic queries like find("Save button") so the model never has to guess coordinates.
"""
from __future__ import annotations

import base64
import difflib
import json
import re
import sys
import time
import urllib.request
from dataclasses import dataclass, field
from typing import Callable, Dict, List, Optional

from .metrics import GLOBAL as METRICS

SOURCE_RANK = {"a11y": 3, "ocr": 2, "vision": 1}
INTERACTIVE_ROLES = {"button", "link", "menuitem", "checkbox", "radiobutton", "edit", "textbox", "combobox",
                     "tab", "tabitem", "listitem", "text field", "push button", "entry", "icon", "toggle"}


@dataclass
class Element:
    name: str
    role: str
    x: int
    y: int
    w: int
    h: int
    source: str = "a11y"
    confidence: float = 1.0
    enabled: bool = True
    app: str = ""
    id: int = 0
    focused: Optional[bool] = None  # keyboard focus when the backend exposes it

    @property
    def center(self):
        return self.x + self.w // 2, self.y + self.h // 2

    def to_dict(self) -> dict:
        cx, cy = self.center
        return {"id": self.id, "name": self.name, "role": self.role, "x": cx, "y": cy,
                "box": [self.x, self.y, self.w, self.h], "source": self.source,
                "enabled": self.enabled, "app": self.app, "focused": self.focused}


def iou(a: Element, b: Element) -> float:
    x1, y1 = max(a.x, b.x), max(a.y, b.y)
    x2, y2 = min(a.x + a.w, b.x + b.w), min(a.y + a.h, b.y + b.h)
    inter = max(0, x2 - x1) * max(0, y2 - y1)
    union = a.w * a.h + b.w * b.h - inter
    return inter / union if union > 0 else 0.0


def _norm(s: str) -> str:
    return re.sub(r"[^a-z0-9 ]+", " ", (s or "").lower()).strip()


_FILLER = {"the", "a", "an", "button", "icon", "field", "box", "link", "tab", "menu", "item", "of", "to"}


def score(query: str, el: Element, role: Optional[str] = None) -> float:
    q, n = _norm(query), _norm(el.name)
    if not n:
        return 0.0
    if role and role.lower() not in el.role.lower():
        return 0.0
    if q == n:
        base = 1.0
    else:
        qt = [t for t in q.split() if t not in _FILLER] or q.split()
        nt = n.split()
        overlap = sum(1 for t in qt if t in nt) / max(1, len(qt))
        ratio = difflib.SequenceMatcher(None, q, n).ratio()
        base = max(overlap * 0.9 if overlap else 0.0, ratio * 0.85)
        if q in n or n in q:
            base = max(base, 0.88)
        # role words in the query ("save button") should agree with the element's role
        for word in ("button", "link", "tab", "field", "checkbox", "menu"):
            if word in q.split() and word in el.role.lower():
                base = min(1.0, base + 0.05)
    base *= 0.85 + 0.05 * SOURCE_RANK.get(el.source, 1)  # prefer accessibility over pixels
    if not el.enabled:
        base *= 0.7
    return base * (0.7 + 0.3 * el.confidence)


# --- providers ----------------------------------------------------------------------------------

class Provider:
    name = "base"
    source = "a11y"

    def available(self) -> bool:
        return True

    def elements(self, desktop) -> List[Element]:
        raise NotImplementedError


def _to_shot(desktop, x, y, w, h):
    s = getattr(desktop, "scale", 1.0)
    return int(x * s), int(y * s), max(1, int(w * s)), max(1, int(h * s))


class UIAProvider(Provider):
    """Windows UI Automation via the `uiautomation` package (pip install uiautomation)."""
    name = "uia"

    def __init__(self, max_nodes=400, max_depth=12):
        self.max_nodes, self.max_depth = max_nodes, max_depth

    def available(self):
        if not sys.platform.startswith("win"):
            return False
        try:
            import uiautomation  # noqa: F401
            return True
        except ImportError:
            return False

    def elements(self, desktop):
        import uiautomation as auto
        out: List[Element] = []
        root = auto.GetForegroundControl()
        app = getattr(root, "Name", "") or ""

        def walk(c, depth):
            if len(out) >= self.max_nodes or depth > self.max_depth:
                return
            try:
                r = c.BoundingRectangle
                w, h = r.right - r.left, r.bottom - r.top
                name = c.Name or c.AutomationId or ""
                if w > 0 and h > 0 and name and not c.IsOffscreen:
                    x, y, w, h = _to_shot(desktop, r.left, r.top, w, h)
                    role = (c.ControlTypeName or "").replace("Control", "").lower()
                    out.append(Element(name, role, x, y, w, h, "a11y", 1.0, bool(c.IsEnabled), app,
                                       focused=bool(c.HasKeyboardFocus)))
                for ch in c.GetChildren():
                    walk(ch, depth + 1)
            except Exception:
                return

        walk(root, 0)
        return out


class AXProvider(Provider):
    """macOS Accessibility (AX) through pyobjc. Needs Accessibility permission for the terminal."""
    name = "ax"

    def __init__(self, max_nodes=400, max_depth=10):
        self.max_nodes, self.max_depth = max_nodes, max_depth

    def available(self):
        if sys.platform != "darwin":
            return False
        try:
            import ApplicationServices  # noqa: F401
            import AppKit  # noqa: F401
            return True
        except ImportError:
            return False

    def elements(self, desktop):
        import AppKit
        from ApplicationServices import (AXUIElementCreateApplication, AXUIElementCopyAttributeValue,
                                         AXValueGetValue, kAXValueCGPointType, kAXValueCGSizeType)
        out: List[Element] = []
        front = AppKit.NSWorkspace.sharedWorkspace().frontmostApplication()
        app = front.localizedName() or ""
        root = AXUIElementCreateApplication(front.processIdentifier())

        def attr(el, name):
            err, val = AXUIElementCopyAttributeValue(el, name, None)
            return val if err == 0 else None

        def walk(el, depth):
            if len(out) >= self.max_nodes or depth > self.max_depth:
                return
            name = attr(el, "AXTitle") or attr(el, "AXDescription") or attr(el, "AXValue") or ""
            role = (attr(el, "AXRole") or "").replace("AX", "").lower()
            pos, size = attr(el, "AXPosition"), attr(el, "AXSize")
            if name and pos is not None and size is not None and isinstance(name, str):
                _, p = AXValueGetValue(pos, kAXValueCGPointType, None)
                _, s = AXValueGetValue(size, kAXValueCGSizeType, None)
                x, y, w, h = _to_shot(desktop, p.x, p.y, s.width, s.height)
                if w > 1 and h > 1:
                    out.append(Element(name, role, x, y, w, h, "a11y", 1.0, bool(attr(el, "AXEnabled") is not False), app,
                                       focused=bool(attr(el, "AXFocused"))))
            for ch in attr(el, "AXChildren") or []:
                walk(ch, depth + 1)

        walk(root, 0)
        return out


class ATSPIProvider(Provider):
    """Linux AT-SPI through pyatspi (apt install python3-pyatspi). Needs a11y enabled in the session."""
    name = "atspi"

    def __init__(self, max_nodes=400, max_depth=12):
        self.max_nodes, self.max_depth = max_nodes, max_depth

    def available(self):
        if not sys.platform.startswith("linux"):
            return False
        try:
            import pyatspi  # noqa: F401
            return True
        except ImportError:
            return False

    def elements(self, desktop):
        import pyatspi
        out: List[Element] = []

        def walk(node, depth, app):
            if len(out) >= self.max_nodes or depth > self.max_depth:
                return
            try:
                st = node.getState()
                if st.contains(pyatspi.STATE_SHOWING) and node.name:
                    ext = node.queryComponent().getExtents(pyatspi.DESKTOP_COORDS)
                    if ext.width > 0 and ext.height > 0:
                        x, y, w, h = _to_shot(desktop, ext.x, ext.y, ext.width, ext.height)
                        out.append(Element(node.name, node.getRoleName(), x, y, w, h, "a11y", 1.0,
                                           st.contains(pyatspi.STATE_ENABLED), app,
                                           focused=st.contains(pyatspi.STATE_FOCUSED)))
                for i in range(node.childCount):
                    walk(node.getChildAtIndex(i), depth + 1, app)
            except Exception:
                return

        desk = pyatspi.Registry.getDesktop(0)
        for i in range(desk.childCount):
            appnode = desk.getChildAtIndex(i)
            for j in range(appnode.childCount):
                win = appnode.getChildAtIndex(j)
                try:
                    if win.getState().contains(pyatspi.STATE_ACTIVE):
                        walk(win, 0, appnode.name)
                except Exception:
                    continue
        return out


class OCRProvider(Provider):
    """Text boxes from pytesseract (pip install pytesseract + the tesseract binary)."""
    name = "ocr"
    source = "ocr"

    def __init__(self, min_conf=50, lang="eng"):
        self.min_conf, self.lang = min_conf, lang

    def available(self):
        try:
            import pytesseract
            pytesseract.get_tesseract_version()
            return True
        except Exception:
            return False

    def elements(self, desktop):
        import pytesseract
        img = desktop.screenshot_image()
        d = pytesseract.image_to_data(img, lang=self.lang, output_type=pytesseract.Output.DICT)
        words = []
        for i, t in enumerate(d["text"]):
            if t.strip() and float(d["conf"][i]) >= self.min_conf:
                words.append((d["block_num"][i], d["par_num"][i], d["line_num"][i], t,
                              d["left"][i], d["top"][i], d["width"][i], d["height"][i], float(d["conf"][i])))
        return group_words(words)


def group_words(words) -> List[Element]:
    """Merge OCR words into line-level boxes, splitting on large horizontal gaps."""
    lines: Dict[tuple, list] = {}
    for w in words:
        lines.setdefault(w[:3], []).append(w)
    out = []
    for ws in lines.values():
        ws.sort(key=lambda w: w[4])
        cur = [ws[0]]
        for w in ws[1:]:
            prev = cur[-1]
            if w[4] - (prev[4] + prev[6]) > max(24, prev[7] * 1.5):
                out.append(_chunk(cur))
                cur = [w]
            else:
                cur.append(w)
        out.append(_chunk(cur))
    return out


def _chunk(ws) -> Element:
    x = min(w[4] for w in ws)
    y = min(w[5] for w in ws)
    x2 = max(w[4] + w[6] for w in ws)
    y2 = max(w[5] + w[7] for w in ws)
    return Element(" ".join(w[3] for w in ws), "text", x, y, x2 - x, y2 - y, "ocr",
                   sum(w[8] for w in ws) / len(ws) / 100.0)


class OmniParserProvider(Provider):
    """Visual grounding with Microsoft OmniParser.

    Point it at any HTTP wrapper around OmniParser that accepts {"image_base64": ...} and returns
    {"elements": [{"content": str, "type": str, "bbox": [x1, y1, x2, y2]}]} with bbox normalised to 0..1
    (the shape of OmniParser's `parsed_content_list`). A python callable (image -> same list) also works,
    which is how you run OmniParser in-process.
    """
    name = "omniparser"
    source = "vision"

    def __init__(self, endpoint: Optional[str] = None, parse: Optional[Callable] = None, timeout=20.0):
        self.endpoint, self.parse, self.timeout = endpoint, parse, timeout

    def available(self):
        return bool(self.endpoint or self.parse)

    def elements(self, desktop):
        if self.parse:
            raw = self.parse(desktop.screenshot_image())
        else:
            body = json.dumps({"image_base64": base64.b64encode(desktop.screenshot_png()).decode()}).encode()
            req = urllib.request.Request(self.endpoint, body, {"Content-Type": "application/json"})
            with urllib.request.urlopen(req, timeout=self.timeout) as r:
                raw = json.load(r).get("elements", [])
        W, H = desktop.screen_size()["width"], desktop.screen_size()["height"]
        out = []
        for e in raw:
            x1, y1, x2, y2 = e["bbox"]
            out.append(Element(str(e.get("content") or e.get("type") or ""), str(e.get("type", "icon")),
                               int(x1 * W), int(y1 * H), max(1, int((x2 - x1) * W)), max(1, int((y2 - y1) * H)),
                               "vision", float(e.get("confidence", 0.8))))
        return out


def default_providers() -> List[Provider]:
    ps: List[Provider] = [UIAProvider(), AXProvider(), ATSPIProvider(), OCRProvider()]
    return [p for p in ps if p.available()]


# --- perceiver ----------------------------------------------------------------------------------

class Perceiver:
    """Merges providers, caches per screen signature, and resolves semantic queries."""

    def __init__(self, desktop, providers: Optional[List[Provider]] = None, ttl: float = 1.0,
                 merge_iou: float = 0.5, vision_fallback: bool = True):
        self.desktop = desktop
        self.providers = providers if providers is not None else default_providers()
        self.ttl, self.merge_iou, self.vision_fallback = ttl, merge_iou, vision_fallback
        self._cache: List[Element] = []
        self._cache_t = 0.0
        self._cache_sig = None
        self.errors: List[str] = []

    def refresh(self, force=False) -> List[Element]:
        now = time.monotonic()
        sig = None
        try:
            sig = self.desktop.frame_signature()
        except Exception:
            pass
        if not force and self._cache and now - self._cache_t < self.ttl:
            same = sig is not None and self._cache_sig is not None and \
                self.desktop.frame_diff(sig, self._cache_sig) < 0.5
            if same or sig is None:
                return self._cache
        with METRICS.timer("perception"):
            collected: List[Element] = []
            # cheap, semantic providers first; pixel providers only when needed
            for p in sorted(self.providers, key=lambda p: -SOURCE_RANK.get(p.source, 0)):
                if p.source == "vision" and collected and not self.vision_fallback:
                    continue
                if p.source == "vision" and len([e for e in collected if e.source == "a11y"]) > 15:
                    continue  # accessibility tree is rich enough, skip the expensive model
                try:
                    collected.extend(p.elements(self.desktop))
                except Exception as e:  # a broken provider must not break the run
                    self.errors.append(f"{p.name}: {type(e).__name__}: {e}")
        merged = self._merge(collected)
        for i, e in enumerate(merged, 1):
            e.id = i
        self._cache, self._cache_t, self._cache_sig = merged, time.monotonic(), sig
        return merged

    def _merge(self, els: List[Element]) -> List[Element]:
        els = sorted(els, key=lambda e: -SOURCE_RANK.get(e.source, 0))
        kept: List[Element] = []
        for e in els:
            dup = next((k for k in kept if iou(k, e) >= self.merge_iou), None)
            if dup is None:
                kept.append(e)
            elif not dup.name and e.name:
                dup.name = e.name
        kept.sort(key=lambda e: (e.y // 12, e.x))
        return kept

    def find(self, query: str, role: Optional[str] = None, limit: int = 5, refresh: bool = False,
             min_score: float = 0.55) -> List[Element]:
        els = self.refresh(force=refresh)
        scored = [(score(query, e, role), e) for e in els]
        scored = [(s, e) for s, e in scored if s >= min_score]
        scored.sort(key=lambda t: -t[0])
        return [e for _, e in scored[:limit]]

    def element_at(self, x: int, y: int) -> Optional[Element]:
        """Smallest known element containing the point (uses the cache, never triggers a scan)."""
        hits = [e for e in self._cache if e.x <= x <= e.x + e.w and e.y <= y <= e.y + e.h]
        return min(hits, key=lambda e: e.w * e.h) if hits else None

    def text_visible(self, text: str, refresh: bool = False) -> bool:
        t = _norm(text)
        return any(t in _norm(e.name) for e in self.refresh(force=refresh))

    def snapshot(self, max_items: int = 80, interactive_only: bool = False) -> List[dict]:
        els = self.refresh()
        if interactive_only:
            els = [e for e in els if e.role.lower() in INTERACTIVE_ROLES]
        return [e.to_dict() for e in els[:max_items]]

    def describe(self, max_items: int = 60) -> str:
        """Compact text view of the screen for LLM prompts (far cheaper than an image)."""
        rows = []
        for e in self.refresh()[:max_items]:
            cx, cy = e.center
            rows.append(f"[{e.id}] {e.role} \"{e.name[:60]}\" @({cx},{cy}){'' if e.enabled else ' disabled'}")
        return "\n".join(rows)
