"""VT100/xterm-compatible screen emulator used by cmd-gui.

Implements the subset of terminal behaviour needed to run full-screen TUI
applications (alternate screen, scroll regions, SGR colours, cursor
movement, scrollback, wide characters) on top of a simple cell grid.

The emulator is completely UI-agnostic: feed it bytes from a pty and render
``history`` + ``buffer`` yourself.  ``dirty`` tracks the rows that changed.
"""
from __future__ import annotations

import codecs
import unicodedata

DEFAULT = None  # sentinel: terminal default colour
BLANK = (" ", DEFAULT, DEFAULT, 0)

# text attribute flags
A_BOLD = 1
A_DIM = 2
A_ITALIC = 4
A_UNDERLINE = 8
A_BLINK = 16
A_INVERSE = 32
A_HIDDEN = 64
A_STRIKE = 128

# parser states
_S_GROUND = 0
_S_ESC = 1
_S_CSI = 2
_S_OSC = 3
_S_STRING = 4  # DCS / APC / PM / SOS payload, ignored until ST
_S_STRING_ESC = 5
_S_OSC_ESC = 6
_S_CHARSET = 7

# xterm 256-colour palette
_PALETTE = [
    "#000000", "#cd0000", "#00cd00", "#cdcd00", "#0000ee", "#cd00cd", "#00cdcd", "#e5e5e5",
    "#7f7f7f", "#ff0000", "#00ff00", "#ffff00", "#5c5cff", "#ff00ff", "#00ffff", "#ffffff",
]
for _i in range(16, 232):  # 6x6x6 colour cube
    _n = _i - 16
    _r, _g, _b = _n // 36, (_n % 36) // 6, _n % 6
    _PALETTE.append("#%02x%02x%02x" % (
        (0, 95, 135, 175, 215, 255)[_r],
        (0, 95, 135, 175, 215, 255)[_g],
        (0, 95, 135, 175, 215, 255)[_b],
    ))
for _i in range(232, 256):  # grayscale ramp
    _v = 8 + (_i - 232) * 10
    _PALETTE.append("#%02x%02x%02x" % (_v, _v, _v))


def color_hex(color):
    """Convert an emulator colour value to a hex string (None if default)."""
    if color is None:
        return None
    if isinstance(color, tuple):
        return "#%02x%02x%02x" % color
    if 0 <= color <= 255:
        return _PALETTE[color]
    return None


def _char_width(ch):
    if unicodedata.combining(ch):
        return 0
    if unicodedata.east_asian_width(ch) in ("W", "F"):
        return 2
    return 1


class Screen:
    """A terminal screen: cell grid + VT parser + scrollback."""

    def __init__(self, cols=80, rows=24, scrollback=4000,
                 on_response=None, on_title=None, on_bell=None):
        self.cols = cols
        self.rows = rows
        self.scrollback_limit = scrollback
        self.on_response = on_response or (lambda _s: None)
        self.on_title = on_title or (lambda _s: None)
        self.on_bell = on_bell or (lambda: None)
        self._decoder = codecs.getincrementaldecoder("utf-8")("replace")
        self.reset()

    # ------------------------------------------------------------------ setup
    def reset(self):
        """Full terminal reset (RIS)."""
        self._decoder.reset()
        self.main = [self._blank_line() for _ in range(self.rows)]
        self.alt = [self._blank_line() for _ in range(self.rows)]
        self.buffer = self.main
        self.history = []
        self.alt_active = False
        self.row = 0
        self.col = 0
        self.pending_wrap = False
        self.fg = DEFAULT
        self.bg = DEFAULT
        self.attr = 0
        self.top = 0
        self.bottom = self.rows - 1
        self.origin = False
        self.autowrap = True
        self.cursor_visible = True
        self.app_cursor_keys = False
        self.bracketed_paste = False
        self.insert_mode = False
        self.newline_mode = False
        self.mouse_tracking = 0
        self.mouse_sgr = False
        self.cursor_style = 0
        self.tabs = set(range(8, self.cols, 8))
        self.saved_cursor = None
        self.last_char = " "
        self.dirty = set(range(self.rows))
        self.title = ""
        self._state = _S_GROUND
        self._buf = ""
        self._charset_intro = ""

    @staticmethod
    def _blank_line():
        return []

    # -------------------------------------------------------------- accessors
    def line_cells(self, line):
        """Cells of a line, padded to the full width."""
        if len(line) < self.cols:
            return line + [BLANK] * (self.cols - len(line))
        return line

    def text(self, r=None):
        """Plain text of one screen row (or all rows)."""
        if r is None:
            return [self.text(i) for i in range(self.rows)]
        line = self.buffer[r]
        out = []
        for ch, _fg, _bg, _attr in self.line_cells(line):
            out.append(ch if ch else "")
        return "".join(out).rstrip()

    def cursor(self):
        return self.row, self.col

    # ------------------------------------------------------------------ input
    def feed(self, data):
        """Feed bytes (or text) from the terminal application."""
        if isinstance(data, str):
            text = data
        else:
            text = self._decoder.decode(data)
        for ch in text:
            self._feed_char(ch)

    def _feed_char(self, ch):
        o = ord(ch)
        st = self._state
        if st == _S_GROUND:
            if o == 0x1B:
                self._state = _S_ESC
            elif o < 0x20 or o == 0x7F:
                self._execute(o)
            else:
                self._print(ch)
        elif st == _S_ESC:
            self._esc_dispatch(ch)
        elif st == _S_CSI:
            if 0x40 <= o <= 0x7E:
                self._csi_dispatch(self._buf, ch)
                self._buf = ""
                self._state = _S_GROUND
            elif o == 0x1B:
                self._state = _S_ESC
                self._buf = ""
            elif o in (0x18, 0x1A):  # CAN / SUB abort the sequence
                self._buf = ""
                self._state = _S_GROUND
            elif o < 0x20 or o == 0x7F:
                self._execute(o)
            else:
                self._buf += ch
                if len(self._buf) > 1024:  # garbage, not a real sequence
                    self._buf = ""
                    self._state = _S_GROUND
        elif st == _S_OSC:
            if o == 0x07:
                self._osc_dispatch(self._buf)
                self._buf = ""
                self._state = _S_GROUND
            elif o == 0x1B:
                self._state = _S_OSC_ESC
            elif o in (0x18, 0x1A):  # CAN / SUB abort the string
                self._buf = ""
                self._state = _S_GROUND
            else:
                self._buf += ch
                if len(self._buf) > 16384:  # unbounded OSC: cut it off
                    self._buf = ""
                    self._state = _S_GROUND
        elif st == _S_OSC_ESC:
            if ch == "\\":
                self._osc_dispatch(self._buf)
                self._buf = ""
                self._state = _S_GROUND
            else:
                self._buf += "\x1b" + ch
                self._state = _S_OSC
        elif st == _S_STRING:
            if o == 0x1B:
                self._state = _S_STRING_ESC
            elif o == 0x07:
                self._state = _S_GROUND
            elif len(self._buf) > 16384:  # unbounded DCS/APC payload
                self._state = _S_GROUND
        elif st == _S_STRING_ESC:
            self._state = _S_GROUND if ch == "\\" else _S_STRING
        elif st == _S_CHARSET:
            if getattr(self, "_charset_intro", "") == "#" and ch == "8":
                # DECALN: screen alignment test
                for line in self.buffer:
                    line.clear()
                    line.extend([("E", DEFAULT, DEFAULT, 0)] * self.cols)
                self.dirty.update(range(self.rows))
            self._state = _S_GROUND

    def _execute(self, o):
        if o == 0x07:
            self.on_bell()
        elif o == 0x08:  # BS
            self.col = max(0, self.col - 1)
            self.pending_wrap = False
        elif o == 0x09:  # HT
            nxt = [t for t in sorted(self.tabs) if t > self.col]
            self.col = min(self.cols - 1, nxt[0] if nxt else self.cols - 1)
            self.pending_wrap = False
        elif o in (0x0A, 0x0B, 0x0C):  # LF / VT / FF
            self._index()
            if self.newline_mode:
                self.col = 0
            self.pending_wrap = False
        elif o == 0x0D:  # CR
            self.col = 0
            self.pending_wrap = False
        elif o in (0x0E, 0x0F):  # SO / SI charset shifts
            pass

    # ------------------------------------------------------------- ESC dispatch
    def _esc_dispatch(self, ch):
        self._state = _S_GROUND
        if ch == "[":
            self._state = _S_CSI
            self._buf = ""
        elif ch == "]":
            self._state = _S_OSC
            self._buf = ""
        elif ch in "P_^X":
            self._state = _S_STRING
        elif ch in "()*+-./#":
            self._charset_intro = ch
            self._state = _S_CHARSET
        elif ch == "7":
            self._save_cursor()
        elif ch == "8":
            self._restore_cursor()
        elif ch == "D":
            self._index()
        elif ch == "E":
            self._index()
            self.col = 0
        elif ch == "M":
            self._reverse_index()
        elif ch == "H":
            self.tabs.add(self.col)
        elif ch == "c":
            self.reset()
        # '=' '>' keypad modes, 'N' 'O' single shifts: ignored

    def _osc_dispatch(self, buf):
        if buf.startswith(("0;", "2;")):
            self.title = buf[2:]
            self.on_title(self.title)
        # OSC 8 hyperlinks, OSC 4 palette changes and OSC 52 clipboard are ignored

    # ------------------------------------------------------------------- CSI
    @staticmethod
    def _parse_params(params_s):
        """Parse CSI parameter text into a list of ints/None.

        Colon subparams collapse to their leading number (so ``4:3`` is just
        SGR 4), except for extended-colour introducers (38/48/58) where the
        colon acts as a separator (``38:5:196`` == ``38;5;196``).
        """
        params = []
        for part in params_s.split(";") if params_s else []:
            try:
                head = int(part.split(":", 1)[0]) if part else None
            except ValueError:
                head = None
            params.append(head)
            if head not in (38, 48, 58) or ":" not in part:
                continue
            for sub in part.split(":")[1:]:
                try:
                    params.append(int(sub) if sub else None)
                except ValueError:
                    params.append(None)
        return params

    def _csi_dispatch(self, buf, final):
        private = ""
        params_s = buf
        if params_s and params_s[0] in "?><=!":
            private = params_s[0]
            params_s = params_s[1:]
        inter = ""
        while params_s and params_s[-1] in " !\"#$%&'()*+,-./":
            inter = params_s[-1] + inter
            params_s = params_s[:-1]
        p = self._parse_params(params_s)
        n = (p[0] if p and p[0] is not None else 1)
        fn = final

        if private == "?":
            if fn in "hl":
                for mode in p:
                    if mode is not None:
                        self._set_private_mode(mode, fn == "h")
            elif fn == "n":
                if p and p[0] == 6:
                    r = self.row - self.top + 1 if self.origin else self.row + 1
                    c = self.col - 0 + 1
                    self.on_response("\x1b[?%d;%dR" % (r, c))
            return
        if private == ">":
            if fn == "c":
                self.on_response("\x1b[>0;0;0c")
            return

        if fn == "m":
            self._sgr(p)
        elif fn == "A":
            self._move_to(self.row - n, self.col)
        elif fn == "B" or fn == "e":
            self._move_to(self.row + n, self.col)
        elif fn == "C" or fn == "a":
            self._move_to(self.row, self.col + n)
        elif fn == "D":
            self._move_to(self.row, self.col - n)
        elif fn == "E":
            self._move_to(self.row + n, 0)
        elif fn == "F":
            self._move_to(self.row - n, 0)
        elif fn in "G`":
            self._move_to(self.row, (p[0] or 1) - 1 if p else 0)
        elif fn in "Hdf":
            r = (p[0] - 1) if p and p[0] else 0
            c = (p[1] - 1) if len(p) > 1 and p[1] else 0
            if self.origin:
                r += self.top
                r = max(self.top, min(r, self.bottom))
            self._move_to(r, c)
        elif fn == "J":
            self._erase_display(p[0] or 0 if p else 0)
        elif fn == "K":
            self._erase_line(p[0] or 0 if p else 0)
        elif fn == "X":
            self._erase_chars(n)
        elif fn == "@":
            self._insert_chars(n)
        elif fn == "P":
            self._delete_chars(n)
        elif fn == "L":
            self._insert_lines(n)
        elif fn == "M":
            self._delete_lines(n)
        elif fn == "S":
            self._scroll_up(n)
        elif fn == "T":
            self._scroll_down(n)
        elif fn == "r":
            top = (p[0] - 1) if p and p[0] else 0
            bot = (p[1] - 1) if len(p) > 1 and p[1] else self.rows - 1
            if 0 <= top < bot < self.rows:
                self.top, self.bottom = top, bot
                self._move_to(0, 0)
                self.dirty.update(range(self.rows))
        elif fn == "s":
            if not p or p[0] is None:
                self._save_cursor()
        elif fn == "u":
            self._restore_cursor()
        elif fn == "h" or fn == "l":
            on = fn == "h"
            for mode in p:
                if mode == 4:
                    self.insert_mode = on
                elif mode == 20:
                    self.newline_mode = on
        elif fn == "n":
            if p and p[0] == 5:
                self.on_response("\x1b[0n")
            elif p and p[0] == 6:
                r = self.row - self.top + 1 if self.origin else self.row + 1
                self.on_response("\x1b[%d;%dR" % (r, self.col + 1))
        elif fn == "c":
            self.on_response("\x1b[?62;22c")
        elif fn == "g":
            if p and p[0] == 3:
                self.tabs.clear()
            elif not p or p[0] in (None, 0):
                self.tabs.discard(self.col)
        elif fn == "I":
            for _ in range(n):
                self._execute(0x09)
        elif fn == "Z":
            for _ in range(n):
                prev = [t for t in sorted(self.tabs) if t < self.col]
                self.col = prev[-1] if prev else 0
        elif fn == "b":  # REP
            for _ in range(n):
                self._print(self.last_char)
        elif fn == "q" and inter == " ":
            self.cursor_style = p[0] or 0
        elif fn == "t":
            if p and p[0] == 18:
                self.on_response("\x1b[8;%d;%dt" % (self.rows, self.cols))
        # tab clear, cursor style, window ops: otherwise ignored

    def _set_private_mode(self, mode, on):
        if mode == 1:
            self.app_cursor_keys = on
        elif mode == 6:
            self.origin = on
            self._move_to(0, 0)
        elif mode == 7:
            self.autowrap = on
        elif mode == 12:
            pass  # cursor blink
        elif mode == 25:
            self.cursor_visible = on
        elif mode in (47, 1047):
            self._switch_screen(on, clear_on_exit=(mode == 1047))
        elif mode == 1048:
            self._save_cursor() if on else self._restore_cursor()
        elif mode == 1049:
            if on:
                self._save_cursor()
                self._switch_screen(True)
            else:
                self._switch_screen(False)
                self._restore_cursor()
        elif mode == 2004:
            self.bracketed_paste = on
        elif mode in (1000, 1002, 1003, 1005, 1006):
            if mode == 1006:
                self.mouse_sgr = on
            else:
                self.mouse_tracking = mode if on else 0

    def _switch_screen(self, on, clear_on_exit=False):
        if on == self.alt_active:
            return
        self.alt_active = on
        if on:
            self.alt = [self._blank_line() for _ in range(self.rows)]
            self.buffer = self.alt
        else:
            self.buffer = self.main
            if clear_on_exit:
                self.alt = [self._blank_line() for _ in range(self.rows)]
        self.top, self.bottom = 0, self.rows - 1
        self.dirty.update(range(self.rows))

    # ------------------------------------------------------------------- SGR
    def _sgr(self, p):
        i = 0
        while i < len(p):
            v = p[i] if p[i] is not None else 0
            if v == 0:
                self.fg = self.bg = DEFAULT
                self.attr = 0
            elif v == 1:
                self.attr |= A_BOLD
            elif v == 2:
                self.attr |= A_DIM
            elif v == 3:
                self.attr |= A_ITALIC
            elif v == 4:
                self.attr |= A_UNDERLINE
            elif v == 5:
                self.attr |= A_BLINK
            elif v == 7:
                self.attr |= A_INVERSE
            elif v == 8:
                self.attr |= A_HIDDEN
            elif v == 9:
                self.attr |= A_STRIKE
            elif v == 21:
                self.attr |= A_UNDERLINE
            elif v == 22:
                self.attr &= ~(A_BOLD | A_DIM)
            elif v == 23:
                self.attr &= ~A_ITALIC
            elif v == 24:
                self.attr &= ~A_UNDERLINE
            elif v == 25:
                self.attr &= ~A_BLINK
            elif v == 27:
                self.attr &= ~A_INVERSE
            elif v == 28:
                self.attr &= ~A_HIDDEN
            elif v == 29:
                self.attr &= ~A_STRIKE
            elif 30 <= v <= 37:
                self.fg = v - 30
            elif v == 39:
                self.fg = DEFAULT
            elif 40 <= v <= 47:
                self.bg = v - 40
            elif v == 49:
                self.bg = DEFAULT
            elif 90 <= v <= 97:
                self.fg = v - 90 + 8
            elif 100 <= v <= 107:
                self.bg = v - 100 + 8
            elif v in (38, 48):
                color, i2 = self._parse_ext_color(p, i)
                if v == 38:
                    self.fg = color
                else:
                    self.bg = color
                i = i2
                continue
            elif v == 58:  # underline colour: consume its params, not supported
                _color, i = self._parse_ext_color(p, i)
                continue
            i += 1

    @staticmethod
    def _parse_ext_color(p, i):
        if i + 1 < len(p) and p[i + 1] == 5 and i + 2 < len(p):
            return (p[i + 2] or 0), i + 3
        if i + 1 < len(p) and p[i + 1] == 2 and i + 4 < len(p):
            return ((p[i + 2] or 0), (p[i + 3] or 0), (p[i + 4] or 0)), i + 5
        return DEFAULT, i + 1

    # -------------------------------------------------------------- printing
    def _print(self, ch):
        w = _char_width(ch)
        if w == 0:
            # combining mark: attach to the previous cell
            c = self.col - 1 if not self.pending_wrap else self.col
            if c >= 0:
                line = self.buffer[self.row]
                if c < len(line) and line[c][0]:
                    cell = line[c]
                    line[c] = (cell[0] + ch, cell[1], cell[2], cell[3])
                    self.dirty.add(self.row)
            return
        if self.pending_wrap and self.autowrap:
            self.col = 0
            self._index()
            self.pending_wrap = False
        if w == 2 and self.col == self.cols - 1 and self.autowrap:
            self.col = 0
            self._index()
        cell = (ch, self.fg, self.bg, self.attr)
        self._set_cell(self.row, self.col, cell)
        if w == 2 and self.col + 1 < self.cols:
            self._set_cell(self.row, self.col + 1, ("", self.fg, self.bg, self.attr))
        self.last_char = ch
        self.col += w
        if self.col >= self.cols:
            self.col = self.cols - 1
            self.pending_wrap = self.autowrap

    def _set_cell(self, r, c, cell):
        if not (0 <= r < self.rows and 0 <= c < self.cols):
            return
        line = self.buffer[r]
        while len(line) <= c:
            line.append(BLANK)
        # clear the other half of a wide character if we overwrite one half
        if line[c][0] == "" and c > 0:
            line[c - 1] = (" ", line[c - 1][1], line[c - 1][2], 0)
        if c + 1 < len(line) and line[c + 1][0] == "":
            line[c + 1] = BLANK
        line[c] = cell
        self.dirty.add(r)

    # ------------------------------------------------------------- cursor ops
    def _move_to(self, r, c):
        self.row = max(0, min(r, self.rows - 1))
        self.col = max(0, min(c, self.cols - 1))
        self.pending_wrap = False

    def _index(self):
        if self.row == self.bottom:
            self._scroll_up(1)
        elif self.row < self.rows - 1:
            self.row += 1

    def _reverse_index(self):
        if self.row == self.top:
            self._scroll_down(1)
        elif self.row > 0:
            self.row -= 1

    def _save_cursor(self):
        self.saved_cursor = (self.row, self.col, self.fg, self.bg, self.attr,
                             self.pending_wrap, self.origin, self.autowrap)

    def _restore_cursor(self):
        if not self.saved_cursor:
            return
        (self.row, self.col, self.fg, self.bg, self.attr,
         self.pending_wrap, self.origin, self.autowrap) = self.saved_cursor

    # --------------------------------------------------------------- scrolling
    def _scroll_up(self, n):
        top, bot = self.top, self.bottom
        n = max(0, min(n, bot - top + 1))
        for _ in range(n):
            line = self.buffer[top]
            if top == 0 and bot == self.rows - 1 and not self.alt_active:
                self.history.append(line)
                if len(self.history) > self.scrollback_limit:
                    del self.history[0]
            del self.buffer[top]
            self.buffer.insert(bot, self._blank_line())
        self.dirty.update(range(top, bot + 1))

    def _scroll_down(self, n):
        top, bot = self.top, self.bottom
        n = max(0, min(n, bot - top + 1))
        for _ in range(n):
            del self.buffer[bot]
            self.buffer.insert(top, self._blank_line())
        self.dirty.update(range(top, bot + 1))

    # ---------------------------------------------------------------- editing
    def _erase_display(self, mode):
        if mode == 0:
            self._erase_line(0)
            for r in range(self.row + 1, self.rows):
                self.buffer[r].clear()
            self.dirty.update(range(self.row + 1, self.rows))
        elif mode == 1:
            self._erase_line(1)
            for r in range(0, self.row):
                self.buffer[r].clear()
            self.dirty.update(range(0, self.row))
        elif mode == 2:
            for r in range(self.rows):
                self.buffer[r].clear()
            self.dirty.update(range(self.rows))
        elif mode == 3:
            self.history.clear()

    def _erase_line(self, mode):
        line = self.buffer[self.row]
        if mode == 0:
            if self.col < len(line):
                del line[self.col:]
        elif mode == 1:
            for c in range(min(self.col + 1, len(line))):
                line[c] = BLANK
        else:
            line.clear()
        self.dirty.add(self.row)

    def _erase_chars(self, n):
        line = self.buffer[self.row]
        for c in range(self.col, min(self.col + n, len(line))):
            line[c] = BLANK
        self.dirty.add(self.row)

    def _insert_chars(self, n):
        line = self.buffer[self.row]
        while len(line) < self.col:
            line.append(BLANK)
        for _ in range(n):
            line.insert(self.col, BLANK)
        del line[self.cols:]
        self.dirty.add(self.row)

    def _delete_chars(self, n):
        line = self.buffer[self.row]
        for _ in range(n):
            if self.col < len(line):
                del line[self.col]
        self.dirty.add(self.row)

    def _insert_lines(self, n):
        if not (self.top <= self.row <= self.bottom):
            return
        for _ in range(n):
            del self.buffer[self.bottom]
            self.buffer.insert(self.row, self._blank_line())
        self.dirty.update(range(self.row, self.bottom + 1))

    def _delete_lines(self, n):
        if not (self.top <= self.row <= self.bottom):
            return
        for _ in range(n):
            del self.buffer[self.row]
            self.buffer.insert(self.bottom, self._blank_line())
        self.dirty.update(range(self.row, self.bottom + 1))

    # ----------------------------------------------------------------- resize
    def resize(self, cols, rows):
        cols = max(1, cols)
        rows = max(1, rows)
        old_rows = self.rows
        self.cols, self.rows = cols, rows
        for buf in (self.main, self.alt):
            if rows < len(buf):
                del buf[rows:]
            while len(buf) < rows:
                buf.append(self._blank_line())
            for i, line in enumerate(buf):
                del line[cols:]
        self.top, self.bottom = 0, rows - 1
        self.tabs = set(range(8, cols, 8))
        self.row = min(self.row, rows - 1)
        self.col = min(self.col, cols - 1)
        self.pending_wrap = False
        self.dirty = set(range(rows))

    # ------------------------------------------------------------------ misc
    def drain_dirty(self):
        """Return and clear the set of changed rows."""
        d = self.dirty
        self.dirty = set()
        return d
