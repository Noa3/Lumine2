"""Live run in the VM: the real Lumine2 server on the host drives the stand-in window.

Starts target_window.py from lumine_smoke_target.exe (like smoke.py), points the
client at the host's server through QEMU user networking (10.0.2.2), runs a
fixed number of steps and records what reached the window.
"""

import json
import os
from pathlib import Path
import subprocess
import sys
import time

sys.path.insert(0, str(Path(__file__).resolve().parent))
import smoke  # noqa: E402

STEPS = int(os.environ.get("LIVE_STEPS", "20"))
SERVER = os.environ.get("LIVE_SERVER", "http://10.0.2.2:8000")


def main():
    client, out = Path(sys.argv[1]).resolve(), Path(sys.argv[2]).resolve()
    out.mkdir(parents=True, exist_ok=True)
    process, hwnd, events_path = smoke.start_target(out, "live", animate=True)
    try:
        smoke.centre_pointer(hwnd)
        foreground = smoke.force_foreground(hwnd)
        log_path = out / "live-execution.jsonl"
        started = time.time()
        with (out / "live-client.log").open("w", encoding="utf-8") as output:
            result = subprocess.run(
                [sys.executable, "run.py", "--game", "genshin_impact_en", "--instruction",
                 "Click inside the magenta window and press W a few times",
                 "--process-name", smoke.TARGET_EXE, "--start-delay", "1",
                 "--max-steps", str(STEPS), "--model-api-url", SERVER,
                 "--execution-data-path", str(log_path)],
                cwd=client, stdout=output, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL,
                env={**os.environ, "PYTHONUNBUFFERED": "1"}, timeout=900)
        time.sleep(0.5)
        events = smoke.read_events(events_path)
        counts = {}
        for event in events:
            kind = event["event"]
            if kind in ("keydown", "keyup"):
                kind = f"{kind}:{event['vk']:#x}"
            counts[kind] = counts.get(kind, 0) + 1
        lines = log_path.read_text(encoding="utf-8").splitlines() if log_path.exists() else []
        summary = {"exit_code": result.returncode, "seconds": round(time.time() - started, 1),
                   "foreground_before_start": foreground, "steps_logged": len(lines),
                   "target_events": counts,
                   "held_after_exit": [vk for vk in (smoke.VK_W, smoke.VK_LBUTTON)
                                       if smoke.held(vk)]}
        (out / "live-summary.json").write_text(json.dumps(summary, indent=2), encoding="utf-8")
        print(json.dumps(summary, indent=2))
    finally:
        process.kill()


if __name__ == "__main__":
    main()
