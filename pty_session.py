"""PTY-backed child process management for cmd-gui.

Spawns a command inside a pseudo-terminal, streams its output to a callback
on a reader thread, forwards keyboard input, propagates window resizes and
terminates the whole process group cleanly.
"""
from __future__ import annotations

import errno
import fcntl
import os
import pty
import select
import shlex
import signal
import struct
import subprocess
import termios
import threading


class PtySession:
    """A command running inside a pty."""

    def __init__(self, command, cwd=None, env=None, on_output=None, on_exit=None):
        self.command = command
        self.cwd = cwd or os.path.expanduser("~")
        self.env = env
        self.on_output = on_output or (lambda _b: None)
        self.on_exit = on_exit or (lambda _code: None)
        self.pid = None
        self.fd = None
        self.proc = None
        self._closed = False
        self._reader = None
        self._lock = threading.Lock()
        self._size = (80, 24)

    # ----------------------------------------------------------------- start
    def start(self):
        if self.pid is not None:
            raise RuntimeError("session already started")
        argv = shlex.split(self.command)
        if not argv:
            raise ValueError("empty command")

        env = dict(os.environ if self.env is None else self.env)
        env.setdefault("TERM", "xterm-256color")
        env.setdefault("COLORTERM", "truecolor")
        env.setdefault("LANG", "C.UTF-8")
        env.pop("COLUMNS", None)
        env.pop("LINES", None)

        master, slave = pty.openpty()

        def _attach_tty():
            # the pty must be the child's controlling terminal so that
            # ^C/^Z from the terminal generate signals for the foreground job
            try:
                fcntl.ioctl(slave, termios.TIOCSCTTY, 0)
            except OSError:
                pass

        try:
            self.proc = subprocess.Popen(
                argv, cwd=self.cwd, env=env,
                stdin=slave, stdout=slave, stderr=slave,
                start_new_session=True, close_fds=True,
                preexec_fn=_attach_tty if os.name == "posix" else None,
            )
        finally:
            os.close(slave)
        self.pid = self.proc.pid
        self.fd = master
        self.resize(*self._size)
        self._reader = threading.Thread(target=self._read_loop, daemon=True,
                                        name="pty-reader")
        self._reader.start()

    # ------------------------------------------------------------------ read
    def _read_loop(self):
        fd = self.fd
        while not self._closed:
            try:
                r, _, _ = select.select([fd], [], [], 0.2)
            except (OSError, ValueError):
                break
            if not r:
                continue
            try:
                data = os.read(fd, 65536)
            except OSError as exc:
                if exc.errno == errno.EIO:  # child exited
                    break
                if exc.errno == errno.EINTR:
                    continue
                break
            if not data:
                break
            self.on_output(data)
        code = self._wait_exit()
        self._closed = True
        try:
            os.close(fd)
        except OSError:
            pass
        self.fd = None
        self.on_exit(code)

    def _wait_exit(self):
        try:
            return self.proc.wait()
        except (OSError, AttributeError):
            return -1

    # ----------------------------------------------------------------- write
    def write(self, data):
        if self.fd is None or self._closed:
            return
        if isinstance(data, str):
            data = data.encode()
        with self._lock:
            view = memoryview(data)
            while view:  # pty writes can be partial: keep pushing the rest
                try:
                    n = os.write(self.fd, view)
                except OSError:
                    break
                view = view[n:]

    # ---------------------------------------------------------------- resize
    def resize(self, cols, rows):
        self._size = (cols, rows)
        if self.fd is None:
            return
        try:
            fcntl.ioctl(self.fd, termios.TIOCSWINSZ,
                        struct.pack("HHHH", rows, cols, 0, 0))
        except OSError:
            pass

    # --------------------------------------------------------------- control
    @property
    def running(self):
        return self.pid is not None and not self._closed

    def interrupt(self):
        """Send Ctrl-C to the foreground process group."""
        if self.pid and not self._closed:
            try:
                os.killpg(os.getpgid(self.pid), signal.SIGINT)
            except OSError:
                pass

    def terminate(self):
        if not self.pid or self._closed:
            return
        try:
            os.killpg(os.getpgid(self.pid), signal.SIGHUP)
        except OSError:
            return

        def _force():
            try:
                os.killpg(os.getpgid(self.pid), signal.SIGKILL)
            except OSError:
                pass

        timer = threading.Timer(2.0, _force)
        timer.daemon = True
        timer.start()


class SubprocessSession:
    """Fallback pipe-based session for platforms without pty (Windows)."""

    def __init__(self, command, cwd=None, env=None, on_output=None, on_exit=None):
        self.command = command
        self.cwd = cwd or os.path.expanduser("~")
        self.env = env
        self.on_output = on_output or (lambda _b: None)
        self.on_exit = on_exit or (lambda _code: None)
        self.proc = None
        self._closed = False
        self._lock = threading.Lock()

    def start(self):
        env = dict(os.environ if self.env is None else self.env)
        env.setdefault("TERM", "xterm-256color")
        self.proc = subprocess.Popen(
            shlex.split(self.command, posix=os.name == "posix"),
            cwd=self.cwd, env=env,
            stdin=subprocess.PIPE, stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT, bufsize=0,
            creationflags=getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0),
        )
        threading.Thread(target=self._reader, daemon=True).start()

    def _reader(self):
        while True:
            data = self.proc.stdout.read(4096)
            if not data:
                break
            self.on_output(data)
        code = self.proc.wait()
        self._closed = True
        self.on_exit(code)

    @property
    def running(self):
        return self.proc is not None and self.proc.poll() is None

    def write(self, data):
        if self.proc and self.proc.stdin:
            if isinstance(data, str):
                data = data.encode()
            try:
                with self._lock:
                    self.proc.stdin.write(data)
                    self.proc.stdin.flush()
            except OSError:
                pass

    def resize(self, cols, rows):
        pass

    def interrupt(self):
        if self.proc and self.proc.poll() is None:
            try:
                self.proc.send_signal(signal.CTRL_BREAK_EVENT)
            except (OSError, AttributeError):
                self.proc.terminate()

    def terminate(self):
        if self.proc and self.proc.poll() is None:
            self.proc.terminate()


def make_session(command, cwd=None, env=None, on_output=None, on_exit=None):
    """Pick the best session implementation for this platform."""
    kwargs = dict(command=command, cwd=cwd, env=env,
                  on_output=on_output, on_exit=on_exit)
    if os.name == "posix":
        return PtySession(**kwargs)
    return SubprocessSession(**kwargs)
