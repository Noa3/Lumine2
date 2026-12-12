"""Stand-in game window for the macOS smoke: logs input as JSON lines and animates."""
import json
import sys
import time
import tkinter as tk

log = open(sys.argv[1], "a", buffering=1)
root = tk.Tk()
root.title(sys.argv[2])
root.geometry("640x480+200+150")
text = tk.Text(root, height=4)
text.pack(fill="x")
canvas = tk.Canvas(root, width=640, height=400, bg="#ff00ff", highlightthickness=0)
canvas.pack(fill="both", expand=True)
square = canvas.create_rectangle(0, 20, 60, 80, fill="black")


def record(kind, **fields):
    log.write(json.dumps({"t": time.monotonic(), "event": kind, **fields}) + "\n")


root.bind_all("<KeyPress>", lambda e: record("keydown", keysym=e.keysym, char=e.char))
root.bind_all("<KeyRelease>", lambda e: record("keyup", keysym=e.keysym))
root.bind_all("<ButtonPress>", lambda e: record("buttondown", num=e.num))
root.bind_all("<ButtonRelease>", lambda e: record("buttonup", num=e.num))
root.bind_all("<Motion>", lambda e: record("motion", x=e.x_root, y=e.y_root))
root.bind_all("<MouseWheel>", lambda e: record("wheel", delta=e.delta))


def tick(x=[0]):
    x[0] = (x[0] + 8) % 580
    canvas.coords(square, x[0], 20, x[0] + 60, 80)
    root.after(33, tick)


def dump():
    record("text", value=text.get("1.0", "end-1c"))
    root.after(250, dump)


root.after(33, tick)
root.after(250, dump)
root.lift()
root.attributes("-topmost", True)
root.after(500, lambda: root.attributes("-topmost", False))
text.focus_force()
root.mainloop()
