"""Open a public HTTPS tunnel to the local server. Tries cloudflared (no account), then ngrok."""
import re
import shutil
import subprocess
import threading
import time


def start(port, timeout=40):
    """Returns (public_https_url, process) or (None, None)."""
    if shutil.which("cloudflared"):
        p = subprocess.Popen(["cloudflared", "tunnel", "--no-autoupdate", "--url", f"http://127.0.0.1:{port}"],
                             stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
        found = []

        def pump():
            for line in p.stdout:
                m = re.search(r"https://[a-z0-9-]+\.trycloudflare\.com", line)
                if m and not found:
                    found.append(m.group(0))
        threading.Thread(target=pump, daemon=True).start()
        end = time.time() + timeout
        while time.time() < end and not found and p.poll() is None:
            time.sleep(0.3)
        if found:
            return found[0], p
        p.terminate()
    if shutil.which("ngrok"):
        p = subprocess.Popen(["ngrok", "http", str(port), "--log=stdout", "--log-format=json"],
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        import json
        import urllib.request
        end = time.time() + timeout
        while time.time() < end:
            try:
                with urllib.request.urlopen("http://127.0.0.1:4040/api/tunnels", timeout=2) as r:
                    for t in json.load(r)["tunnels"]:
                        if t["public_url"].startswith("https://"):
                            return t["public_url"], p
            except Exception:
                time.sleep(0.5)
        p.terminate()
    return None, None
