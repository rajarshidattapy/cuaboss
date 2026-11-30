"""Desktop backend: screenshot + mouse + keyboard. Coordinates are in screenshot space."""
import base64
import io
import time

MAX_W = 1280


class Desktop:
    def __init__(self):
        import pyautogui  # imported lazily so the server can start headless for tests

        pyautogui.FAILSAFE = True  # slam mouse into a screen corner to abort
        pyautogui.PAUSE = 0.05
        self.pg = pyautogui
        self.real_w, self.real_h = pyautogui.size()
        self.scale = min(1.0, MAX_W / self.real_w)
        self.w, self.h = int(self.real_w * self.scale), int(self.real_h * self.scale)

    def _xy(self, x, y):
        return int(x / self.scale), int(y / self.scale)

    def screenshot_png(self) -> bytes:
        img = self.pg.screenshot().convert("RGB")
        if self.scale < 1.0:
            img = img.resize((self.w, self.h))
        buf = io.BytesIO()
        img.save(buf, "PNG", optimize=True)
        return buf.getvalue()

    def screenshot_b64(self) -> str:
        return base64.b64encode(self.screenshot_png()).decode()

    def screen_size(self):
        return {"width": self.w, "height": self.h}

    def click(self, x, y, button="left", double=False):
        rx, ry = self._xy(x, y)
        self.pg.click(rx, ry, clicks=2 if double else 1, button=button)

    def move(self, x, y):
        self.pg.moveTo(*self._xy(x, y), duration=0.15)

    def drag(self, x1, y1, x2, y2):
        self.pg.moveTo(*self._xy(x1, y1))
        self.pg.dragTo(*self._xy(x2, y2), duration=0.4, button="left")

    def type_text(self, text):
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
        keys = [k.strip().lower() for k in combo.split("+") if k.strip()]
        if len(keys) == 1:
            self.pg.press(keys[0])
        else:
            self.pg.hotkey(*keys)

    def scroll(self, amount, x=None, y=None):
        if x is not None and y is not None:
            self.pg.moveTo(*self._xy(x, y))
        self.pg.scroll(int(amount))

    def wait(self, seconds):
        time.sleep(min(float(seconds), 10))
