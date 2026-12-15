#!/usr/bin/env python3
"""Command Code GUI - a native desktop window for the `cmd` coding agent.

Run with:  python3 cmd_gui.py  [--command "cmd"] [--dir /path]
"""
from __future__ import annotations

import argparse
import json
import os
import queue
import shlex
import shutil
import subprocess
import sys
import threading
import tkinter as tk
from tkinter import filedialog, messagebox

from model_selector import ModelSelector, parse_models
from pty_session import make_session
from terminal_view import DEFAULT_BG, DEFAULT_FG, TerminalView

CONFIG_DIR = os.path.expanduser("~/.config/cmd-gui")
CONFIG_PATH = os.path.join(CONFIG_DIR, "config.json")
MODELS_CACHE = os.path.expanduser("~/.cache/cmd-gui/models.json")
PRICING_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                            "model_pricing.json")

BG = DEFAULT_BG
FG = DEFAULT_FG
BAR_BG = "#161b22"
MUTED = "#8b949e"
ACCENT = "#58a6ff"
GREEN = "#3fb950"
RED = "#f85149"


def load_config():
    try:
        with open(CONFIG_PATH) as f:
            return json.load(f)
    except (OSError, ValueError):
        return {}


def _write_json(path, data, indent=None):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w") as f:
        json.dump(data, f, indent=indent)
    os.replace(tmp, path)  # atomic: no half-written config on crash/kill


def save_config(cfg):
    try:
        _write_json(CONFIG_PATH, cfg, indent=2)
    except OSError:
        pass


def load_models_cache():
    try:
        with open(MODELS_CACHE) as f:
            data = json.load(f)
        return [(m["id"], m.get("desc", "")) for m in data if m.get("id")]
    except (OSError, ValueError, KeyError, TypeError):
        return []


def save_models_cache(models):
    try:
        _write_json(MODELS_CACHE, [{"id": m, "desc": d} for m, d in models])
    except OSError:
        pass


def load_pricing():
    """Pricing metadata extracted from the MOAT page (model_pricing.json)."""
    try:
        with open(PRICING_PATH) as f:
            return json.load(f).get("models", {})
    except (OSError, ValueError):
        return {}


class CmdGuiApp(tk.Tk):
    def __init__(self, command=None, workdir=None):
        super().__init__()
        self.cfg = load_config()
        self.title("Command Code GUI")
        self.configure(bg=BG)
        self.geometry(self.cfg.get("geometry", "1140x740"))
        self.minsize(640, 400)

        self.session = None
        self.queue = queue.Queue()
        self._closing = False
        self._models_loading = False

        self.command_var = tk.StringVar(
            value=command or self.cfg.get("command", "cmd"))
        self.dir_var = tk.StringVar(
            value=workdir or self.cfg.get("workdir") or os.path.expanduser("~"))
        self.status_var = tk.StringVar(value="stopped")
        self.size_var = tk.StringVar(value="")

        self._build_ui()
        self._build_menu()

        self.protocol("WM_DELETE_WINDOW", self._on_close)
        self.bind("<F5>", lambda e: self.restart_session())
        self.bind("<F6>", lambda e: self.stop_session())
        self._poll_id = None
        self.model_selector.set(self.cfg.get("model", ""), notify=False)
        self.model_selector.set_models(load_models_cache())
        self.after(25, self._poll_queue)
        self.after(250, self.start_session)
        self.after(600, self.refresh_models)

    # ------------------------------------------------------------------- UI
    def _button(self, parent, text, command, fg=FG, bg="#21262d"):
        return tk.Button(
            parent, text=text, command=command, fg=fg, bg=bg,
            activebackground="#30363d", activeforeground=FG,
            relief="flat", bd=0, padx=12, pady=4, cursor="hand2",
            highlightthickness=0, font=("DejaVu Sans", 10, "bold"),
        )

    def _build_ui(self):
        bar = tk.Frame(self, bg=BAR_BG, padx=10, pady=8)
        bar.pack(side="top", fill="x")

        tk.Label(bar, text="Command", fg=MUTED, bg=BAR_BG,
                 font=("DejaVu Sans", 9)).pack(side="left", padx=(0, 6))
        self.command_entry = tk.Entry(
            bar, textvariable=self.command_var, width=22,
            bg="#0d1117", fg=FG, insertbackground=FG, relief="flat",
            highlightthickness=1, highlightbackground="#30363d",
            highlightcolor=ACCENT, font=("DejaVu Sans Mono", 10))
        self.command_entry.pack(side="left", ipady=4, padx=(0, 12))

        tk.Label(bar, text="Directory", fg=MUTED, bg=BAR_BG,
                 font=("DejaVu Sans", 9)).pack(side="left", padx=(0, 6))
        self.dir_entry = tk.Entry(
            bar, textvariable=self.dir_var,
            bg="#0d1117", fg=FG, insertbackground=FG, relief="flat",
            highlightthickness=1, highlightbackground="#30363d",
            highlightcolor=ACCENT, font=("DejaVu Sans Mono", 10))
        self.dir_entry.pack(side="left", fill="x", expand=True, ipady=4)
        self._button(bar, "…", self._browse).pack(side="left", padx=(6, 12))

        self.start_btn = self._button(bar, "▶ Start", self.start_session,
                                      fg=GREEN)
        self.start_btn.pack(side="left", padx=(0, 6))
        self.stop_btn = self._button(bar, "■ Stop", self.stop_session, fg=RED)
        self.stop_btn.pack(side="left", padx=(0, 6))
        self._button(bar, "⟳ Restart", self.restart_session).pack(side="left")

        modelbar = tk.Frame(self, bg=BAR_BG, padx=10)
        modelbar.pack(side="top", fill="x", pady=(0, 8))
        self.model_selector = ModelSelector(
            modelbar,
            on_change=self._on_model_change,
            on_refresh=self.refresh_models,
        )
        self.model_selector.pack(fill="x", expand=True)
        self.model_selector.set_pricing(load_pricing())

        self.view = TerminalView(
            self,
            on_input=self._on_input,
            on_resize=self._on_terminal_resize,
            on_title=self._on_terminal_title,
            font_size=int(self.cfg.get("font_size", 11)),
        )
        self.view.pack(fill="both", expand=True)

        status = tk.Frame(self, bg=BAR_BG, padx=10, pady=3)
        status.pack(side="bottom", fill="x")
        tk.Label(status, textvariable=self.status_var, fg=MUTED, bg=BAR_BG,
                 font=("DejaVu Sans", 9)).pack(side="left")
        tk.Label(status, textvariable=self.size_var, fg=MUTED, bg=BAR_BG,
                 font=("DejaVu Sans", 9)).pack(side="right")

        self.command_entry.bind("<Return>", lambda e: self.restart_session())
        self.dir_entry.bind("<Return>", lambda e: self.restart_session())

    def _build_menu(self):
        menubar = tk.Menu(self)
        session = tk.Menu(menubar, tearoff=0)
        session.add_command(label="Start", command=self.start_session)
        session.add_command(label="Stop", command=self.stop_session)
        session.add_command(label="Restart", accelerator="F5",
                            command=self.restart_session)
        session.add_separator()
        session.add_command(label="Quit", command=self._on_close)
        menubar.add_cascade(label="Session", menu=session)

        view = tk.Menu(menubar, tearoff=0)
        view.add_command(label="Zoom In",
                         command=lambda: self.view.zoom(1))
        view.add_command(label="Zoom Out",
                         command=lambda: self.view.zoom(-1))
        view.add_command(label="Reset Zoom",
                         command=lambda: self.view.zoom(0))
        view.add_separator()
        view.add_command(label="Copy", command=self.view._copy)
        view.add_command(label="Paste", command=self.view._paste)
        view.add_command(label="Clear Scrollback",
                         command=self.clear_scrollback)
        view.add_separator()
        view.add_command(label="Refresh Model List", command=self.refresh_models)
        view.add_command(label="Clear Model",
                         command=lambda: self.model_selector.clear())
        menubar.add_cascade(label="View", menu=view)

        helpm = tk.Menu(menubar, tearoff=0)
        helpm.add_command(label="About", command=self._about)
        menubar.add_cascade(label="Help", menu=helpm)
        self.config(menu=menubar)

    def _about(self):
        messagebox.showinfo(
            "Command Code GUI",
            "A native desktop window for the Command Code CLI (cmd).\n\n"
            "Ctrl+Shift+C  copy      Ctrl+Shift+V  paste\n"
            "Ctrl+Shift+ + / -       zoom\n"
            "F5 restart             F6 stop")

    def _browse(self):
        path = filedialog.askdirectory(initialdir=self.dir_var.get() or "~")
        if path:
            self.dir_var.set(path)

    # -------------------------------------------------------------- session
    def start_session(self):
        if self.session and self.session.running:
            return
        command = self._effective_command()
        workdir = os.path.expanduser(self.dir_var.get().strip() or "~")
        if not command:
            return
        exe = shlex_first(command)
        if not shutil.which(exe):
            self.view.feed(f"\r\n\x1b[31mCommand not found: {exe}\x1b[0m\r\n")
            self.status_var.set(f"error: {exe} not found")
            return
        if not os.path.isdir(workdir):
            self.view.feed(f"\r\n\x1b[31mDirectory not found: {workdir}\x1b[0m\r\n")
            self.status_var.set("error: bad directory")
            return

        self.view.focus_set()
        self.view.text.focus_set()
        self.view.screen.reset()
        self.view._reset_text()
        self.view._draw_all()

        # Only report exits from the session that is still current, so a
        # restart's dying predecessor cannot overwrite the "running" status.
        holder = []

        def _on_exit(code):
            if holder and holder[0] is self.session:
                self.queue.put(("exit", code))

        session = make_session(
            command, cwd=workdir,
            on_output=lambda data: self.queue.put(("out", data)),
            on_exit=_on_exit,
        )
        holder.append(session)
        try:
            session.start()
        except Exception as exc:  # noqa: BLE001
            self.view.feed(f"\r\n\x1b[31mFailed to start: {exc}\x1b[0m\r\n")
            self.status_var.set("error")
            return
        self.session = session
        self.status_var.set(f"running · pid {session.pid}")
        self.title("Command Code GUI")

    def stop_session(self):
        if self.session and self.session.running:
            self.session.terminate()

    def restart_session(self):
        if self.session and self.session.running:
            self.session.terminate()
            old = self.session
            self.session = None
            self.after(150, self.start_session)
            return old
        self.start_session()

    def clear_scrollback(self):
        self.view.clear_scrollback()

    # ---------------------------------------------------------------- models
    def _on_model_change(self, _model):
        pass

    def _effective_command(self):
        """Command line to run, including the selected model."""
        base = self.command_var.get().strip()
        model = self.model_selector.get().strip()
        if not model:
            return base
        try:
            parts = shlex.split(base)
        except ValueError:
            parts = base.split()
        if "-m" in parts or "--model" in parts:
            return base
        return f"{base} -m {shlex.quote(model)}"

    def refresh_models(self):
        """Load the model list from `cmd --list-models` in the background."""
        if self._models_loading or not shutil.which("cmd"):
            return
        self._models_loading = True
        self.model_selector.set_loading(True)

        def worker():
            text = ""
            try:
                proc = subprocess.run(["cmd", "--list-models"],
                                      capture_output=True, text=True,
                                      timeout=90)
                text = proc.stdout or proc.stderr or ""
            except (OSError, subprocess.SubprocessError):
                text = ""
            self.queue.put(("models", text))

        threading.Thread(target=worker, daemon=True,
                         name="models-loader").start()

    # -------------------------------------------------------------- plumbing
    def _on_input(self, data):
        if self.session and self.session.running:
            self.session.write(data)

    def _on_terminal_resize(self, cols, rows):
        self.size_var.set(f"{cols}×{rows}")
        if self.session and self.session.running:
            self.session.resize(cols, rows)

    def _on_terminal_title(self, title):
        if title:
            self.title(f"{title} · Command Code GUI")

    def _poll_queue(self):
        try:
            for _ in range(200):
                kind, payload = self.queue.get_nowait()
                if kind == "out":
                    self.view.feed(payload)
                elif kind == "exit":
                    self.status_var.set(
                        f"exited ({payload})" if payload >= 0
                        else f"stopped (signal {-payload})")
                elif kind == "models":
                    self._models_loading = False
                    self.model_selector.set_loading(False)
                    models = parse_models(payload)
                    if models:
                        self.model_selector.set_models(models)
                        save_models_cache(models)
        except queue.Empty:
            pass
        except tk.TclError:
            return
        if not self._closing:
            try:
                self._poll_id = self.after(25, self._poll_queue)
            except tk.TclError:
                pass

    def _on_close(self):
        self._closing = True
        if self._poll_id:
            try:
                self.after_cancel(self._poll_id)
            except tk.TclError:
                pass
        cfg = {
            "command": self.command_var.get(),
            "workdir": self.dir_var.get(),
            "model": self.model_selector.get(),
            "font_size": self.view.font_size,
            "geometry": self.geometry(),
        }
        save_config(cfg)
        if self.session and self.session.running:
            self.session.terminate()
        self.destroy()


def shlex_first(command):
    parts = shlex.split(command)
    return parts[0] if parts else command


def main():
    parser = argparse.ArgumentParser(description="GUI for the Command Code CLI")
    parser.add_argument("--command", help="command to run (default: cmd)")
    parser.add_argument("--dir", help="working directory")
    args = parser.parse_args()
    app = CmdGuiApp(command=args.command, workdir=args.dir)
    app.mainloop()


if __name__ == "__main__":
    main()
