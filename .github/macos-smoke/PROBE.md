# macOS spike (plan C0): verdicts

Fork-only evidence for the experimental macOS client. `probe.py` runs checks P1-P8 with
direct pyobjc calls; its input and capture code is a copy of the planned client modules
(`macos_input`, `macos_desktop`). Stand-ins: `target_window.py` (Tk) and `appkit_target.py`
(plain AppKit, reads NSEvents like a native Mac game).

Runners: GitHub `macos-15` (macOS 15.8.3) and `macos-26` (macOS 26.7.3), Apple-Silicon VMs,
one 1024x768 display at scale 1. Python: uv-managed CPython 3.13.18, pyobjc 13.1, Tk 9.0.
`macos-14` cannot start any more: "The configuration 'macos-14-arm64-us-default' is not
supported" (run 1), so the matrix is macos-15 + macos-26.

| Run | Commit | Result |
|---|---|---|
| [48932700617](https://github.com/Noa3/Lumine2/actions/runs/48932700617) | e04e9ed | P1-P4, P6, P7 pass; Tk logged no Motion (P5b); planned activation refused (P8b) |
| [48933345572](https://github.com/Noa3/Lumine2/actions/runs/48933345572) | 874ca10 | AppKit window gets every posted move with its raw delta; Tk quirk isolated |
| [48933682300](https://github.com/Noa3/Lumine2/actions/runs/48933682300) | cc4feeb | all checks pass on both runners; activation matrix |

## Verdicts

| # | Verdict | Evidence |
|---|---|---|
| P1 | VALIDATED | `import Quartz, ScreenCaptureKit, CoreMedia, AppKit` (+ `HIServices`) from pyobjc 13.1 wheels in a uv 3.13 venv. Tk 9.0 (aqua) works in the uv-managed Python. |
| P2 | VALIDATED | `CGPreflightScreenCaptureAccess`, `CGPreflightPostEventAccess`, `CGPreflightListenEventAccess`, `AXIsProcessTrusted` all `True` for python started by the step's bash. TCC's responsible process is `/opt/hca/hosted-compute-agent` (ancestors: bash, Runner.Worker, Runner.Listener, hosted-compute-agent), which the image grants ScreenCapture and Accessibility. Starting python through `/bin/bash -c` changes nothing (also `True True`). |
| P3 | VALIDATED | The planned `_Capture` code unchanged: 120-147 frames in 5 s, `(768, 1024, 4)` BGRA, magenta pixels exactly `(255, 0, 255)`, cursor drawn. pyobjc 13.1 already declares `stream:didOutputSampleBuffer:ofType:` (argument 3 `^{opaqueCMSampleBuffer=}`), so no `registerMetaDataForSelector` is needed; completion handlers arrive without a run loop; `sampleHandlerQueue=None` works. About a third of the callbacks are `SCFrameStatusIdle` samples without an image buffer, also on a static desktop. |
| P4 | VALIDATED | All 47 printable keys of the table typed exactly `` abcdefghijklmnopqrstuvwxyz0123456789-=[]\;',./` `` into the Tk `Text` (U.S. layout); the AppKit window got keyDown `wasd`. |
| P5 | VALIDATED (AppKit witness); Tk witness PARTIAL | The cursor moves by exactly (+100, +50). The AppKit window receives `mouseMoved:` with `deltaX/deltaY = (100, 50)` for every way of posting (HID or session tap, own or no event source), five steps as five events of (20, 10), and a held-button move as `mouseDragged:` with deltas. Left click: button 1 down/up (Tk and AppKit). Wheel: `scroll(+1)` gives Tk `+120` and AppKit `deltaY +1.0` (`hasPreciseScrollingDeltas` false, not inverted), so positive scrolls up as on Windows. Tk 9.0 logs no `Motion` for a single posted jump after a cursor warp (any way of posting), only for consecutive steps and drags, so the end-to-end smoke checks motion on the AppKit window. |
| P6 | VALIDATED | Shift as `kCGEventFlagsChanged` with the shift flag, then `a` with the flag set, types `A`. |
| P7 | VALIDATED | Posted Ctrl and F12 are `True` in `CGEventSourceKeyState` for both `HIDSystemState` and `CombinedSessionState`, and `False` after release. `CGEventSourceFlagsState` is readable (Caps Lock off). `release_all()` releases a held `w` and right button. |
| P8 | VALIDATED with replaced calls; planned calls INVALIDATED | `CGWindowListCopyWindowInfo` finds the stand-in's CGWindowID by pid with a readable title; a closed window is gone from `kCGWindowListOptionIncludingWindow`. The planned focus calls fail: `NSRunningApplication.activateWithOptions_` returns `True` but never brings the target back (0 of 4 attempts per runner in run 3, after Finder or Calculator; 0 of 2 in run 1), and `NSWorkspace.frontmostApplication()` stays stale in a process without a running main loop (it changed only after `NSRunLoop.runUntilDate_` on the main thread). Through Accessibility it works: every attempt that set `kAXFrontmostAttribute` on the target application brought it back (12 of 12 per runner in run 3, 4 of them with that call alone; Tk and AppKit targets, after Finder and after Calculator); `kAXFocusedApplicationAttribute` of the system-wide element always matched `lsappinfo front` and `GetFrontProcess`, costs 0.7-1.2 ms per lookup together with the window list, and works from a worker thread. The front-to-back window list alone is not the focus: with Finder active and no Finder window, the stand-in is still the first layer-0 window. |

## Surprises

- `macos-14` is retired; `macos-26` exists and behaves like `macos-15` in every check.
- Cooperative activation (macOS 14+): `activateWithOptions_` reports success and does nothing.
  Setting `AXFrontmost` on Finder (no windows) did not activate Finder either (run 2), but it
  worked for every AppKit and Tk app we tried; games are AppKit apps (or Wine's winemac.drv).
- Without `kCGMouseEventDeltaX/Y`, a posted absolute move reaches AppKit with `deltaX/Y = 0`:
  games that hide the cursor and read deltas would not turn. The planned `move_mouse` sets them.
- ScreenCaptureKit keeps sending idle samples without pixels while nothing changes; like
  Windows Graphics Capture, a fully static screen produces no new frames.

## Required changes to the planned client code

1. `macos_desktop.foreground_game_window()`: the focused application's pid from
   `AXUIElementCopyAttributeValue(AXUIElementCreateSystemWide(), kAXFocusedApplicationAttribute)`
   instead of `NSWorkspace.frontmostApplication()`.
2. `macos_desktop.activate_window()`: `AXUIElementSetAttributeValue(AXUIElementCreateApplication(pid),
   kAXFrontmostAttribute, True)` instead of `NSRunningApplication.activateWithOptions_`.
3. `macos_desktop.open_input()`: require `AXIsProcessTrusted()` (focus tracking needs Accessibility),
   `client/install.sh` checks it next to `CGPreflightPostEventAccess()`.
4. Dependencies: add `pyobjc-framework-ApplicationServices` (module `HIServices`); AppKit is no
   longer imported by the client.
5. `_Capture.on_sample`: keep every exception inside the callback (an exception escaping into
   ScreenCaptureKit's queue would end the process); none occurred on the runners.
6. `macos_input`: no change (key table, flags, deltas, drag types, wheel sign and release proved).
7. End-to-end smoke (C9): check mouse motion on `appkit_target.py`, keep Tk for the text check.

## End-to-end (C9) with the adapted client

[Run 48934809108](https://github.com/Noa3/Lumine2/actions/runs/48934809108) tested `macos-client`
at ae408cc on both runners, all steps green: `client/install.sh` finished without permission
warnings; the client suite ran 177 tests, OK (skipped=85, the Linux-only tests); `smoke.py`
passed all 14 checks. `run.py --window-id` attached to the AppKit stand-in, sent 4 frames
(960x720, the whole 1024x768 display, stand-in visible, cursor drawn), pressed and released W,
clicked, and moved the mouse 24 times with raw deltas of (10, 5) and (-10, -5); nothing was
held after exit. A posted Ctrl+F12 stopped an unlimited run 0.4 s later with exit code 0.

## Not covered by the runners

Retina scaling (runner displays are 1x), natural-scrolling devices, Apple keyboards where F12
is a media key, other keyboard layouts, multiple displays, real games (native, CrossOver/Wine,
or games that read raw HID input, which never sees posted events), Metal/GPU load.
