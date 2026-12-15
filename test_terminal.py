#!/usr/bin/env python3
"""Headless tests for the VT emulator."""
import unittest

from terminal import A_BOLD, A_ITALIC, A_UNDERLINE, DEFAULT, Screen


class ScreenTest(unittest.TestCase):
    def make(self, cols=10, rows=5, **kw):
        return Screen(cols=cols, rows=rows, **kw)

    def test_plain_text(self):
        s = self.make()
        s.feed(b"hello")
        self.assertEqual(s.text(0), "hello")
        self.assertEqual(s.cursor(), (0, 5))

    def test_crlf_and_scrollback(self):
        s = self.make(rows=3)
        s.feed(b"one\r\ntwo\r\nthree\r\nfour")
        self.assertEqual(s.text(2), "four")
        self.assertEqual([self._plain(l) for l in s.history], ["one"])
        self.assertEqual(s.text(0), "two")
        self.assertEqual(s.text(1), "three")

    def test_wrap(self):
        s = self.make(cols=5)
        s.feed(b"abcdefgh")
        self.assertEqual(s.text(0), "abcde")
        self.assertEqual(s.text(1), "fgh")
        self.assertEqual(s.cursor(), (1, 3))

    def test_cursor_motion(self):
        s = self.make()
        s.feed(b"\x1b[3;4H")
        self.assertEqual(s.cursor(), (2, 3))
        s.feed(b"\x1b[2A\x1b[1C")
        self.assertEqual(s.cursor(), (0, 4))
        s.feed(b"\x1b[H")
        self.assertEqual(s.cursor(), (0, 0))
        s.feed(b"ab\x1b[10D")
        self.assertEqual(s.cursor(), (0, 0))

    def test_sgr_basic(self):
        s = self.make()
        s.feed(b"\x1b[31mR\x1b[42mG\x1b[1;4mB\x1b[0mN")
        cells = s.line_cells(s.buffer[0])
        self.assertEqual(cells[0][0], "R")
        self.assertEqual(cells[0][1], 1)      # red
        self.assertEqual(cells[1][1], 1)      # fg kept
        self.assertEqual(cells[1][2], 2)      # green bg
        self.assertEqual(cells[2][3], A_BOLD | A_UNDERLINE)
        self.assertEqual(cells[3][1], DEFAULT)
        self.assertEqual(cells[3][3], 0)

    def test_sgr_256_and_truecolor(self):
        s = self.make()
        s.feed(b"\x1b[38;5;196mA\x1b[48;2;1;2;3mB")
        cells = s.line_cells(s.buffer[0])
        self.assertEqual(cells[0][1], 196)
        self.assertEqual(cells[1][1], 196)
        self.assertEqual(cells[1][2], (1, 2, 3))

    def test_sgr_colon_ext_color(self):
        s = self.make()
        s.feed(b"\x1b[38:5:196mA")
        cells = s.line_cells(s.buffer[0])
        self.assertEqual(cells[0][1], 196)

    def test_sgr_colon_subparams(self):
        s = self.make()
        # 4:3 is curly underline only: the subparam must not enable italic
        s.feed(b"\x1b[4:3mX")
        cells = s.line_cells(s.buffer[0])
        self.assertEqual(cells[0][3], A_UNDERLINE)

    def test_sgr_underline_color_consumed(self):
        s = self.make()
        # 58's extended-colour params must not leak into SGR 5 (blink)
        s.feed(b"\x1b[58;5;1mX")
        cells = s.line_cells(s.buffer[0])
        self.assertEqual(cells[0][3], 0)

    def test_can_aborts_escape_sequence(self):
        s = self.make()
        s.feed(b"\x1b[31;4\x18X")
        cells = s.line_cells(s.buffer[0])
        self.assertEqual(cells[0][0], "X")
        self.assertEqual(cells[0][1], DEFAULT)  # aborted red
        self.assertEqual(cells[0][3], 0)        # aborted underline

    def test_erase_line(self):
        s = self.make()
        s.feed(b"abcdef\x1b[2D\x1b[K")
        self.assertEqual(s.text(0), "abcd")
        s.feed(b"\x1b[2K")
        self.assertEqual(s.text(0), "")

    def test_erase_display(self):
        s = self.make(rows=3)
        s.feed(b"aaa\r\nbbb\r\nccc")
        s.feed(b"\x1b[2J")
        self.assertEqual(s.text(), ["", "", ""])

    def test_alt_screen(self):
        s = self.make(rows=3)
        s.feed(b"main")
        s.feed(b"\x1b[?1049h")
        self.assertTrue(s.alt_active)
        self.assertEqual(s.text(0), "")
        s.feed(b"\x1b[Halt")
        self.assertEqual(s.text(0), "alt")
        s.feed(b"\x1b[?1049l")
        self.assertFalse(s.alt_active)
        self.assertEqual(s.text(0), "main")
        self.assertEqual(s.cursor(), (0, 4))

    def test_scroll_region(self):
        s = self.make(rows=5)
        s.feed(b"l0\r\nl1\r\nl2\r\nl3\r\nl4")
        s.feed(b"\x1b[2;4r")     # region rows 1..3 (0-based)
        s.feed(b"\x1b[4;1H")     # bottom of region
        s.feed(b"\r\nX")
        # scrolling happened inside the region only
        self.assertEqual(s.text(0), "l0")
        self.assertEqual(s.text(1), "l2")
        self.assertEqual(s.text(2), "l3")
        self.assertEqual(s.text(3), "X")
        self.assertEqual(s.text(4), "l4")
        self.assertEqual(s.history, [])

    def test_insert_delete_lines(self):
        s = self.make(rows=4)
        s.feed(b"a\r\nb\r\nc\r\nd")
        s.feed(b"\x1b[2;1H\x1b[L")
        self.assertEqual(s.text(), ["a", "", "b", "c"])
        s.feed(b"\x1b[M")
        self.assertEqual(s.text(), ["a", "b", "c", ""])

    def test_wide_chars(self):
        s = self.make(cols=6)
        s.feed("你好".encode())
        self.assertEqual(s.text(0), "你好")
        self.assertEqual(s.cursor(), (0, 4))
        # overwriting the continuation half clears the whole glyph
        s.feed(b"\x1b[1;2Hx")
        self.assertEqual(s.text(0), " x好")

    def test_combining(self):
        s = self.make()
        s.feed("e\u0301".encode())
        cells = s.line_cells(s.buffer[0])
        self.assertEqual(cells[0][0], "e\u0301")
        self.assertEqual(s.cursor(), (0, 1))

    def test_utf8_split(self):
        s = self.make()
        data = "héllo".encode()
        for i in range(len(data)):
            s.feed(data[i:i + 1])
        self.assertEqual(s.text(0), "héllo")

    def test_osc_title(self):
        titles = []
        s = self.make(on_title=titles.append)
        s.feed(b"\x1b]0;My Title\x07")
        self.assertEqual(titles, ["My Title"])
        s.feed(b"\x1b]2;Other\x1b\\")
        self.assertEqual(titles, ["My Title", "Other"])

    def test_dsr_response(self):
        replies = []
        s = self.make(on_response=replies.append)
        s.feed(b"ab\x1b[6n")
        self.assertEqual(replies, ["\x1b[1;3R"])
        s.feed(b"\x1b[5n")
        self.assertEqual(replies[-1], "\x1b[0n")

    def test_backspace_tab(self):
        s = self.make()
        s.feed(b"abc\x08X")
        self.assertEqual(s.text(0), "abX")
        s.feed(b"\r\tY")
        self.assertEqual(s.line_cells(s.buffer[0])[8][0], "Y")

    def test_resize(self):
        s = self.make(cols=10, rows=5)
        s.feed(b"0123456789xxxx")
        self.assertEqual(s.text(0), "0123456789")
        s.resize(5, 3)
        self.assertEqual(s.text(0), "01234")
        self.assertEqual(s.rows, 3)
        s.resize(12, 6)
        self.assertEqual(s.text(0), "01234")
        self.assertEqual(s.rows, 6)

    def test_save_restore_cursor(self):
        s = self.make()
        s.feed(b"\x1b[2;3H\x1b7\x1b[5;5H\x1b8")
        self.assertEqual(s.cursor(), (1, 2))

    def test_rep(self):
        s = self.make()
        s.feed(b"ab\x1b[3b")
        self.assertEqual(s.text(0), "abbbb")

    def test_insert_mode(self):
        s = self.make()
        s.feed(b"abcd\x1b[4G\x1b[2@XY")
        self.assertEqual(s.text(0), "abcXYd")

    def test_decaln(self):
        s = self.make(cols=4, rows=2)
        s.feed(b"\x1b#8")
        self.assertEqual(s.text(), ["EEEE", "EEEE"])

    @staticmethod
    def _plain(line):
        return "".join(c[0] for c in line).rstrip()


if __name__ == "__main__":
    unittest.main(verbosity=2)
