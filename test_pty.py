#!/usr/bin/env python3
"""Headless tests for the pty session layer."""
import sys
import threading
import time
import unittest

from pty_session import PtySession


class PtySessionTest(unittest.TestCase):
    def collect(self, session, timeout=5.0):
        chunks = []
        session.on_output = chunks.append
        session.start()
        deadline = time.time() + timeout
        while time.time() < deadline:
            if b"__done__" in b"".join(chunks):
                break
            time.sleep(0.02)
        return b"".join(chunks)

    def test_output_stream(self):
        out = self.collect(PtySession(
            f'{sys.executable} -c "print(\\"hello from pty\\"); '
            f'print(\\"__done__\\")"'))
        self.assertIn(b"hello from pty", out)

    def test_input_roundtrip(self):
        got = []
        s = PtySession(f'{sys.executable} -c '
                       f'"import sys; line = sys.stdin.readline(); '
                       f'print(\\"got:\\" + line.strip())"')
        s.on_output = got.append
        s.start()
        time.sleep(0.2)
        s.write("ping\n")
        deadline = time.time() + 5
        while time.time() < deadline and b"got:ping" not in b"".join(got):
            time.sleep(0.02)
        self.assertIn(b"got:ping", b"".join(got))

    def test_exit_code(self):
        codes = []
        s = PtySession(f'{sys.executable} -c "raise SystemExit(3)"',
                       on_exit=codes.append)
        s.start()
        deadline = time.time() + 5
        while time.time() < deadline and not codes:
            time.sleep(0.02)
        self.assertEqual(codes, [3])

    def test_resize(self):
        got = []
        s = PtySession(f'{sys.executable} -c "'
                       f'import os, time; '
                       f'time.sleep(0.3); '
                       f'print(os.get_terminal_size()); '
                       f'time.sleep(0.3)"')
        s.on_output = got.append
        s.start()
        s.resize(100, 30)
        time.sleep(0.2)
        deadline = time.time() + 5
        while time.time() < deadline and b"columns=100" not in b"".join(got):
            time.sleep(0.02)
        out = b"".join(got)
        self.assertIn(b"columns=100", out)
        self.assertIn(b"lines=30", out)

    def test_large_write(self):
        got = []
        s = PtySession(f'{sys.executable} -c '
                       f'"import sys; '
                       f'data = sys.stdin.buffer.read(512 * 1024); '
                       f'print(len(data)); print(\\"__done__\\")"')
        s.on_output = got.append
        s.start()
        time.sleep(0.2)
        # 512 KiB in >4 KiB lines: exercises partial-write delivery
        payload = (b"x" * 4095 + b"\n") * 128
        s.write(payload)
        deadline = time.time() + 15
        while time.time() < deadline and b"__done__" not in b"".join(got):
            time.sleep(0.02)
        self.assertIn(str(len(payload)).encode(), b"".join(got))

    def test_terminate(self):
        exits = []
        s = PtySession(f'{sys.executable} -c "import time; time.sleep(30)"',
                       on_exit=exits.append)
        s.start()
        time.sleep(0.2)
        self.assertTrue(s.running)
        s.terminate()
        deadline = time.time() + 5
        while time.time() < deadline and not exits:
            time.sleep(0.02)
        self.assertTrue(exits)
        self.assertFalse(s.running)


if __name__ == "__main__":
    unittest.main(verbosity=2)
