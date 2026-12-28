#!/usr/bin/env python3
"""
Shelf Auditor - Windows launcher.

Starts the SAME web app the Docker edition runs, locally on your PC
(http://127.0.0.1:8710), and opens it in your browser. One codebase, one
interface, every feature. Close the small status window to stop.

This file is also what ShelfAuditor-vX.Y.Z.exe is built from (build_exe.py).

Needs Python 3.10+ and:  pip install flask requests waitress
(or double-click install-requirements.bat once).
"""
import os
import sys
import time
import threading
import urllib.request
import webbrowser
import importlib.util

FROZEN = getattr(sys, "frozen", False)      # running as the .exe
HERE = getattr(sys, "_MEIPASS", None) or os.path.dirname(os.path.abspath(__file__))
if not FROZEN:
    os.chdir(HERE)
sys.path.insert(0, HERE)
PORT = int(os.environ.get("PORT", "8710"))
URL = f"http://127.0.0.1:{PORT}"


def _msg(title, text, error=False):
    try:
        import tkinter as tk
        from tkinter import messagebox
        root = tk.Tk(); root.withdraw()
        (messagebox.showerror if error else messagebox.showinfo)(title, text)
        root.destroy()
    except Exception:
        print(text)


missing = [] if FROZEN else [m for m in ("flask", "requests", "waitress") if importlib.util.find_spec(m) is None]
if missing:
    _msg("Shelf Auditor - setup needed",
         "These Python packages are missing:  " + ", ".join(missing) +
         "\n\nDouble-click install-requirements.bat (or run:\n"
         "    pip install flask requests waitress\nin a Command Prompt), then start me again.",
         error=True)
    sys.exit(1)

import shelf_auditor as webapp   # noqa: E402  (the shared web app)


def running():
    """Is Shelf Auditor answering at our address?"""
    try:
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        return b"<title>Shelf Auditor" in opener.open(URL, timeout=2).read(4000)
    except Exception:
        return False


if running():                       # started twice: just show the page again
    webbrowser.open(URL)
    sys.exit(0)

webapp.LOOPBACK_ONLY = True
problem = []


def serve():
    from waitress import serve as _serve
    try:
        _serve(webapp.app, host="127.0.0.1", port=PORT, threads=8)
    except Exception as e:
        problem.append(e)


threading.Thread(target=serve, daemon=True).start()
for _ in range(50):
    if problem or running():
        break
    time.sleep(0.2)
if problem or not running():
    _msg("Shelf Auditor", f"Could not start on port {PORT}. Another program may be using it.\n\n"
         + (str(problem[0]) if problem else ""), error=True)
    sys.exit(1)
webbrowser.open(URL)

# A tiny status window: closing it stops the server.
try:
    import tkinter as tk
    from tkinter import ttk
    root = tk.Tk()
    root.title("Shelf Auditor")
    root.geometry("420x150")
    root.resizable(False, False)
    try:
        root.iconbitmap(os.path.join(HERE, "ShelfAuditor.ico"))
    except Exception:
        pass   # icon is cosmetic - never block startup
    ttk.Label(root, text=f"Shelf Auditor v{webapp.__version__} is running.",
              font=("Segoe UI", 11, "bold")).pack(pady=(18, 4))
    ttk.Label(root, text=f"It opened in your browser at  {URL}").pack()
    ttk.Label(root, text="If it didn't, click below. Close this window to stop.").pack(pady=(2, 8))
    ttk.Button(root, text="Open in browser", command=lambda: webbrowser.open(URL)).pack()
    root.mainloop()
except Exception:
    print(f"Running at {URL} - press Ctrl+C to stop.")
    try:
        while True:
            time.sleep(3600)
    except KeyboardInterrupt:
        pass
