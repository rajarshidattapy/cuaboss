"""Desktop backend: screenshot + mouse + keyboard. Coordinates are in screenshot space."""
import base64
import io
import os
import threading
import time

from .metrics import GLOBAL as METRICS

MAX_W = int(os.environ.get("CUABOSS_MAX_W", "1280"))
SIG_SIZE = (64, 40)
FRAME_TTL = 0.25  # a frame captured by settle() this recently is reused for the response screenshot


def frame_diff(a, b) -> float:
    """Mean absolute difference between two frame signatures (0..255). Cursor blinks score ~0."""
    if a is None or b is None or len(a) != len(b):
        return 255.0
    return sum(abs(x - y) for x, y in zip(a, b)) / max(1, len(a))


def image_signature(img) -> bytes:
    from PIL import Image
    return img.convert("L").resize(SIG_SIZE, Image.BOX).tobytes()


class Desktop:
    metrics = METRICS  # replace per instance to collect metrics separately

    def __init__(self):
        import pyautogui  # imported lazily so the server can start headless for tests

        pyautogui.FAILSAFE = True  # slam mouse into a screen corner to abort
        pyautogui.PAUSE = 0.05
        self.pg = pyautogui
        self.real_w, self.real_h = pyautogui.size()
        self._frame = None  # (monotonic_time, PIL image at screenshot scale)
        self._dirty = True
        self._flock = threading.Lock()
        self._glock = threading.Lock()  # capture backends are not thread safe
        self._mss = None
        self.perceiver = None  # set by the CLI; semantic tools use it when present
        try:
            import mss  # optional fast capture backend
            self._mss = mss.mss()
        except Exception:
            pass
        self.scale = min(1.0, MAX_W / self.real_w)
        self.w, self.h = int(self.real_w * self.scale), int(self.real_h * self.scale)

    def _xy(self, x, y):
        return int(x / self.scale), int(y / self.scale)

    def _grab(self):
        from PIL import Image
        if self._mss is not None:
            try:
                raw = self._mss.grab(self._mss.monitors[1])
                img = Image.frombytes("RGB", raw.size, raw.bgra, "raw", "BGRX")
            except Exception:
                img = self.pg.screenshot().convert("RGB")
        else:
            img = self.pg.screenshot().convert("RGB")
        if self.scale < 1.0:
            img = img.resize((self.w, self.h), Image.BILINEAR)
        return img

    def capture(self, max_age: float = 0.0):
        """Capture (or reuse a very recent) frame at screenshot scale."""
        with self._flock:
            if max_age and self._frame and not self._dirty and time.monotonic() - self._frame[0] <= max_age:
                self.metrics.incr("screenshot_reused")
                return self._frame[1]
        with self.metrics.timer("capture"), self._glock:
            img = self._grab()
        with self._flock:
            self._frame, self._dirty = (time.monotonic(), img), False
        return img

    def screenshot_image(self):
        return self.capture()

    def screenshot_png(self, max_age: float = 0.0) -> bytes:
        img = self.capture(max_age)
        with self.metrics.timer("encode"):
            buf = io.BytesIO()
            img.save(buf, "PNG", compress_level=1)  # optimize=True cost ~5x more CPU for ~10% fewer bytes
        return buf.getvalue()

    def screenshot_b64(self, max_age: float = 0.0) -> str:
        return base64.b64encode(self.screenshot_png(max_age)).decode()

    def frame_signature(self) -> bytes:
        return image_signature(self.capture())

    frame_diff = staticmethod(frame_diff)

    def settle(self, timeout: float = 3.0, min_wait: float = 0.06, interval: float = 0.05,
               stable_frames: int = 2, threshold: float = 0.6) -> bool:
        """Adaptive wait: return as soon as the screen stops changing instead of sleeping a fixed time.
        True if it settled, False if it hit the timeout (a perpetually animating screen)."""
        t0 = time.monotonic()
        time.sleep(min_wait)
        prev, stable, delay = None, 0, interval
        while True:
            sig = image_signature(self.capture())
            if prev is not None and frame_diff(prev, sig) < threshold:
                stable += 1
                if stable >= stable_frames - 1:
                    self.metrics.observe("settle", time.monotonic() - t0)
                    return True
            else:
                stable = 0
            prev = sig
            if time.monotonic() - t0 >= timeout:
                self.metrics.observe("settle", time.monotonic() - t0)
                return False
            time.sleep(delay)
            delay = min(delay * 1.4, 0.25)

    def mark_dirty(self):
        self._dirty = True

    def screen_size(self):
        return {"width": self.w, "height": self.h}

    def click(self, x, y, button="left", double=False):
        self._dirty = True
        rx, ry = self._xy(x, y)
        self.pg.click(rx, ry, clicks=2 if double else 1, button=button)

    def move(self, x, y):
        self._dirty = True
        self.pg.moveTo(*self._xy(x, y), duration=0.15)

    def drag(self, x1, y1, x2, y2):
        self._dirty = True
        self.pg.moveTo(*self._xy(x1, y1))
        self.pg.dragTo(*self._xy(x2, y2), duration=0.4, button="left")

    def type_text(self, text):
        self._dirty = True
        # pyautogui.write drops non-ASCII; fall back to clipboard paste for those
        if text.isascii():
            self.pg.write(text, interval=0.01)
        else:
            import subprocess, sys
            if sys.platform == "darwin":
                subprocess.run(["pbcopy"], input=text.encode(), check=True)
                self.pg.hotkey("command", "v")
            elif sys.platform.startswith("win"):
                subprocess.run(["clip"], input=text.encode("utf-16"), check=True)
                self.pg.hotkey("ctrl", "v")
            else:
                subprocess.run(["xclip", "-selection", "clipboard"], input=text.encode(), check=True)
                self.pg.hotkey("ctrl", "v")

    def key(self, combo):
        self._dirty = True
        keys = [k.strip().lower() for k in combo.split("+") if k.strip()]
        if len(keys) == 1:
            self.pg.press(keys[0])
        else:
            self.pg.hotkey(*keys)

    def scroll(self, amount, x=None, y=None):
        self._dirty = True
        if x is not None and y is not None:
            self.pg.moveTo(*self._xy(x, y))
        self.pg.scroll(int(amount))

    def wait(self, seconds):
        time.sleep(min(float(seconds), 10))


class FrameStream:
    """Background capture so the next screenshot is already waiting while a model is thinking.
    start() before an LLM call, latest() after it: the image is at most `interval` seconds old."""

    def __init__(self, desktop, interval: float = 0.2):
        self.desktop, self.interval = desktop, interval
        self._stop = threading.Event()
        self._thread = None
        self._img = None
        self._t = 0.0

    def start(self):
        if self._thread and self._thread.is_alive():
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self._run, daemon=True)
        self._thread.start()

    def _run(self):
        while not self._stop.is_set():
            try:
                self._img, self._t = self.desktop.capture(), time.monotonic()
            except Exception:
                pass
            self._stop.wait(self.interval)

    def latest(self, max_age: float = 1.0):
        if self._img is not None and time.monotonic() - self._t <= max_age:
            return self._img
        return self.desktop.capture()

    def stop(self):
        self._stop.set()
