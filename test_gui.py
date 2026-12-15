#!/usr/bin/env python3
"""GUI interaction tests (needs a display; run under xvfb-run if headless)."""
import time
import unittest
from types import SimpleNamespace

from cmd_gui import CmdGuiApp


def pump(app, seconds):
    end = time.time() + seconds
    while time.time() < end:
        app.update()
        time.sleep(0.01)


class GuiTest(unittest.TestCase):
    def setUp(self):
        self.app = CmdGuiApp(command="cat")
        self.app.refresh_models = lambda: None  # keep `cmd --list-models` out of tests
        self.app.model_selector.set("", notify=False)
        self.app.model_selector.set_pricing({})
        pump(self.app, 0.7)  # auto-start fires after 250 ms

    def tearDown(self):
        try:
            if self.app.session and self.app.session.running:
                self.app.session.terminate()
            pump(self.app, 0.2)
            self.app.destroy()
        except Exception:  # noqa: BLE001
            pass

    def press(self, keysym, char=None, ctrl=False, shift=False, alt=False):
        state = (4 if ctrl else 0) | (1 if shift else 0) | (8 if alt else 0)
        self.app.view._on_key(SimpleNamespace(
            keysym=keysym, char=char if char is not None else "", state=state))

    def screen_text(self):
        return "\n".join(self.app.view.screen.text())

    def test_session_started(self):
        self.assertIsNotNone(self.app.session)
        self.assertTrue(self.app.session.running)

    def test_typing_roundtrip(self):
        for ch in "hello":
            self.press(ch, ch)
        pump(self.app, 0.5)
        self.assertIn("hello", self.screen_text())
        self.press("BackSpace")
        pump(self.app, 0.3)
        text = self.screen_text()
        self.assertIn("hell", text)
        self.assertNotIn("hello", text)

    def test_enter_and_new_line(self):
        row_before = self.app.view.screen.row
        self.press("Return", "\r")
        pump(self.app, 0.4)
        self.assertGreater(self.app.view.screen.row, row_before)

    def test_ctrl_c_stops_process(self):
        self.press("c", ctrl=True)
        pump(self.app, 1.2)
        self.assertFalse(self.app.session.running)

    def test_ctrl_c_sequence(self):
        seq = self.app.view._key_sequence("c", "\x03", True, False, False)
        self.assertEqual(seq, "\x03")

    def test_f5_f6_not_swallowed(self):
        # F5/F6 must pass through so the root restart/stop bindings fire
        v = self.app.view
        self.assertIsNone(v._on_key(SimpleNamespace(
            keysym="F5", char="", state=0)))
        self.assertIsNone(v._on_key(SimpleNamespace(
            keysym="F6", char="", state=0)))

    def test_arrow_keys(self):
        v = self.app.view
        self.assertEqual(v._key_sequence("Up", "", False, False, False), "\x1b[A")
        self.assertEqual(v._key_sequence("Up", "", True, False, False), "\x1b[1;5A")
        self.assertEqual(v._key_sequence("Left", "", False, True, False), "\x1b[1;2D")
        v.screen.app_cursor_keys = True
        self.assertEqual(v._key_sequence("Up", "", False, False, False), "\x1bOA")
        v.screen.app_cursor_keys = False

    def test_resize_propagates(self):
        old_view = self.app.view.size()
        old_pty = self.app.session._size
        self.app.geometry("820x520")
        pump(self.app, 0.8)
        self.assertNotEqual(old_view, self.app.view.size())
        self.assertNotEqual(old_pty, self.app.session._size)

    def test_restart(self):
        old_pid = self.app.session.pid
        self.app.restart_session()
        pump(self.app, 1.0)
        self.assertIsNotNone(self.app.session)
        self.assertNotEqual(self.app.session.pid, old_pid)
        self.assertTrue(self.app.session.running)

    def test_zoom(self):
        old_h = self.app.view.cell_h
        self.app.view.zoom(2)
        pump(self.app, 0.3)
        self.assertGreater(self.app.view.cell_h, old_h)
        self.app.view.zoom(0)
        pump(self.app, 0.3)
        self.assertEqual(self.app.view.cell_h, old_h)

    # ---------------------------------------------------------------- models
    def test_model_selector_filter_and_choose(self):
        sel = self.app.model_selector
        sel.set_models([("moonshotai/kimi-k2.5", "multimodal frontend coding"),
                        ("qwen/qwen4-max", "flagship coding")])
        sel.open()
        self.assertTrue(sel.is_open())
        sel._filter.set("kimi")
        self.app.update()
        self.assertEqual(list(sel.listbox.get(0, "end")),
                         ["moonshotai/kimi-k2.5"])
        sel.listbox.selection_clear(0, "end")
        sel.listbox.selection_set(0)
        sel._choose_selected()
        self.app.update()
        self.assertEqual(sel.get(), "moonshotai/kimi-k2.5")
        self.assertFalse(sel.is_open())

    def test_model_selector_default_clears(self):
        sel = self.app.model_selector
        sel.set("qwen/qwen4-max")
        sel.set_models([("qwen/qwen4-max", "flagship coding")])
        sel.open()
        sel._filter.set("")
        self.app.update()
        sel.listbox.selection_set(0)  # "(default)"
        sel._choose_selected()
        self.assertEqual(sel.get(), "")

    def test_effective_command_with_model(self):
        self.app.command_var.set("cmd")
        self.app.model_selector.set("qwen/qwen4-max")
        self.assertEqual(self.app._effective_command(),
                         "cmd -m qwen/qwen4-max")
        # an explicit -m in the command wins
        self.app.command_var.set("cmd -m other/model")
        self.assertEqual(self.app._effective_command(), "cmd -m other/model")
        self.app.model_selector.set("")

    def test_model_filters_by_description(self):
        sel = self.app.model_selector
        sel.set_models([("a/one", "fast coding model"),
                        ("b/two", "vision model")])
        sel.open()
        sel._filter.set("vision")
        self.app.update()
        self.assertEqual(list(sel.listbox.get(0, "end")), ["b/two"])

    def test_pricing_shown_in_drawer(self):
        sel = self.app.model_selector
        sel.set_models([("qwen/qwen4-max", "flagship")])
        sel.set_pricing({"qwen/qwen4-max": {
            "name": "Qwen 4 Max", "context": "1M", "intelligence": "40.2",
            "input": "$1.50", "output": "$4.50", "cache_read": "$0.10",
            "cache_write": "—", "caps": ""}})
        sel.open()
        sel._filter.set("qwen")
        self.app.update()
        row = sel.listbox.get(0)
        self.assertIn("qwen/qwen4-max", row)
        self.assertIn("in $1.5", row)
        self.assertIn("out $4.5", row)
        sel.listbox.selection_clear(0, "end")
        sel.listbox.selection_set(0)
        sel._show_details()
        details = sel.details.cget("text")
        self.assertIn("Qwen 4 Max", details)
        self.assertIn("ctx 1M", details)
        self.assertIn("output $4.50", details)


if __name__ == "__main__":
    unittest.main(verbosity=2)
