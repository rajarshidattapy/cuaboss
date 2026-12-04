import time

from cuaboss.desktop import FrameStream, frame_diff
from cuaboss.mock import MockDesktop


def test_settle_returns_fast_when_stable():
    d = MockDesktop()
    t0 = time.monotonic()
    assert d.settle()
    assert time.monotonic() - t0 < 0.4


def test_settle_waits_for_render_then_returns():
    d = MockDesktop(render_delay=0.3)
    d.click(70, 35)  # New note -> busy for 0.3s
    t0 = time.monotonic()
    assert d.settle()
    el = time.monotonic() - t0
    assert 0.2 < el < 1.0 and not d.busy and d.scene == "editor"


def test_settle_gives_up_on_perpetual_animation():
    d = MockDesktop()
    n = {"i": 0}
    orig = d._grab

    def noisy():
        n["i"] += 1
        img = orig()
        img.paste((n["i"] * 37 % 255, 0, 0), (0, 0, 320, 100))
        return img
    d._grab = noisy
    assert d.settle(timeout=0.4) is False


def test_screenshot_reuse_after_settle_skips_capture():
    d = MockDesktop(capture_latency=0.05)
    d.settle()
    t0 = time.monotonic()
    d.screenshot_b64(max_age=1.0)
    assert time.monotonic() - t0 < 0.04  # no new capture
    d.click(70, 35)  # action dirties the frame
    t0 = time.monotonic()
    d.screenshot_b64(max_age=1.0)
    assert time.monotonic() - t0 >= 0.04


def test_frame_diff_ignores_nothing_and_flags_change():
    d = MockDesktop()
    a = d.frame_signature()
    assert frame_diff(a, d.frame_signature()) == 0
    d.click(70, 35)
    d.settle()
    assert frame_diff(a, d.frame_signature()) > 0.5


def test_frame_stream_serves_recent_frame():
    d = MockDesktop()
    fs = FrameStream(d, interval=0.02)
    fs.start()
    time.sleep(0.1)
    assert fs.latest(1.0) is not None
    fs.stop()
