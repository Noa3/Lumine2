"""How long the macOS backend's focus reads take on this machine (fork-only CI).

GeneralGameEnv reads the focus before each event (Accessibility first, then the window
list); the backend reads it again right before posting (window list, then Accessibility).
A switch between the two reads is the part the second read catches. Prints median and
p95 in milliseconds for each read.

  python focus_timing.py --client <client dir> [--rounds 300]
"""
import argparse
import json
from pathlib import Path
import statistics
import sys
import time


def measure(call, rounds):
    times = []
    for _ in range(rounds):
        started = time.perf_counter()
        call()
        times.append((time.perf_counter() - started) * 1000)
    times.sort()
    return {"median_ms": round(statistics.median(times), 3),
            "p95_ms": round(times[int(len(times) * 0.95) - 1], 3)}


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--client", type=Path, required=True)
    parser.add_argument("--rounds", type=int, default=300)
    args = parser.parse_args()
    sys.path.insert(0, str(args.client.resolve()))
    from lumine2_client.env import macos_desktop as desktop

    window, pid = desktop.foreground_game_window()
    result = {
        "front_window": window, "windows_on_screen": len(desktop._window_infos()),
        "window_list": measure(desktop._window_infos, args.rounds),
        "focused_pid": measure(desktop._focused_pid, args.rounds),
        "foreground_window (client check)": measure(desktop.foreground_window, args.rounds),
        "window_exists": measure(lambda: desktop.window_exists(window), args.rounds),
    }
    print(json.dumps(result, indent=1))


if __name__ == "__main__":
    main()
