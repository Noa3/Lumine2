"""End-to-end smoke test of the macOS client against a stand-in game and model.

It runs the real client (run.py) unchanged:

* a scripted model server (this process) answers /health, /reset and
  /v1/chat/completions with fixed actions and inspects every frame it receives
  (ACTIONS and ModelServer are copied verbatim from .github/windows-smoke/smoke.py
  on ci/windows-smoke);
* a plain AppKit window (appkit_target.py), started with this interpreter, stands
  in for the game and logs the keyboard and mouse events it receives, with the
  raw mouse deltas. The Tk window misses some posted moves (see PROBE.md, P5).

Scenarios:
  attach   --window-id attach, capture, keys, clicks and relative mouse movement
  hotkey   --max-steps 0, stopped from outside with Ctrl+F12

Usage (with a python that has pyobjc, numpy and OpenCV, e.g. the probe venv):
  python smoke.py --client target/client --out out/e2e
Exit code 0 means every check passed; out/e2e/summary.json has the details.
"""

import argparse
import base64
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import platform
import statistics
import subprocess
import sys
import threading
import time

import cv2
import HIServices
import numpy as np
import Quartz

HERE = Path(__file__).resolve().parent
TARGET_TITLE = "Lumine smoke target"
KVK_W, KVK_CONTROL, KVK_F12 = 0x0D, 0x3B, 0x6F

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
                                 cv2.IMREAD_COLOR).astype(int)
            # Colour-managed displays shift pure magenta: a 2x MacBook Pro display gave
            # BGR (247, 51, 234), outside a fixed +-40 around (255, 0, 255).
            b, g, r = frame[:, :, 0], frame[:, :, 1], frame[:, :, 2]
            close = (b > 170) & (r > 170) & (g < 110)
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
    events = []
    for line in path.read_text(encoding="utf-8").splitlines():
        try:
            events.append(json.loads(line))
        except ValueError:
            continue
    return events


def focused_pid():
    error, application = HIServices.AXUIElementCopyAttributeValue(
        HIServices.AXUIElementCreateSystemWide(), HIServices.kAXFocusedApplicationAttribute, None)
    if error or application is None:
        return None
    error, pid = HIServices.AXUIElementGetPid(application, None)
    return None if error else int(pid)


def bring_to_front(pid):
    """Activate through Accessibility (PROBE.md, P8), then wait for the focus."""
    application = HIServices.AXUIElementCreateApplication(pid)
    HIServices.AXUIElementSetAttributeValue(application, HIServices.kAXFrontmostAttribute, True)
    deadline = time.monotonic() + 5
    while focused_pid() != pid and time.monotonic() < deadline:
        time.sleep(0.1)
    return focused_pid() == pid


def start_target(out_dir, name):
    log = out_dir / f"{name}-target.jsonl"
    with (out_dir / f"{name}-target-output.txt").open("w") as output:
        process = subprocess.Popen([sys.executable, str(HERE / "appkit_target.py"), str(log),
                                    TARGET_TITLE], stdout=output, stderr=subprocess.STDOUT)
    option = Quartz.kCGWindowListOptionOnScreenOnly | Quartz.kCGWindowListExcludeDesktopElements
    deadline = time.monotonic() + 30
    while time.monotonic() < deadline and process.poll() is None:
        for info in Quartz.CGWindowListCopyWindowInfo(option, 0) or []:
            if info.get("kCGWindowOwnerPID") == process.pid and info.get("kCGWindowLayer", 1) == 0:
                bounds = info["kCGWindowBounds"]
                return process, int(info["kCGWindowNumber"]), log, tuple(
                    float(bounds[key]) for key in ("X", "Y", "Width", "Height"))
        time.sleep(0.25)
    process.kill()
    raise RuntimeError("the target window did not appear")


def held():
    """Keys and buttons the HID system still reports as down."""
    state = Quartz.kCGEventSourceStateHIDSystemState
    down = {name for name, code in (("W", KVK_W), ("Ctrl", KVK_CONTROL), ("F12", KVK_F12))
            if Quartz.CGEventSourceKeyState(state, code)}
    if Quartz.CGEventSourceButtonState(state, Quartz.kCGMouseButtonLeft):
        down.add("left button")
    return sorted(down)


def run_client(args, server, name, window, *, max_steps, timeout, during=None):
    log_path = args.out / f"{name}-execution.jsonl"
    command = [str(args.client / ".venv/bin/python"), "run.py", "--game", "genshin_impact_en",
               "--instruction", "macOS smoke test", "--window-id", hex(window),
               "--start-delay", "1", "--max-steps", str(max_steps),
               "--model-api-url", server.url, "--execution-data-path", str(log_path)]
    output = (args.out / f"{name}-client.log").open("w", encoding="utf-8")
    process = subprocess.Popen(command, cwd=args.client, stdout=output, stderr=subprocess.STDOUT,
                               stdin=subprocess.DEVNULL, env={**os.environ, "PYTHONUNBUFFERED": "1"})
    stopped_at = None
    try:
        if during is not None:
            stopped_at = during(process)
        code = process.wait(timeout=timeout)
    except subprocess.TimeoutExpired:
        process.kill()
        code = "timeout"
    finally:
        output.close()
    exited_at = time.monotonic()
    text = (args.out / f"{name}-client.log").read_text(encoding="utf-8", errors="replace")
    lines = log_path.read_text(encoding="utf-8").splitlines() if log_path.exists() else []
    return code, text, lines, (exited_at - stopped_at if stopped_at else None)


def scenario(args, server, checks, name, *, max_steps, timeout=120, during=None):
    print(f"--- scenario {name} ---", flush=True)
    server.scenario = name
    process, window, events_path, (x, y, width, height) = start_target(args.out, name)
    try:
        checks(name, "target window is in front", bring_to_front(process.pid), f"window {window:#x}")
        Quartz.CGWarpMouseCursorPosition((x + width / 2, y + height / 2))
        time.sleep(0.5)
        start = len(read_events(events_path))
        code, text, lines, stop_delay = run_client(args, server, name, window, max_steps=max_steps,
                                                   timeout=timeout, during=during)
        time.sleep(0.5)
        return code, text, lines, read_events(events_path)[start:], stop_delay
    finally:
        checks(name, "no key or button is held after exit", not held(), held())
        process.kill()
        process.wait(timeout=10)


def check_input(checks, name, events):
    codes = [(e["event"], e.get("code")) for e in events if e["event"] in ("keydown", "keyup")]
    checks(name, "W pressed and released in the target",
           ("keydown", KVK_W) in codes and ("keyup", KVK_W) in codes, codes[:12])
    buttons = [(e["event"], e.get("num")) for e in events if e["event"].startswith("button")]
    checks(name, "left click reached the target",
           ("buttondown", 1) in buttons and ("buttonup", 1) in buttons, buttons[:8])
    moves = [e for e in events if e["event"] in ("motion", "drag")]
    deltas = [(e["dx"], e["dy"]) for e in moves]
    checks(name, "relative mouse movement reached the target with raw deltas",
           len(moves) >= 2 and any(dx or dy for dx, dy in deltas),
           f"moves={len(moves)} sum={[sum(d[0] for d in deltas), sum(d[1] for d in deltas)]} "
           f"first={deltas[:6]}")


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
    bounds = Quartz.CGDisplayBounds(Quartz.CGMainDisplayID())
    screen = (int(bounds.size.width), int(bounds.size.height))
    environment = {"platform": platform.platform(), "python": sys.version,
                   "screen": screen, "server": server.url}
    print(json.dumps(environment), flush=True)
    wanted = set(args.only) if args.only else {"attach", "hotkey"}

    if "attach" in wanted:
        steps = 4
        code, text, lines, events, _ = scenario(args, server, checks, "attach", max_steps=steps)
        checks("attach", "client exits with code 0", code == 0, code)
        checks("attach", "attached by window id", "Attached to window 0x" in text)
        fractions = server.fractions("attach")
        checks("attach", "every step reached the model server with a frame",
               server.count("attach") >= steps and len(fractions) >= steps, server.count("attach"))
        checks("attach", "execution log has every step", len(lines) >= steps, len(lines))
        window_share = 640 * 480 / (screen[0] * screen[1])
        checks("attach", "frames show the whole display, target included",
               fractions and 0.03 <= statistics.median(fractions) <= 0.8,
               f"{fractions} (window/screen area {window_share:.2f})")
        check_input(checks, "attach", events)

    if "hotkey" in wanted:
        sys.path.insert(0, str(args.client))
        from lumine2_client.env import macos_input  # the candidate's own key codes

        def press_stop(process):
            deadline = time.monotonic() + 60
            while server.count("hotkey") < 3 and time.monotonic() < deadline:
                if process.poll() is not None:
                    return None
                time.sleep(0.1)
            pressed_at = time.monotonic()
            macos_input.set_key("ctrl", True)
            macos_input.set_key("f12", True)
            time.sleep(0.3)
            macos_input.set_key("f12", False)
            macos_input.set_key("ctrl", False)
            return pressed_at

        code, text, lines, events, stop_delay = scenario(args, server, checks, "hotkey", max_steps=0,
                                                         timeout=90, during=press_stop)
        checks("hotkey", "it ran before the stop", server.count("hotkey") >= 3, server.count("hotkey"))
        checks("hotkey", "Ctrl+F12 stops an unlimited run within 10 s",
               code == 0 and "Stopped." in text and stop_delay is not None and stop_delay <= 10,
               f"code={code} after={stop_delay and round(stop_delay, 2)}s")

    summary = {"environment": environment, "passed": checks.passed, "checks": checks.items,
               "requests": server.records, "resets": server.resets}
    (args.out / "summary.json").write_text(json.dumps(summary, indent=2), encoding="utf-8")
    report = os.environ.get("GITHUB_STEP_SUMMARY")
    if report:
        with open(report, "a", encoding="utf-8") as fout:
            fout.write(f"### macOS smoke: {'passed' if checks.passed else 'FAILED'}\n\n")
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
