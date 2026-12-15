#!/usr/bin/env python3
"""Dev helper: launch the GUI, wait, screenshot the window, quit.

Usage: python3 screenshot_gui.py OUT.png [SECONDS] [-- COMMAND...]
"""
import subprocess
import sys
import os

from PIL import Image

from cmd_gui import CmdGuiApp

out = sys.argv[1]
seconds = float(sys.argv[2]) if len(sys.argv) > 2 else 2.5
command = " ".join(sys.argv[4:]) if "--" in sys.argv else None

app = CmdGuiApp(command=command)
app.attributes("-topmost", True)
app.update()


def shot():
    app.update_idletasks()
    x, y = app.winfo_rootx(), app.winfo_rooty()
    w, h = app.winfo_width(), app.winfo_height()
    sw, sh = app.winfo_screenwidth(), app.winfo_screenheight()
    tmp = out + ".full.png"
    subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-f", "x11grab",
                    "-video_size", f"{sw}x{sh}", "-i", os.environ.get("DISPLAY", ":0"),
                    "-frames:v", "1", tmp], check=False)
    try:
        Image.open(tmp).crop((x, y, x + w, y + h)).save(out)
        print("saved", out, "window", (x, y, w, h))
    except Exception as exc:  # noqa: BLE001
        print("crop failed:", exc)
    app.destroy()


app.after(int(seconds * 1000), shot)
app.mainloop()
