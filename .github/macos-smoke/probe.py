"""Throwaway spike (plan C0): can a GitHub macOS runner capture the screen and inject input?

Runs checks P1-P8 of the plan with direct pyobjc calls. The input and capture code is
copied from the planned client modules (macos_input, macos_desktop) instead of being
imported, so the probe proves or disproves exactly that code. Each check prints
`PASS|FAIL <check> <detail>`, each observation `INFO <name> <value>`. probe.json,
frame.ppm (captured with the stand-in window on screen), frame-after-input.ppm and the
stand-in window's event log are written to --out. Exit code 1 if any check failed.

    probe-venv/bin/python .github/macos-smoke/probe.py --out out/probe

Screen capture runs in child processes (--capture-child), so a crash inside
ScreenCaptureKit is reported instead of ending the probe.
"""

import argparse
import ctypes
import json
import os
import platform
import shlex
import subprocess
import sys
import threading
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
TITLE = "Lumine probe target"
PRINTABLE = "abcdefghijklmnopqrstuvwxyz0123456789-=[]\\;',./`"
TARGET_HEIGHT = 480  # client area of target_window.py
RESULTS = {"checks": [], "info": {}}


def plain(value):
    """JSON-friendly Python values from pyobjc objects (NSDictionary, NSArray, NSNumber)."""
    if value is None or isinstance(value, (bool, int, float)):
        return value
    if isinstance(value, str):
        return str(value)
    if hasattr(value, "keys"):
        return {str(key): plain(value[key]) for key in value.keys()}
    try:
        return [plain(item) for item in value]
    except TypeError:
        return str(value)


def check(name, ok, detail=""):
    detail = plain(detail)
    RESULTS["checks"].append({"name": name, "ok": bool(ok), "detail": detail})
    print(f"{'PASS' if ok else 'FAIL'} {name} {json.dumps(detail, default=str)[:2500]}", flush=True)
    return bool(ok)


def note(name, value):
    value = plain(value)
    RESULTS["info"][name] = value
    print(f"INFO {name} {json.dumps(value, default=str)[:4000]}", flush=True)
    return value


# Input: the planned client/lumine2_client/env/macos_input.py (C3), as a class -------------

class Input:
    KEYBOARD_MAPPING = {
        'escape': 0x35, 'esc': 0x35,
        'f1': 0x7A, 'f2': 0x78, 'f3': 0x63, 'f4': 0x76, 'f5': 0x60, 'f6': 0x61,
        'f7': 0x62, 'f8': 0x64, 'f9': 0x65, 'f10': 0x6D, 'f11': 0x67, 'f12': 0x6F,
        'printscreen': 0x69, 'prntscrn': 0x69, 'prtsc': 0x69, 'prtscr': 0x69,
        'scrolllock': 0x6B, 'pause': 0x71,
        '`': 0x32, '1': 0x12, '2': 0x13, '3': 0x14, '4': 0x15, '5': 0x17, '6': 0x16,
        '7': 0x1A, '8': 0x1C, '9': 0x19, '0': 0x1D, '-': 0x1B, '=': 0x18,
        'backspace': 0x33,
        'insert': 0x72,
        'home': 0x73, 'pageup': 0x74, 'pagedown': 0x79,
        'numlock': 0x47,
        'divide': 0x4B, 'multiply': 0x43, 'subtract': 0x4E, 'add': 0x45, 'decimal': 0x41,
        'numpadenter': 0x4C,
        'numpad1': 0x53, 'numpad2': 0x54, 'numpad3': 0x55, 'numpad4': 0x56, 'numpad5': 0x57,
        'numpad6': 0x58, 'numpad7': 0x59, 'numpad8': 0x5B, 'numpad9': 0x5C, 'numpad0': 0x52,
        'tab': 0x30, 'q': 0x0C, 'w': 0x0D, 'e': 0x0E, 'r': 0x0F, 't': 0x11, 'y': 0x10,
        'u': 0x20, 'i': 0x22, 'o': 0x1F, 'p': 0x23, '[': 0x21, ']': 0x1E, '\\': 0x2A,
        'del': 0x75, 'delete': 0x75, 'end': 0x77, 'capslock': 0x39,
        'a': 0x00, 's': 0x01, 'd': 0x02, 'f': 0x03, 'g': 0x05, 'h': 0x04, 'j': 0x26,
        'k': 0x28, 'l': 0x25, ';': 0x29, "'": 0x27, 'enter': 0x24, 'return': 0x24,
        'shift': 0x38, 'shiftleft': 0x38,
        'z': 0x06, 'x': 0x07, 'c': 0x08, 'v': 0x09, 'b': 0x0B, 'n': 0x2D, 'm': 0x2E,
        ',': 0x2B, '.': 0x2F, '/': 0x2C, 'shiftright': 0x3C,
        'ctrl': 0x3B, 'ctrlleft': 0x3B,
        'win': 0x37, 'winleft': 0x37,
        'alt': 0x3A, 'altleft': 0x3A,
        ' ': 0x31, 'space': 0x31,
        'altright': 0x3D, 'winright': 0x36,
        'apps': 0x6E,
        'ctrlright': 0x3E,
        'up': 0x7E, 'left': 0x7B, 'down': 0x7D, 'right': 0x7C,
    }

    def __init__(self):
        import Quartz
        self.Quartz = Quartz
        self.MODIFIER_FLAGS = {
            0x38: Quartz.kCGEventFlagMaskShift, 0x3C: Quartz.kCGEventFlagMaskShift,
            0x3B: Quartz.kCGEventFlagMaskControl, 0x3E: Quartz.kCGEventFlagMaskControl,
            0x3A: Quartz.kCGEventFlagMaskAlternate, 0x3D: Quartz.kCGEventFlagMaskAlternate,
            0x37: Quartz.kCGEventFlagMaskCommand, 0x36: Quartz.kCGEventFlagMaskCommand,
        }
        self.BUTTONS = {
            "left": (Quartz.kCGEventLeftMouseDown, Quartz.kCGEventLeftMouseUp,
                     Quartz.kCGEventLeftMouseDragged, Quartz.kCGMouseButtonLeft),
            "right": (Quartz.kCGEventRightMouseDown, Quartz.kCGEventRightMouseUp,
                      Quartz.kCGEventRightMouseDragged, Quartz.kCGMouseButtonRight),
            "middle": (Quartz.kCGEventOtherMouseDown, Quartz.kCGEventOtherMouseUp,
                       Quartz.kCGEventOtherMouseDragged, Quartz.kCGMouseButtonCenter),
        }
        self._lock = threading.RLock()
        self._source = None
        self._held_keys = set()
        self._held_buttons = []

    def _event_source(self):
        with self._lock:
            if self._source is None:
                self._source = self.Quartz.CGEventSourceCreate(
                    self.Quartz.kCGEventSourceStateHIDSystemState)
            return self._source

    def _post(self, event):
        flags = 0
        for code in self._held_keys:
            flags |= self.MODIFIER_FLAGS.get(code, 0)
        self.Quartz.CGEventSetFlags(event, flags)
        self.Quartz.CGEventPost(self.Quartz.kCGHIDEventTap, event)
        return True

    def _key_event(self, code, pressed):
        if pressed:
            self._held_keys.add(code)
        else:
            self._held_keys.discard(code)
        event = self.Quartz.CGEventCreateKeyboardEvent(self._event_source(), code, bool(pressed))
        if code in self.MODIFIER_FLAGS:
            self.Quartz.CGEventSetType(event, self.Quartz.kCGEventFlagsChanged)
        return self._post(event)

    def cursor(self):
        location = self.Quartz.CGEventGetLocation(self.Quartz.CGEventCreate(None))
        return location.x, location.y

    def _clamp_to_display(self, x, y, origin):
        _, displays, count = self.Quartz.CGGetDisplaysWithPoint(origin, 1, None, None)
        if not count:
            return x, y
        bounds = self.Quartz.CGDisplayBounds(displays[0])
        left, top = bounds.origin.x, bounds.origin.y
        right, bottom = left + bounds.size.width - 1, top + bounds.size.height - 1
        return min(max(x, left), right), min(max(y, top), bottom)

    def set_key(self, key, pressed):
        code = self.KEYBOARD_MAPPING.get(key)
        if code is None:
            return False
        with self._lock:
            return self._key_event(code, pressed)

    def set_mouse_button(self, button, pressed):
        down, up, _, number = self.BUTTONS[button]
        with self._lock:
            if pressed and button not in self._held_buttons:
                self._held_buttons.append(button)
            elif not pressed and button in self._held_buttons:
                self._held_buttons.remove(button)
            return self._post(self.Quartz.CGEventCreateMouseEvent(
                self._event_source(), down if pressed else up, self.cursor(), number))

    def move_mouse(self, dx, dy):
        Quartz = self.Quartz
        if not dx and not dy:
            return True
        with self._lock:
            x, y = self.cursor()
            point = self._clamp_to_display(x + dx, y + dy, (x, y))
            if self._held_buttons:
                _, _, kind, number = self.BUTTONS[self._held_buttons[0]]
            else:
                kind, number = Quartz.kCGEventMouseMoved, Quartz.kCGMouseButtonLeft
            event = Quartz.CGEventCreateMouseEvent(self._event_source(), kind, point, number)
            Quartz.CGEventSetIntegerValueField(event, Quartz.kCGMouseEventDeltaX, int(dx))
            Quartz.CGEventSetIntegerValueField(event, Quartz.kCGMouseEventDeltaY, int(dy))
            return self._post(event)

    def scroll(self, clicks):
        with self._lock:
            return self._post(self.Quartz.CGEventCreateScrollWheelEvent(
                self._event_source(), self.Quartz.kCGScrollEventUnitLine, 1, int(clicks)))

    def release_all(self):
        with self._lock:
            for button in list(self._held_buttons):
                self._held_buttons.remove(button)
                _, up, _, number = self.BUTTONS[button]
                self._post(self.Quartz.CGEventCreateMouseEvent(
                    self._event_source(), up, self.cursor(), number))
            for code in list(self._held_keys):
                self._key_event(code, False)


# Capture: the planned client/lumine2_client/env/macos_desktop.py (C4) ----------------------

MIN_CAPTURE_INTERVAL = 0.008
CALL_TIMEOUT = 10.0
PIXEL_FORMAT_32BGRA = 0x42475241


def order_displays(displays, main_id):
    return sorted(displays, key=lambda d: (d["id"] != main_id, d["x"], d["y"]))


def front_window(window_infos, pid):
    for info in window_infos:
        if info.get("kCGWindowOwnerPID") == pid and info.get("kCGWindowLayer", 1) == 0:
            return int(info["kCGWindowNumber"])
    return 0


def frame_from_rows(buffer, width, height, stride):
    import numpy as np
    rows = np.frombuffer(buffer, dtype=np.uint8, count=stride * height).reshape(height, stride)
    return rows[:, :width * 4].reshape(height, width, 4)


def window_infos(option=None, window=0):
    import Quartz
    if option is None:
        option = Quartz.kCGWindowListOptionOnScreenOnly | Quartz.kCGWindowListExcludeDesktopElements
    return list(Quartz.CGWindowListCopyWindowInfo(option, window) or [])


def window_info(window):
    import Quartz
    for info in window_infos(Quartz.kCGWindowListOptionIncludingWindow, int(window)):
        if int(info.get("kCGWindowNumber", 0)) == int(window):
            return info
    return None


# Focus through the Accessibility API: the replacement for C4's NSWorkspace/NSRunningApplication
# calls that run 1 proved stale (no main run loop) and refused (cooperative activation).

def ax_focused_pid():
    """Pid of the application that has the keyboard focus, or None."""
    import HIServices
    error, application = HIServices.AXUIElementCopyAttributeValue(
        HIServices.AXUIElementCreateSystemWide(), HIServices.kAXFocusedApplicationAttribute, None)
    if error or application is None:
        return None
    error, pid = HIServices.AXUIElementGetPid(application, None)
    return None if error else int(pid)


def foreground_game_window():
    """Proposed C4 version: the focused app's front window; return (window, pid)."""
    pid = ax_focused_pid()
    if pid is None:
        return 0, None
    return front_window(window_infos(), pid), pid


def ax_activate(pid):
    """Bring an application to the front; returns the AXError (0 = success)."""
    import HIServices
    application = HIServices.AXUIElementCreateApplication(int(pid))
    return int(HIServices.AXUIElementSetAttributeValue(application, HIServices.kAXFrontmostAttribute, True))


def activate_window(window):
    """Proposed C4 version: activate the window's owner through Accessibility."""
    info = window_info(window)
    if info is None:
        return RuntimeError(f"window {window:#x} no longer exists")
    error = ax_activate(info["kCGWindowOwnerPID"])
    if error:
        return RuntimeError(f"macOS refused to bring the game to the front (AXError {error})")
    return None


def _call(start, what, timeout=CALL_TIMEOUT, spin=False):
    """Run a pyobjc call that answers through a completion handler; return its arguments.

    spin=True runs the main run loop while waiting (variant, in case a handler needs it).
    """
    done, result = threading.Event(), []

    def handler(*args):
        result.extend(args)
        done.set()

    start(handler)
    if spin:
        from Foundation import NSDate, NSRunLoop
        deadline = time.monotonic() + timeout
        while not done.is_set() and time.monotonic() < deadline:
            NSRunLoop.currentRunLoop().runUntilDate_(NSDate.dateWithTimeIntervalSinceNow_(0.05))
    if not done.wait(0 if spin else timeout):
        raise RuntimeError(f"{what} did not finish within {timeout:.0f} s")
    return result


_OUTPUT_CLASS = None


def _stream_output_class():
    global _OUTPUT_CLASS
    if _OUTPUT_CLASS is None:
        import objc
        import ScreenCaptureKit
        from Foundation import NSObject

        class LumineStreamOutput(NSObject, protocols=[objc.protocolNamed("SCStreamOutput"),
                                                       objc.protocolNamed("SCStreamDelegate")]):
            def initWithCapture_(self, capture):
                self = objc.super(LumineStreamOutput, self).init()
                if self is None:
                    return None
                self.capture = capture
                return self

            def stream_didOutputSampleBuffer_ofType_(self, stream, sample_buffer, output_type):
                if output_type == ScreenCaptureKit.SCStreamOutputTypeScreen:
                    self.capture.on_sample(sample_buffer)

            def stream_didStopWithError_(self, stream, error):
                self.capture.on_stopped(error)

        _OUTPUT_CLASS = LumineStreamOutput
    return _OUTPUT_CLASS


def frame_status(sample_buffer):
    import CoreMedia
    import ScreenCaptureKit as SCK
    attachments = CoreMedia.CMSampleBufferGetSampleAttachmentsArray(sample_buffer, False)
    if not attachments:
        return "none"
    status = attachments[0].get(SCK.SCStreamFrameInfoStatus)
    return "missing" if status is None else int(status)


class Capture:
    """C4's _Capture with counters; `variant` selects a fallback (see capture_child)."""

    def __init__(self, store_frame, capture_failed, capture_closed, stop_event, min_interval,
                 *, spin=False, queue=None):
        self.store_frame, self.capture_failed = store_frame, capture_failed
        self.capture_closed, self.stop_event = capture_closed, stop_event
        self.min_interval, self.last = min_interval, None
        self.stream = self.output = None
        self.stopped = False
        self.spin, self.queue = spin, queue
        self.stats = {"callbacks": 0, "statuses": {}, "no_image": 0, "first_callback_s": None,
                      "callback_errors": [], "stopped_with_error": None}
        self.started = None

    def start(self, monitor_index):
        import CoreMedia
        import Quartz
        import ScreenCaptureKit as SCK
        if not Quartz.CGPreflightScreenCaptureAccess():
            raise RuntimeError("Screen Recording is not allowed (CGPreflightScreenCaptureAccess)")
        content, error = _call(
            lambda handler: SCK.SCShareableContent
            .getShareableContentExcludingDesktopWindows_onScreenWindowsOnly_completionHandler_(
                True, True, handler),
            "Listing displays", spin=self.spin)
        if content is None:
            raise RuntimeError(f"ScreenCaptureKit cannot list displays: {error}")
        by_id = {int(d.displayID()): d for d in content.displays()}
        ordered = order_displays([{"id": i, "x": d.frame().origin.x, "y": d.frame().origin.y}
                                  for i, d in by_id.items()], int(Quartz.CGMainDisplayID()))
        self.stats["displays"] = [{"id": i, "width": int(d.width()), "height": int(d.height()),
                                   "pixels_wide": int(Quartz.CGDisplayPixelsWide(i)),
                                   "pixels_high": int(Quartz.CGDisplayPixelsHigh(i))}
                                  for i, d in by_id.items()]
        if not 1 <= monitor_index <= len(ordered):
            raise RuntimeError(f"--monitor-index {monitor_index} is out of range "
                               f"({len(ordered)} display(s))")
        display = by_id[ordered[monitor_index - 1]["id"]]
        config = SCK.SCStreamConfiguration.alloc().init()
        config.setWidth_(int(display.width()))
        config.setHeight_(int(display.height()))
        config.setPixelFormat_(PIXEL_FORMAT_32BGRA)
        config.setShowsCursor_(True)
        config.setMinimumFrameInterval_(CoreMedia.CMTimeMake(1, 60))
        config.setQueueDepth_(3)
        content_filter = SCK.SCContentFilter.alloc().initWithDisplay_excludingWindows_(display, [])
        self.output = _stream_output_class().alloc().initWithCapture_(self)
        self.stream = SCK.SCStream.alloc().initWithFilter_configuration_delegate_(
            content_filter, config, self.output)
        ok, error = self.stream.addStreamOutput_type_sampleHandlerQueue_error_(
            self.output, SCK.SCStreamOutputTypeScreen, self.queue, None)
        if not ok:
            raise RuntimeError(f"ScreenCaptureKit refused the stream output: {error}")
        self.started = time.monotonic()
        (error,) = _call(self.stream.startCaptureWithCompletionHandler_, "Starting screen capture",
                         spin=self.spin)
        if error is not None:
            raise RuntimeError(f"ScreenCaptureKit did not start: {error}")

    def on_sample(self, sample_buffer):
        try:
            self.stats["callbacks"] += 1
            if self.stats["first_callback_s"] is None:
                self.stats["first_callback_s"] = round(time.monotonic() - self.started, 3)
            status = str(frame_status(sample_buffer))
            self.stats["statuses"][status] = self.stats["statuses"].get(status, 0) + 1
            self._on_sample(sample_buffer)
        except Exception as exc:  # an exception escaping into ScreenCaptureKit would abort
            if len(self.stats["callback_errors"]) < 5:
                self.stats["callback_errors"].append(repr(exc))

    def _on_sample(self, sample_buffer):
        if self.stopped or (self.stop_event is not None and self.stop_event.is_set()):
            return
        now = time.monotonic()
        if self.last is not None and now - self.last < self.min_interval:
            return
        import CoreMedia
        import Quartz
        image = CoreMedia.CMSampleBufferGetImageBuffer(sample_buffer)
        if image is None:  # idle frames carry no pixels
            self.stats["no_image"] += 1
            return
        Quartz.CVPixelBufferLockBaseAddress(image, Quartz.kCVPixelBufferLock_ReadOnly)
        try:
            height, width = Quartz.CVPixelBufferGetHeight(image), Quartz.CVPixelBufferGetWidth(image)
            stride = Quartz.CVPixelBufferGetBytesPerRow(image)
            buffer = Quartz.CVPixelBufferGetBaseAddress(image).as_buffer(stride * height)
            self.last = now
            self.store_frame(frame_from_rows(buffer, width, height, stride))
        except Exception as exc:
            self.capture_failed(exc)
        finally:
            Quartz.CVPixelBufferUnlockBaseAddress(image, Quartz.kCVPixelBufferLock_ReadOnly)

    def on_stopped(self, error):
        self.stats["stopped_with_error"] = str(error)
        if not self.stopped:
            self.capture_failed(RuntimeError(f"Screen capture stopped: {error}"))

    def stop(self):
        if self.stopped:
            return
        self.stopped = True
        if self.stream is not None:
            try:
                _call(self.stream.stopCaptureWithCompletionHandler_, "Stopping screen capture",
                      timeout=5, spin=self.spin)
            except RuntimeError as exc:
                self.stats["stop_error"] = str(exc)
        self.capture_closed()


def write_ppm(path, frame):
    """BGRA frame -> binary PPM (RGB)."""
    import numpy as np
    rgb = np.ascontiguousarray(frame[:, :, [2, 1, 0]])
    with open(path, "wb") as fout:
        fout.write(f"P6\n{rgb.shape[1]} {rgb.shape[0]}\n255\n".encode())
        fout.write(rgb.tobytes())


def frame_summary(frame):
    import numpy as np
    bgr = frame[:, :, :3].astype(int)
    magenta = (bgr[:, :, 0] > 200) & (bgr[:, :, 1] < 80) & (bgr[:, :, 2] > 200)
    summary = {"shape": list(frame.shape), "dtype": str(frame.dtype),
               "magenta_fraction": round(float(magenta.mean()), 4),
               "mean_bgra": [round(float(v), 1) for v in frame.reshape(-1, frame.shape[2]).mean(axis=0)]}
    if magenta.any():
        summary["magenta_median_bgra"] = [int(v) for v in np.median(frame[magenta], axis=0)]
    return summary


def capture_child(args):
    """One capture attempt (P3) in its own process; writes capture-<label>.json."""
    out = Path(args.out)
    report = {"variant": args.variant, "label": args.label, "frames": 0, "errors": [],
              "closed": False}
    frames = []
    lock = threading.Lock()

    def store_frame(frame):
        with lock:
            report["frames"] += 1
            frames[:] = [frame.copy()]

    def capture_failed(exc):
        report["errors"].append(repr(exc))

    def capture_closed():
        report["closed"] = True

    try:
        import Quartz
        if args.variant in ("init", "nsapp", "spin", "queue"):
            report["main_display"] = int(Quartz.CGMainDisplayID())
        if args.variant == "nsapp":
            from AppKit import NSApplication
            NSApplication.sharedApplication()
        queue = None
        if args.variant == "queue":
            import dispatch
            queue = dispatch.dispatch_queue_create(b"lumine.probe.capture", None)
        capture = Capture(store_frame, capture_failed, capture_closed, None, MIN_CAPTURE_INTERVAL,
                          spin=args.variant == "spin", queue=queue)
        started = time.monotonic()
        capture.start(1)
        report["start_seconds"] = round(time.monotonic() - started, 3)
        if args.variant == "spin":
            from Foundation import NSDate, NSRunLoop
            NSRunLoop.currentRunLoop().runUntilDate_(NSDate.dateWithTimeIntervalSinceNow_(args.seconds))
        else:
            time.sleep(args.seconds)
        capture.stop()
        report["stats"] = capture.stats
    except Exception as exc:
        report["errors"].append(repr(exc))
    with lock:
        if frames:
            report["last_frame"] = frame_summary(frames[0])
            write_ppm(out / f"frame-{args.label}.ppm", frames[0])
    (out / f"capture-{args.label}.json").write_text(json.dumps(plain(report), indent=2, default=str))
    print(json.dumps(plain(report), default=str), flush=True)
    return 0


def run_capture(out, variant, label, seconds):
    command = [sys.executable, str(Path(__file__).resolve()), "--capture-child", "--out", str(out),
               "--variant", variant, "--label", label, "--seconds", str(seconds)]
    try:
        result = subprocess.run(command, capture_output=True, text=True, timeout=seconds + 60)
        code, stderr = result.returncode, result.stderr
    except subprocess.TimeoutExpired as exc:
        code, stderr = "timeout", str(exc.stderr or "")
    path = out / f"capture-{label}.json"
    report = json.loads(path.read_text()) if path.exists() else {}
    report["returncode"] = code
    report["stderr_tail"] = (stderr or "")[-1500:]
    return report


def capture_ok(report):
    frame = report.get("last_frame") or {}
    return (report.get("returncode") == 0 and report.get("frames", 0) >= 5
            and len(frame.get("shape", [])) == 3 and frame["shape"][2] == 4
            and frame.get("magenta_fraction", 0) > 0)


# Probe steps --------------------------------------------------------------------------------

def responsible_process():
    """The process TCC attributes our requests to (private call; diagnostics only)."""
    report = {}
    for library in ("/usr/lib/system/libquarantine.dylib", "/usr/lib/libSystem.B.dylib", None):
        try:
            function = ctypes.CDLL(library).responsibility_get_pid_responsible_for_pid
        except (OSError, AttributeError):
            continue
        function.argtypes, function.restype = [ctypes.c_int], ctypes.c_int
        pid = function(os.getpid())
        report["pid"] = pid
        report["command"] = subprocess.run(["ps", "-o", "comm=", "-p", str(pid)],
                                           capture_output=True, text=True).stdout.strip()
        break
    try:
        import psutil
        report["ancestors"] = [f"{p.pid}:{p.name()}" for p in psutil.Process().parents()]
    except Exception as exc:
        report["ancestors"] = repr(exc)
    return report


def p1_imports():
    versions = {"python": sys.version, "executable": sys.executable,
                "macos": platform.mac_ver()[0], "machine": platform.machine()}
    try:
        import objc
        import AppKit  # noqa: F401
        import CoreMedia  # noqa: F401
        import Quartz  # noqa: F401
        import ScreenCaptureKit  # noqa: F401
        versions["pyobjc"] = objc.__version__
        ok = True
    except Exception as exc:
        versions["error"] = repr(exc)
        ok = False
    for optional in ("HIServices", "dispatch", "numpy", "psutil"):
        try:
            module = __import__(optional)
            versions[optional] = getattr(module, "__version__", "ok")
        except Exception as exc:
            versions[optional] = f"missing: {exc!r}"
    check("P1 import Quartz, ScreenCaptureKit, CoreMedia, AppKit", ok, versions)
    tk = subprocess.run([sys.executable, "-c", "import tkinter; r = tkinter.Tk(); "
                         "print(tkinter.TkVersion, r.tk.call('tk', 'windowingsystem')); r.destroy()"],
                        capture_output=True, text=True, timeout=60)
    note("tk in this interpreter", {"returncode": tk.returncode, "stdout": tk.stdout.strip(),
                                    "stderr": tk.stderr.strip()[-1500:]})
    return ok


def p2_permissions():
    import Quartz
    state = {"screen_capture": bool(Quartz.CGPreflightScreenCaptureAccess()),
             "post_event": bool(Quartz.CGPreflightPostEventAccess()),
             "listen_event": bool(Quartz.CGPreflightListenEventAccess())}
    try:
        import HIServices
        state["ax_trusted"] = bool(HIServices.AXIsProcessTrusted())
    except Exception as exc:
        state["ax_trusted"] = repr(exc)
    state["responsible"] = responsible_process()
    check("P2 preflight Screen Recording and PostEvent", state["screen_capture"] and state["post_event"],
          state)
    code = ("import Quartz; print(bool(Quartz.CGPreflightScreenCaptureAccess()), "
            "bool(Quartz.CGPreflightPostEventAccess()))")
    via_bash = subprocess.run(["/bin/bash", "-c", f"{shlex.quote(sys.executable)} -c {shlex.quote(code)}"],
                              capture_output=True, text=True, timeout=60)
    note("P2 preflight in a python started by /bin/bash -c",
         {"stdout": via_bash.stdout.strip(), "stderr": via_bash.stderr.strip()[-500:]})
    return state


def frontmost():
    """Who is in front, by every method the client could use."""
    from AppKit import NSWorkspace
    from Foundation import NSDate, NSRunLoop
    report = {}
    app = NSWorkspace.sharedWorkspace().frontmostApplication()
    report["nsworkspace"] = int(app.processIdentifier()) if app is not None else None
    try:
        import HIServices
        error, element = HIServices.AXUIElementCopyAttributeValue(
            HIServices.AXUIElementCreateSystemWide(), HIServices.kAXFocusedApplicationAttribute, None)
        if not error:
            error, pid = HIServices.AXUIElementGetPid(element, None)
        report["ax_focused_app"] = pid if not error else f"AXError {error}"
    except Exception as exc:
        report["ax_focused_app"] = repr(exc)
    try:
        import HIServices
        error, psn = HIServices.GetFrontProcess(None)
        error2, pid = HIServices.GetProcessPID(psn, None)
        report["get_front_process"] = pid if not error and not error2 else f"error {error}/{error2}"
    except Exception as exc:
        report["get_front_process"] = repr(exc)
    try:
        asn = subprocess.run(["lsappinfo", "front"], capture_output=True, text=True,
                             timeout=10).stdout.strip()
        line = subprocess.run(["lsappinfo", "info", "-only", "pid", asn], capture_output=True,
                              text=True, timeout=10).stdout.strip()
        report["lsappinfo"] = int(line.rsplit("=", 1)[1]) if "=" in line else line
    except Exception as exc:
        report["lsappinfo"] = repr(exc)
    top = next((i for i in window_infos() if i.get("kCGWindowLayer", 1) == 0), None)
    report["cg_top_window_owner"] = int(top["kCGWindowOwnerPID"]) if top is not None else None
    NSRunLoop.currentRunLoop().runUntilDate_(NSDate.dateWithTimeIntervalSinceNow_(0.3))
    app = NSWorkspace.sharedWorkspace().frontmostApplication()
    report["nsworkspace_after_main_runloop"] = int(app.processIdentifier()) if app is not None else None
    return report


def read_events(log):
    if not log.exists():
        return []
    events = []
    for line in log.read_text(encoding="utf-8", errors="replace").splitlines():
        try:
            events.append(json.loads(line))
        except ValueError:
            continue
    return events


def last_text(log):
    texts = [e["value"] for e in read_events(log) if e["event"] == "text"]
    return texts[-1] if texts else None


def start_target(out, script, title, name):
    """Start a stand-in window with this interpreter (Tk: fall back to the system python)."""
    log = out / f"{name}-events.jsonl"
    pythons = (sys.executable, "/usr/bin/python3") if script == "target_window.py" else (sys.executable,)
    for index, python in enumerate(pythons):
        output_path = out / f"{name}-{index}-output.txt"
        with output_path.open("w") as output:
            process = subprocess.Popen([python, str(HERE / script), str(log), title],
                                       stdout=output, stderr=subprocess.STDOUT)
        deadline = time.monotonic() + 30
        while time.monotonic() < deadline and process.poll() is None:
            mine = [i for i in window_infos() if i.get("kCGWindowOwnerPID") == process.pid]
            normal = [i for i in mine if i.get("kCGWindowLayer", 1) == 0
                      and (i.get("kCGWindowBounds") or {}).get("Width", 0) >= 300]
            if normal:
                note(f"{name} window", {"python": python, "pid": process.pid, "windows": mine})
                bounds = normal[0].get("kCGWindowBounds") or {}
                return process, normal[0], log, tuple(float(bounds.get(k, 0))
                                                      for k in ("X", "Y", "Width", "Height"))
            time.sleep(0.25)
        process.kill()
        process.wait()
        note(f"{name} did not start with {python}", output_path.read_text()[-2000:])
    return None, None, log, None


def activate(pid, options=None):
    """The planned C4 activation (NSRunningApplication); run 1 showed macOS ignores it."""
    from AppKit import NSApplicationActivateIgnoringOtherApps, NSRunningApplication
    app = NSRunningApplication.runningApplicationWithProcessIdentifier_(pid)
    if app is None:
        return None
    return bool(app.activateWithOptions_(NSApplicationActivateIgnoringOtherApps
                                         if options is None else options))


def click(inputs, x, y):
    import Quartz
    Quartz.CGWarpMouseCursorPosition((x, y))
    time.sleep(0.3)
    inputs.set_mouse_button("left", True)
    time.sleep(0.05)
    inputs.set_mouse_button("left", False)
    time.sleep(0.3)


def p4_p6_keys(inputs, log, bounds):
    x, y, width, height = bounds
    title = max(0, height - TARGET_HEIGHT)
    click(inputs, x + width / 2, y + title + 20)  # into the Text widget
    time.sleep(0.5)
    start = len(read_events(log))
    for char in PRINTABLE:
        inputs.set_key(char, True)
        time.sleep(0.02)
        inputs.set_key(char, False)
        time.sleep(0.02)
    time.sleep(1.0)
    typed = last_text(log)
    downs = [e for e in read_events(log)[start:] if e["event"] == "keydown"]
    check("P4 every printable key types its character", typed == PRINTABLE,
          {"typed": typed, "expected": PRINTABLE, "keydowns": len(downs),
           "chars": "".join(e.get("char", "") for e in downs),
           "mismatches": [[want, got] for want, got in zip(PRINTABLE, typed or "") if want != got]})
    before = last_text(log) or ""
    inputs.set_key("shift", True)
    time.sleep(0.05)
    inputs.set_key("a", True)
    time.sleep(0.02)
    inputs.set_key("a", False)
    time.sleep(0.05)
    inputs.set_key("shift", False)
    time.sleep(0.8)
    after = last_text(log) or ""
    check("P6 shift as a flags change plus 'a' types 'A'", after == before + "A",
          {"before_tail": before[-5:], "after_tail": after[-6:]})


def motion_variants(inputs, log, start):
    """Post mouse moves in several ways; count the motion events the target logged for each."""
    Q = inputs.Quartz

    def post(dx, dy, *, deltas=True, source=True, tap=None, flags=True):
        x, y = inputs.cursor()
        event = Q.CGEventCreateMouseEvent(inputs._event_source() if source else None,
                                          Q.kCGEventMouseMoved, (x + dx, y + dy), Q.kCGMouseButtonLeft)
        if deltas:
            Q.CGEventSetIntegerValueField(event, Q.kCGMouseEventDeltaX, dx)
            Q.CGEventSetIntegerValueField(event, Q.kCGMouseEventDeltaY, dy)
        if flags:
            Q.CGEventSetFlags(event, 0)
        Q.CGEventPost(Q.kCGHIDEventTap if tap is None else tap, event)

    def steps():
        for _ in range(5):
            inputs.move_mouse(20, 10)
            time.sleep(0.03)

    def drag():
        inputs.set_mouse_button("left", True)
        for _ in range(3):
            time.sleep(0.03)
            inputs.move_mouse(10, 5)
        time.sleep(0.03)
        inputs.set_mouse_button("left", False)

    variants = {
        "c3_move_mouse": lambda: inputs.move_mouse(100, 50),
        "c3_five_steps": steps,
        "no_delta_fields": lambda: post(100, 50, deltas=False),
        "source_none": lambda: post(100, 50, source=False),
        "session_tap": lambda: post(100, 50, tap=Q.kCGSessionEventTap),
        "flags_untouched": lambda: post(100, 50, flags=False),
        "c3_drag": drag,
    }
    results = {}
    for name, action in variants.items():
        Q.CGWarpMouseCursorPosition(start)
        time.sleep(0.4)
        before = inputs.cursor()
        count = len(read_events(log))
        action()
        time.sleep(0.5)
        after = inputs.cursor()
        new = [e for e in read_events(log)[count:] if e["event"] in ("motion", "drag")]
        results[name] = {"cursor_moved": [after[0] - before[0], after[1] - before[1]],
                         "events": len(new), "sample": new[:5]}
    return results


def mouse_buttons_and_wheel(inputs, log, name):
    start = len(read_events(log))
    inputs.set_mouse_button("left", True)
    time.sleep(0.05)
    inputs.set_mouse_button("left", False)
    time.sleep(0.5)
    new = read_events(log)[start:]
    check(f"P5c {name}: a left click arrives as button 1 down and up",
          any(e["event"] == "buttondown" and e.get("num") == 1 for e in new)
          and any(e["event"] == "buttonup" and e.get("num") == 1 for e in new),
          [e for e in new if e["event"].startswith("button")])
    wheels = {}
    for clicks in (1, -1):
        start = len(read_events(log))
        inputs.scroll(clicks)
        time.sleep(0.5)
        wheels[f"scroll({clicks:+d})"] = [{k: v for k, v in e.items() if k not in ("t", "event")}
                                         for e in read_events(log)[start:] if e["event"] == "wheel"]
    check(f"P5d {name}: wheel steps arrive (sign recorded)", all(wheels.values()), wheels)


def p5_mouse_tk(inputs, log, bounds):
    import Quartz
    x, y, width, height = bounds
    start = (x + width / 2 - 100, y + height - 150)
    Quartz.CGWarpMouseCursorPosition(start)
    time.sleep(0.4)
    before = inputs.cursor()
    inputs.move_mouse(100, 50)
    time.sleep(0.5)
    after = inputs.cursor()
    moved = [round(after[0] - before[0], 3), round(after[1] - before[1], 3)]
    check("P5a a relative move (+100,+50) moves the cursor exactly", moved == [100, 50],
          {"before": before, "after": after, "moved": moved})
    variants = motion_variants(inputs, log, start)
    # Run 2: Tk 9.0 logs no Motion for a single posted jump after a warp (any way of posting),
    # but does for consecutive steps and drags; the AppKit window below gets every move.
    note("P5 Tk: motion events per way of posting a move", variants)
    mouse_buttons_and_wheel(inputs, log, "Tk")


def p5_appkit(inputs, out):
    """The same mouse checks against a plain AppKit window (NSEvent mouseMoved/deltaX)."""
    process, info, log, bounds = start_target(out, "appkit_target.py", "Lumine AppKit target", "appkit")
    if process is None:
        check("P5 AppKit target started", False, "see appkit-*-output.txt")
        return
    try:
        number = int(info["kCGWindowNumber"])
        note("AppKit target activate_window (AX)", str(activate_window(number)))
        time.sleep(1.0)
        x, y, width, height = bounds
        click(inputs, x + width / 2, y + height / 2)
        note("AppKit target foreground after click", {"foreground": foreground_game_window(),
                                                      "window": number, "pid": process.pid})
        start = (x + width / 2 - 150, y + height / 2 - 100)
        variants = motion_variants(inputs, log, start)
        note("P5 AppKit: motion events per way of posting a move", variants)
        moves = variants["c3_move_mouse"]["sample"]
        check("P5b AppKit: mouseMoved arrives with the raw delta (+100,+50)",
              any(e["event"] == "motion" and (e.get("dx"), e.get("dy")) == (100, 50) for e in moves),
              variants["c3_move_mouse"])
        mouse_buttons_and_wheel(inputs, log, "AppKit")
        start_count = len(read_events(log))
        for char in "wasd":
            inputs.set_key(char, True)
            time.sleep(0.03)
            inputs.set_key(char, False)
            time.sleep(0.03)
        time.sleep(0.5)
        chars = "".join(e.get("chars", "") for e in read_events(log)[start_count:] if e["event"] == "keydown")
        check("P4b AppKit: keyDown events carry the typed characters", chars == "wasd", chars)
        matrix = activation_matrix(process.pid)
        note("P8 activation matrix (AppKit target)", {"target": process.pid, "results": matrix})
    finally:
        process.kill()
        process.wait(timeout=10)


def p7_key_state(inputs):
    import Quartz
    sources = {"hid": Quartz.kCGEventSourceStateHIDSystemState,
               "combined": Quartz.kCGEventSourceStateCombinedSessionState}

    def state(*codes):
        return {name: {hex(code): bool(Quartz.CGEventSourceKeyState(source, code)) for code in codes}
                for name, source in sources.items()}

    idle = state(0x3B, 0x6F)
    inputs.set_key("ctrl", True)
    inputs.set_key("f12", True)
    time.sleep(0.15)
    held = state(0x3B, 0x6F)
    inputs.set_key("f12", False)
    inputs.set_key("ctrl", False)
    time.sleep(0.15)
    released = state(0x3B, 0x6F)
    check("P7a posted Ctrl+F12 shows in the HID system key state, and is released",
          all(held["hid"].values()) and not any(released["hid"].values()),
          {"idle": idle, "held": held, "released": released})
    flags = Quartz.CGEventSourceFlagsState(sources["hid"])
    check("P7b the Caps Lock flag is readable", isinstance(flags, int),
          {"flags": hex(int(flags)), "capslock": bool(flags & Quartz.kCGEventFlagMaskAlphaShift)})
    inputs.set_key("w", True)
    inputs.set_mouse_button("right", True)
    time.sleep(0.15)
    during = {"w": bool(Quartz.CGEventSourceKeyState(sources["hid"], 0x0D)),
              "right": bool(Quartz.CGEventSourceButtonState(sources["hid"], Quartz.kCGMouseButtonRight))}
    inputs.release_all()
    time.sleep(0.15)
    after = {"w": bool(Quartz.CGEventSourceKeyState(sources["hid"], 0x0D)),
             "right": bool(Quartz.CGEventSourceButtonState(sources["hid"], Quartz.kCGMouseButtonRight))}
    check("P7c release_all() releases a held key and button", all(during.values())
          and not any(after.values()), {"during": during, "after": after})


def ax_raise_front_window(pid):
    """AXRaise the application's first window; returns the AXError (0 = success)."""
    import HIServices
    application = HIServices.AXUIElementCreateApplication(int(pid))
    error, windows = HIServices.AXUIElementCopyAttributeValue(application, HIServices.kAXWindowsAttribute,
                                                              None)
    if error or not windows:
        return f"no AX windows (AXError {error})"
    return int(HIServices.AXUIElementPerformAction(windows[0], HIServices.kAXRaiseAction))


def running_pid(bundle_id):
    from AppKit import NSRunningApplication
    apps = NSRunningApplication.runningApplicationsWithBundleIdentifier_(bundle_id)
    return int(apps[0].processIdentifier()) if apps else None


def calculator_front():
    """Launch Calculator (an app with a window, like a user switching away) or activate it."""
    pid = running_pid("com.apple.calculator")
    if pid is None:
        subprocess.run(["open", "-a", "Calculator"], capture_output=True, timeout=30)
        deadline = time.monotonic() + 10
        while pid is None and time.monotonic() < deadline:
            time.sleep(0.25)
            pid = running_pid("com.apple.calculator")
        return f"launched {pid}"
    return activate(pid)


def activation_matrix(pid):
    """Move the focus away in two ways, bring `pid` back in four; AX focus decides."""
    finder = running_pid("com.apple.finder")
    away = {"finder_nsrunning": lambda: activate(finder), "calculator": calculator_front}
    back = {"nsrunning_ignoring_other_apps": lambda: activate(pid),
            "ax_frontmost": lambda: ax_activate(pid),
            "ax_frontmost_and_raise": lambda: [ax_activate(pid), ax_raise_front_window(pid)],
            "nsrunning_and_ax_frontmost": lambda: [activate(pid), ax_activate(pid)]}
    results = {}
    for away_name, leave in away.items():
        for back_name, come_back in back.items():
            left = leave()
            time.sleep(1.2)
            away_pid = ax_focused_pid()
            returned = come_back()
            time.sleep(1.2)
            home_pid = ax_focused_pid()
            results[f"{away_name} -> {back_name}"] = {
                "leave": left, "away_pid": away_pid, "back": returned, "home_pid": home_pid,
                "left": away_pid != pid, "returned": home_pid == pid}
    return results


def p8_windows(target, info):
    number = int(info["kCGWindowNumber"])
    title = str(info.get("kCGWindowName") or "")
    found = front_window(window_infos(), target.pid)
    check("P8a CGWindowList finds the target's CGWindowID by pid, title readable",
          found == number and title == TITLE, {"found": found, "window": number, "title": title})
    matrix = activation_matrix(target.pid)
    note("P8 activation matrix (Tk target)", {"target": target.pid, "results": matrix})
    working = sorted({key.split(" -> ")[1] for key, r in matrix.items() if r["left"] and r["returned"]})
    always = [name for name in ("nsrunning_ignoring_other_apps", "ax_frontmost", "ax_frontmost_and_raise",
                                "nsrunning_and_ax_frontmost")
              if all(r["left"] and r["returned"] for key, r in matrix.items() if key.endswith(name))]
    check("P8b an activation method brings the target back after Finder and after Calculator",
          bool(always), {"works_every_time": always, "works_sometimes": working})
    error = activate_window(number)
    time.sleep(1.0)
    from_thread = {}
    worker = threading.Thread(target=lambda: from_thread.update(result=foreground_game_window()))
    worker.start()
    worker.join(10)
    started = time.perf_counter()
    for _ in range(100):
        foreground_game_window()
    per_call_ms = round((time.perf_counter() - started) * 10, 3)
    check("P8d foreground_game_window (AX) works from a worker thread (and is cheap)",
          from_thread.get("result") == (number, target.pid),
          {"thread": from_thread.get("result"), "per_call_ms": per_call_ms,
           "activate_error": str(error)})


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--capture-child", action="store_true")
    parser.add_argument("--variant", default="c4")
    parser.add_argument("--label", default="main")
    parser.add_argument("--seconds", type=float, default=5)
    args = parser.parse_args()
    args.out = args.out.resolve()
    args.out.mkdir(parents=True, exist_ok=True)
    if args.capture_child:
        return capture_child(args)
    target = None
    try:
        if not p1_imports():
            return 1
        p2_permissions()
        target, info, log, bounds = start_target(args.out, "target_window.py", TITLE, "target")
        if target is None:
            check("target window started", False, "see target-*-output.txt")
            return 1
        number = int(info["kCGWindowNumber"])
        note("activate target (AX)", str(activate_window(number)))
        time.sleep(1.0)
        note("frontmost after starting the target", frontmost())

        attempts = {}
        for variant in ("c4", "init", "nsapp", "spin", "queue"):
            attempts[variant] = run_capture(args.out, variant, "main" if variant == "c4" else variant, 5)
            if capture_ok(attempts[variant]):
                break
        working = next((v for v, r in attempts.items() if capture_ok(r)), None)
        check("P3 SCStream captures >= 5 BGRA frames with magenta in 5 s (C4 code as planned)",
              capture_ok(attempts["c4"]), attempts["c4"])
        if working != "c4":
            note("P3 variants", {"working": working, "attempts": attempts})

        inputs = Input()
        p4_p6_keys(inputs, log, bounds)
        if working:
            after = run_capture(args.out, working, "after-input", 1.5)
            note("capture after input", {k: after.get(k) for k in ("frames", "last_frame", "errors")})
        p5_mouse_tk(inputs, log, bounds)
        p7_key_state(inputs)
        p8_windows(target, info)

        target.kill()
        target.wait(timeout=10)
        target = None
        time.sleep(1.0)
        check("P8c a closed window no longer exists", window_info(number) is None, number)
        p5_appkit(inputs, args.out)
    except Exception as exc:
        import traceback
        check("probe finished without an exception", False, traceback.format_exc()[-3000:])
        print(repr(exc), file=sys.stderr)
    finally:
        if target is not None:
            target.kill()
        (args.out / "probe.json").write_text(json.dumps(RESULTS, indent=2, default=str))
        report = os.environ.get("GITHUB_STEP_SUMMARY")
        if report:
            with open(report, "a", encoding="utf-8") as fout:
                fout.write(f"### macOS probe ({platform.mac_ver()[0]})\n\n| Check | Result |\n|---|---|\n")
                for item in RESULTS["checks"]:
                    fout.write(f"| {item['name']} | {'pass' if item['ok'] else '**FAIL**'} |\n")
    return 0 if RESULTS["checks"] and all(c["ok"] for c in RESULTS["checks"]) else 1


if __name__ == "__main__":
    sys.exit(main())
