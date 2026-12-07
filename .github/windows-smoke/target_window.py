"""A plain Win32 window that stands in for a game during the smoke test.

It paints its client area in one solid colour, so the harness can tell from
the frames the model server receives whether capture (and the window crop)
saw this window. Every keyboard and mouse message it receives is appended to
a JSONL file, so the harness can check that SendInput reached it.

Run with a copy of pythonw.exe named like a game executable, so the client
can attach to it with --process-name.
"""

import ctypes
from ctypes import wintypes
import json
import sys
import time

user32 = ctypes.WinDLL("user32", use_last_error=True)
gdi32 = ctypes.WinDLL("gdi32", use_last_error=True)
kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

LRESULT = ctypes.c_ssize_t
WNDPROC = ctypes.WINFUNCTYPE(LRESULT, wintypes.HWND, wintypes.UINT, wintypes.WPARAM,
                             wintypes.LPARAM)

WM_DESTROY = 0x0002
WM_ERASEBKGND = 0x0014
WM_KEYDOWN = 0x0100
WM_KEYUP = 0x0101
WM_SYSKEYDOWN = 0x0104
WM_SYSKEYUP = 0x0105
WM_MOUSEMOVE = 0x0200
WM_LBUTTONDOWN = 0x0201
WM_LBUTTONUP = 0x0202
WM_RBUTTONDOWN = 0x0204
WM_RBUTTONUP = 0x0205
WM_MOUSEWHEEL = 0x020A
WM_SETFOCUS = 0x0007
WM_KILLFOCUS = 0x0008
WM_TIMER = 0x0113
WS_OVERLAPPEDWINDOW = 0x00CF0000
WS_VISIBLE = 0x10000000
SW_SHOW = 5

NAMES = {
    WM_KEYDOWN: "keydown", WM_KEYUP: "keyup", WM_SYSKEYDOWN: "syskeydown",
    WM_SYSKEYUP: "syskeyup", WM_MOUSEMOVE: "mousemove", WM_LBUTTONDOWN: "lbuttondown",
    WM_LBUTTONUP: "lbuttonup", WM_RBUTTONDOWN: "rbuttondown", WM_RBUTTONUP: "rbuttonup",
    WM_MOUSEWHEEL: "mousewheel", WM_SETFOCUS: "setfocus", WM_KILLFOCUS: "killfocus",
}


class WNDCLASSW(ctypes.Structure):
    _fields_ = [("style", wintypes.UINT), ("lpfnWndProc", WNDPROC),
                ("cbClsExtra", ctypes.c_int), ("cbWndExtra", ctypes.c_int),
                ("hInstance", wintypes.HINSTANCE), ("hIcon", wintypes.HICON),
                ("hCursor", wintypes.HANDLE), ("hbrBackground", wintypes.HBRUSH),
                ("lpszMenuName", wintypes.LPCWSTR), ("lpszClassName", wintypes.LPCWSTR)]


class RECT(ctypes.Structure):
    _fields_ = [("left", ctypes.c_long), ("top", ctypes.c_long),
                ("right", ctypes.c_long), ("bottom", ctypes.c_long)]


user32.DefWindowProcW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM,
                                  wintypes.LPARAM]
user32.DefWindowProcW.restype = LRESULT
user32.CreateWindowExW.argtypes = [wintypes.DWORD, wintypes.LPCWSTR, wintypes.LPCWSTR,
                                   wintypes.DWORD, ctypes.c_int, ctypes.c_int, ctypes.c_int,
                                   ctypes.c_int, wintypes.HWND, wintypes.HMENU,
                                   wintypes.HINSTANCE, wintypes.LPVOID]
user32.CreateWindowExW.restype = wintypes.HWND
user32.FillRect.argtypes = [wintypes.HDC, ctypes.POINTER(RECT), wintypes.HBRUSH]
user32.GetClientRect.argtypes = [wintypes.HWND, ctypes.POINTER(RECT)]
gdi32.CreateSolidBrush.restype = wintypes.HBRUSH
gdi32.GetStockObject.restype = wintypes.HBRUSH
user32.GetDC.argtypes = [wintypes.HWND]
user32.GetDC.restype = wintypes.HDC
user32.ReleaseDC.argtypes = [wintypes.HWND, wintypes.HDC]
user32.SetTimer.argtypes = [wintypes.HWND, ctypes.c_size_t, wintypes.UINT, ctypes.c_void_p]


def main():
    log_path, title = sys.argv[1], sys.argv[2]
    width, height = int(sys.argv[3]), int(sys.argv[4])
    colour = int(sys.argv[5], 16)  # 0xRRGGBB
    r, g, b = (colour >> 16) & 255, (colour >> 8) & 255, colour & 255
    brush = gdi32.CreateSolidBrush(r | (g << 8) | (b << 16))  # COLORREF is 0x00BBGGRR
    log = open(log_path, "a", encoding="utf-8", buffering=1)

    def record(kind, **fields):
        log.write(json.dumps({"t": time.time(), "event": kind, **fields}) + "\n")

    # Like a game, an animated window keeps producing new frames; Windows
    # Graphics Capture only delivers a frame when the picture changes.
    animate = len(sys.argv) > 6 and sys.argv[6] == "animate"
    black = gdi32.GetStockObject(4)  # BLACK_BRUSH
    block = {"x": 0}

    @WNDPROC
    def wndproc(hwnd, message, wparam, lparam):
        if message == WM_TIMER:
            rect = RECT()
            user32.GetClientRect(hwnd, ctypes.byref(rect))
            dc = user32.GetDC(hwnd)
            old = RECT(block["x"], 0, block["x"] + 24, 24)
            user32.FillRect(dc, ctypes.byref(old), brush)
            block["x"] = (block["x"] + 8) % max(1, rect.right - 24)
            new = RECT(block["x"], 0, block["x"] + 24, 24)
            user32.FillRect(dc, ctypes.byref(new), black)
            user32.ReleaseDC(hwnd, dc)
            return 0
        if message == WM_ERASEBKGND:
            rect = RECT()
            user32.GetClientRect(hwnd, ctypes.byref(rect))
            user32.FillRect(wparam, ctypes.byref(rect), brush)
            return 1
        name = NAMES.get(message)
        if name is not None:
            fields = {}
            if message in (WM_KEYDOWN, WM_KEYUP, WM_SYSKEYDOWN, WM_SYSKEYUP):
                fields = {"vk": int(wparam), "scan": (int(lparam) >> 16) & 0xFF}
            elif message in (WM_MOUSEMOVE, WM_LBUTTONDOWN, WM_LBUTTONUP, WM_RBUTTONDOWN,
                             WM_RBUTTONUP):
                fields = {"x": ctypes.c_short(lparam & 0xFFFF).value,
                          "y": ctypes.c_short((lparam >> 16) & 0xFFFF).value}
            elif message == WM_MOUSEWHEEL:
                fields = {"delta": ctypes.c_short((wparam >> 16) & 0xFFFF).value}
            record(name, **fields)
        if message == WM_DESTROY:
            user32.PostQuitMessage(0)
            return 0
        return user32.DefWindowProcW(hwnd, message, wparam, lparam)

    instance = kernel32.GetModuleHandleW(None)
    cls = WNDCLASSW(lpfnWndProc=wndproc, hInstance=instance,
                    hCursor=user32.LoadCursorW(None, ctypes.c_void_p(32512)),
                    lpszClassName="LumineSmokeTarget")
    if not user32.RegisterClassW(ctypes.byref(cls)):
        raise ctypes.WinError(ctypes.get_last_error())
    hwnd = user32.CreateWindowExW(0, "LumineSmokeTarget", title,
                                  WS_OVERLAPPEDWINDOW | WS_VISIBLE, 40, 40, width, height,
                                  None, None, instance, None)
    if not hwnd:
        raise ctypes.WinError(ctypes.get_last_error())
    user32.ShowWindow(hwnd, SW_SHOW)
    user32.SetForegroundWindow(hwnd)
    if animate:
        user32.SetTimer(hwnd, 1, 50, None)
    record("created", hwnd=int(hwnd))
    msg = wintypes.MSG()
    while user32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
        user32.TranslateMessage(ctypes.byref(msg))
        user32.DispatchMessageW(ctypes.byref(msg))


if __name__ == "__main__":
    main()
