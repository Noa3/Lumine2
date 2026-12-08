"""End-to-end smoke test of the Windows client against a stand-in game and model.

It runs the real client (run.py) unchanged:

* a scripted model server (this process) answers /health, /reset and
  /v1/chat/completions with fixed actions and inspects every frame it receives;
* a plain Win32 window (target_window.py), started from a copy of pythonw.exe
  named lumine_smoke_target.exe, stands in for the game and logs the keyboard
  and mouse messages it receives.

Scenarios:
  attach   --process-name attach, window crop, keys, clicks and mouse movement
  nocrop   --no-crop-window captures the whole monitor
  hotkey   --max-steps 0, stopped from outside with Ctrl+F12

Usage (from the repository root, with the client's own Python):
  client\\.venv\\Scripts\\python.exe smoke.py --client client --out smoke-out
Exit code 0 means every check passed; smoke-out/summary.json has the details.
"""

import argparse
import base64
import ctypes
from ctypes import wintypes
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import platform
import shutil
import statistics
import subprocess
import sys
import threading
import time

import cv2
import numpy as np

HERE = Path(__file__).resolve().parent
TARGET_EXE = "lumine_smoke_target.exe"
TARGET_TITLE = "Lumine smoke target"
TARGET_COLOUR = 0xFF00FF  # magenta, rare on a desktop
TARGET_SIZE = (640, 480)

user32 = ctypes.WinDLL("user32", use_last_error=True)
VK_CONTROL, VK_F12, VK_MENU, VK_W, VK_LBUTTON = 0x11, 0x7B, 0x12, 0x57, 0x01
KEYEVENTF_KEYUP = 0x0002

ACTIONS = [
    "<|action_start|>60 30 0<|action_sep|> W<|action_sep|> W<|action_sep|> LMB"
    "<|action_sep|><|action_sep|><|action_sep|><|action_end|>",
    "<|action_start|>-60 -30 0<|action_sep|> W<|action_sep|><|action_sep|> LMB"
    "<|action_sep|><|action_sep|><|action_sep|><|action_end|>",
]


class ModelServer:
    """Scripted instant-mode server; records what each request carried."""

    def __init__(self, out_dir):
        self.out_dir = out_dir
        self.lock = threading.Lock()
        self.scenario = None
        self.records = []
        self.resets = 0
        server = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *_):
                pass

            def _json(self, payload, status=200):
                body = json.dumps(payload).encode()
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def do_GET(self):
                if self.path.rstrip("/") == "/health":
                    self._json({"reasoning": False, "force_thinking_steps": 0,
                                "action_window_frames": 4, "max_len": 32768})
                else:
                    self._json({"error": "not found"}, 404)

            def do_POST(self):
                length = int(self.headers.get("Content-Length") or 0)
                data = self.rfile.read(length)
                if self.path.rstrip("/") == "/reset":
                    with server.lock:
                        server.resets += 1
                    self._json({"ok": True})
                    return
                if not self.path.rstrip("/").endswith("/chat/completions"):
                    self._json({"error": "not found"}, 404)
                    return
                index = server.observe(json.loads(data))
                self._json({"choices": [{"message": {"role": "assistant",
                                                     "content": ACTIONS[index % 2]}}]})

        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.httpd.server_address[1]}"
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()

    def observe(self, payload):
        image = None
        for message in reversed(payload.get("messages", [])):
            content = message.get("content")
            if isinstance(content, list):
                for part in content:
                    if part.get("type") == "image_url":
                        url = part["image_url"]
                        url = url["url"] if isinstance(url, dict) else url
                        image = url.split(",", 1)[1]
                if image:
                    break
        record = {"scenario": self.scenario, "received": time.time()}
        if image:
            frame = cv2.imdecode(np.frombuffer(base64.b64decode(image), np.uint8),
                                 cv2.IMREAD_COLOR)
            b, g, r = TARGET_COLOUR & 255, (TARGET_COLOUR >> 8) & 255, TARGET_COLOUR >> 16
            close = np.all(np.abs(frame.astype(int) - (b, g, r)) < 40, axis=2)
            record.update(width=int(frame.shape[1]), height=int(frame.shape[0]),
                          target_fraction=round(float(close.mean()), 4),
                          mean_bgr=[round(float(v), 1) for v in frame.mean(axis=(0, 1))])
        with self.lock:
            index = sum(1 for item in self.records if item["scenario"] == self.scenario)
            record["index"] = index
            self.records.append(record)
        if image and index in (0, 2):
            (self.out_dir / f"{self.scenario}-frame{index}.jpg").write_bytes(
                base64.b64decode(image))
        return index

    def count(self, scenario):
        with self.lock:
            return sum(1 for item in self.records if item["scenario"] == scenario)

    def fractions(self, scenario):
        with self.lock:
            return [item["target_fraction"] for item in self.records
                    if item["scenario"] == scenario and "target_fraction" in item]


def find_window(title):
    found = []

    @ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    def collect(hwnd, _):
        buffer = ctypes.create_unicode_buffer(256)
        user32.GetWindowTextW(hwnd, buffer, 256)
        if buffer.value == title and user32.IsWindowVisible(hwnd):
            found.append(hwnd)
        return True

    user32.EnumWindows(collect, 0)
    return found[0] if found else None


def key(vk, down):
    user32.keybd_event(vk, 0, 0 if down else KEYEVENTF_KEYUP, 0)


def force_foreground(hwnd):
    """Tap Alt first: Windows then lets a background process set the foreground."""
    key(VK_MENU, True)
    key(VK_MENU, False)
    user32.ShowWindow(hwnd, 9)  # SW_RESTORE
    user32.SetForegroundWindow(hwnd)
    time.sleep(0.3)
    return user32.GetForegroundWindow() == hwnd


def centre_pointer(hwnd):
    class RECT(ctypes.Structure):
        _fields_ = [("left", ctypes.c_long), ("top", ctypes.c_long),
                    ("right", ctypes.c_long), ("bottom", ctypes.c_long)]
    rect = RECT()
    user32.GetWindowRect(hwnd, ctypes.byref(rect))
    user32.SetCursorPos((rect.left + rect.right) // 2, (rect.top + rect.bottom) // 2)


def held(vk):
    return bool(user32.GetAsyncKeyState(vk) & 0x8000)


class Checks:
    def __init__(self):
        self.items = []

    def __call__(self, scenario, name, ok, detail: object = ""):
        self.items.append({"scenario": scenario, "check": name, "ok": bool(ok),
                           "detail": str(detail)})
        print(f"[{'PASS' if ok else 'FAIL'}] {scenario}: {name} {detail}", flush=True)

    @property
    def passed(self):
        return all(item["ok"] for item in self.items)


def read_events(path):
    if not path.exists():
        return []
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line]


def start_target(out_dir, name, *, animate=False):
    base = Path(getattr(sys, "_base_executable", sys.executable)).parent
    pythonw = base / "pythonw.exe"
    exe = base / TARGET_EXE
    if not exe.exists():
        shutil.copy2(pythonw, exe)
    log = out_dir / f"{name}-target.jsonl"
    process = subprocess.Popen([str(exe), str(HERE / "target_window.py"), str(log),
                                TARGET_TITLE, str(TARGET_SIZE[0]), str(TARGET_SIZE[1]),
                                f"{TARGET_COLOUR:06X}", "animate" if animate else "static"])
    deadline = time.monotonic() + 20
    while time.monotonic() < deadline:
        hwnd = find_window(TARGET_TITLE)
        if hwnd:
            return process, hwnd, log
        time.sleep(0.2)
    process.kill()
    raise RuntimeError("the target window did not appear")


def run_client(args, server, name, extra, *, max_steps, timeout, during=None,
               target=("--process-name", TARGET_EXE), stdin=subprocess.DEVNULL):
    log_path = args.out / f"{name}-execution.jsonl"
    command = [sys.executable, "run.py", "--game", "genshin_impact_en",
               "--instruction", "Windows smoke test", *target,
               "--start-delay", "1", "--max-steps", str(max_steps),
               "--model-api-url", server.url, "--execution-data-path", str(log_path), *extra]
    output = (args.out / f"{name}-client.log").open("w", encoding="utf-8")
    process = subprocess.Popen(command, cwd=args.client, stdout=output,
                               stderr=subprocess.STDOUT, stdin=stdin,
                               env={**os.environ, "PYTHONUNBUFFERED": "1"})
    try:
        if during is not None:
            during(process)
        code = process.wait(timeout=timeout)
    except subprocess.TimeoutExpired:
        process.kill()
        code = "timeout"
    finally:
        output.close()
    text = (args.out / f"{name}-client.log").read_text(encoding="utf-8", errors="replace")
    lines = (log_path.read_text(encoding="utf-8").splitlines() if log_path.exists() else [])
    return code, text, lines


def scenario(args, server, checks, name, extra, *, max_steps, timeout=120, during=None,
             by_window_id=False, stdin=subprocess.DEVNULL):
    print(f"--- scenario {name} ---", flush=True)
    server.scenario = name
    process, hwnd, events_path = start_target(args.out, name)
    try:
        centre_pointer(hwnd)
        checks(name, "target window is in the foreground", force_foreground(hwnd))
        options = {"target": ("--window-id", hex(hwnd))} if by_window_id else {}
        code, text, lines = run_client(args, server, name, extra, max_steps=max_steps,
                                       timeout=timeout, during=during, stdin=stdin, **options)
        time.sleep(0.5)
        events = read_events(events_path)
        return code, text, lines, events
    finally:
        checks(name, "no key or button is held after exit",
               not any(held(vk) for vk in (VK_W, VK_LBUTTON, VK_CONTROL, VK_F12)))
        process.kill()
        process.wait(timeout=10)


def check_input(checks, name, events):
    counts = {}
    for event in events:
        kind = event["event"]
        if kind in ("keydown", "keyup"):
            kind = f"{kind}:{event['vk']:#x}"
        counts[kind] = counts.get(kind, 0) + 1
    checks(name, "W pressed and released in the target",
           counts.get(f"keydown:{VK_W:#x}", 0) >= 1 and counts.get(f"keyup:{VK_W:#x}", 0) >= 1,
           {k: v for k, v in counts.items() if k.startswith("key")})
    checks(name, "left click reached the target",
           counts.get("lbuttondown", 0) >= 1 and counts.get("lbuttonup", 0) >= 1,
           f"down={counts.get('lbuttondown', 0)} up={counts.get('lbuttonup', 0)}")
    checks(name, "relative mouse movement reached the target",
           counts.get("mousemove", 0) >= 2, f"moves={counts.get('mousemove', 0)}")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--client", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--only", nargs="*", default=None)
    args = parser.parse_args()
    args.client, args.out = args.client.resolve(), args.out.resolve()
    args.out.mkdir(parents=True, exist_ok=True)
    checks = Checks()
    server = ModelServer(args.out)
    screen = (user32.GetSystemMetrics(0), user32.GetSystemMetrics(1))
    environment = {"platform": platform.platform(), "python": sys.version,
                   "screen": screen, "server": server.url}
    print(json.dumps(environment), flush=True)
    wanted = set(args.only) if args.only else {"attach", "nocrop", "hotkey", "launcher"}
    usage = subprocess.run([sys.executable, "run.py", "--help"], cwd=args.client,
                           capture_output=True, text=True).stdout
    launcher_options = "--window-id" in usage and "--stop-on-stdin-close" in usage

    if "attach" in wanted:
        steps = 8
        code, text, lines, events = scenario(args, server, checks, "attach", [],
                                             max_steps=steps)
        checks("attach", "client exits with code 0", code == 0, code)
        checks("attach", "attached by process name", f"Attached to {TARGET_EXE}" in text)
        checks("attach", "every step reached the model server",
               server.count("attach") >= steps, server.count("attach"))
        checks("attach", "execution log has every step", len(lines) >= steps, len(lines))
        fractions = server.fractions("attach")
        checks("attach", "frames show the cropped target window",
               fractions and statistics.median(fractions) >= 0.85, fractions)
        check_input(checks, "attach", events)

    if "nocrop" in wanted:
        code, text, lines, events = scenario(args, server, checks, "nocrop",
                                             ["--no-crop-window"], max_steps=3)
        checks("nocrop", "client exits with code 0", code == 0, code)
        fractions = server.fractions("nocrop")
        expected = TARGET_SIZE[0] * TARGET_SIZE[1] / (screen[0] * screen[1])
        checks("nocrop", "frames show the whole monitor, target included",
               fractions and 0.03 <= statistics.median(fractions) <= 0.8,
               f"{fractions} (window/screen area {expected:.2f})")

    if "hotkey" in wanted:
        def press_stop(process):
            deadline = time.monotonic() + 60
            while server.count("hotkey") < 3 and time.monotonic() < deadline:
                if process.poll() is not None:
                    return
                time.sleep(0.1)
            key(VK_CONTROL, True)
            key(VK_F12, True)
            time.sleep(0.3)
            key(VK_F12, False)
            key(VK_CONTROL, False)

        code, text, lines, events = scenario(args, server, checks, "hotkey", [],
                                             max_steps=0, timeout=90, during=press_stop)
        checks("hotkey", "Ctrl+F12 stops an unlimited run", code == 0 and "Stopped." in text,
               code)
        checks("hotkey", "it ran before the stop", server.count("hotkey") >= 3,
               server.count("hotkey"))

    if "launcher" in wanted and not launcher_options:
        print("--- scenario launcher skipped: this client has no --window-id / "
              "--stop-on-stdin-close ---", flush=True)
    elif "launcher" in wanted:
        # What a launcher does: name the window by its handle, keep the client's
        # standard input open, and close it to stop the run.
        def close_input(process):
            deadline = time.monotonic() + 60
            while server.count("launcher") < 4 and time.monotonic() < deadline:
                if process.poll() is not None:
                    return
                time.sleep(0.1)
            process.stdin.close()

        code, text, lines, events = scenario(
            args, server, checks, "launcher", ["--stop-on-stdin-close"], max_steps=0,
            timeout=90, during=close_input, by_window_id=True, stdin=subprocess.PIPE)
        checks("launcher", "attached by window id", "Attached to window 0x" in text)
        checks("launcher", "it ran before the stop", server.count("launcher") >= 4,
               server.count("launcher"))
        checks("launcher", "closing standard input stops an unlimited run",
               code == 0 and "Stopped." in text, code)
        fractions = server.fractions("launcher")
        checks("launcher", "frames show the cropped target window",
               fractions and statistics.median(fractions) >= 0.85, fractions)
        check_input(checks, "launcher", events)

    summary = {"environment": environment, "passed": checks.passed, "checks": checks.items,
               "requests": server.records, "resets": server.resets}
    (args.out / "summary.json").write_text(json.dumps(summary, indent=2), encoding="utf-8")
    report = os.environ.get("GITHUB_STEP_SUMMARY")
    if report:
        with open(report, "a", encoding="utf-8") as fout:
            fout.write(f"### Windows smoke: {'passed' if checks.passed else 'FAILED'}\n\n")
            fout.write(f"`{environment['platform']}`, screen {screen[0]}x{screen[1]}\n\n")
            fout.write("| Scenario | Check | Result | Detail |\n|---|---|---|---|\n")
            for item in checks.items:
                detail = item["detail"].replace("|", "\\|")[:200]
                fout.write(f"| {item['scenario']} | {item['check']} | "
                           f"{'pass' if item['ok'] else '**FAIL**'} | {detail} |\n")
    print("ALL CHECKS PASSED" if checks.passed else "SOME CHECKS FAILED", flush=True)
    return 0 if checks.passed else 1


if __name__ == "__main__":
    sys.exit(main())
