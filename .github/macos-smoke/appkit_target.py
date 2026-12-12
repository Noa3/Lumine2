"""Second stand-in window for the macOS probe, in plain AppKit (a native Mac game reads
NSEvents like this): logs mouse and key events, including the raw mouse deltas, as JSON lines.

    python appkit_target.py LOG TITLE
"""
import json
import sys
import time

from AppKit import (NSApplication, NSApplicationActivationPolicyRegular, NSBackingStoreBuffered,
                    NSColor, NSEvent, NSMakeRect, NSRectFill, NSScreen, NSView, NSWindow,
                    NSWindowStyleMaskClosable, NSWindowStyleMaskTitled)

log = open(sys.argv[1], "a", buffering=1)


def record(kind, event=None, **fields):
    if event is not None:
        location = NSEvent.mouseLocation()
        top = NSScreen.screens()[0].frame().size.height
        fields.update(x=location.x, y=top - location.y)
    log.write(json.dumps({"t": time.monotonic(), "event": kind, **fields}) + "\n")


class LogView(NSView):
    def acceptsFirstResponder(self):
        return True

    def acceptsFirstMouse_(self, event):
        return True

    def drawRect_(self, rect):
        NSColor.magentaColor().set()
        NSRectFill(rect)

    def mouseMoved_(self, event):
        record("motion", event, dx=event.deltaX(), dy=event.deltaY())

    def mouseDragged_(self, event):
        record("drag", event, dx=event.deltaX(), dy=event.deltaY())

    def mouseDown_(self, event):
        record("buttondown", event, num=1)

    def mouseUp_(self, event):
        record("buttonup", event, num=1)

    def rightMouseDown_(self, event):
        record("buttondown", event, num=3)

    def rightMouseUp_(self, event):
        record("buttonup", event, num=3)

    def scrollWheel_(self, event):
        record("wheel", event, delta=event.deltaY(), scrolling=event.scrollingDeltaY(),
               precise=bool(event.hasPreciseScrollingDeltas()),
               inverted=bool(event.isDirectionInvertedFromDevice()))

    def keyDown_(self, event):
        record("keydown", chars=event.characters(), code=event.keyCode())

    def keyUp_(self, event):
        record("keyup", code=event.keyCode())


app = NSApplication.sharedApplication()
app.setActivationPolicy_(NSApplicationActivationPolicyRegular)
top = NSScreen.screens()[0].frame().size.height
window = NSWindow.alloc().initWithContentRect_styleMask_backing_defer_(
    NSMakeRect(250, top - 150 - 480, 640, 480),
    NSWindowStyleMaskTitled | NSWindowStyleMaskClosable, NSBackingStoreBuffered, False)
window.setTitle_(sys.argv[2])
view = LogView.alloc().initWithFrame_(NSMakeRect(0, 0, 640, 480))
window.setContentView_(view)
window.setAcceptsMouseMovedEvents_(True)
window.makeFirstResponder_(view)
window.makeKeyAndOrderFront_(None)
app.activateIgnoringOtherApps_(True)
record("started")
app.run()
