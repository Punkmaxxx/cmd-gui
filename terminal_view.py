"""Tk terminal widget: renders a terminal.Screen into a Text widget and
maps keyboard input to terminal escape sequences.

Usage::

    view = TerminalView(parent, on_input=session.write,
                        on_resize=lambda cols, rows: session.resize(cols, rows))
    view.pack(fill="both", expand=True)
    view.feed(b"\\x1b[31mhello\\x1b[0m")
"""
from __future__ import annotations

import tkinter as tk
import tkinter.font as tkfont

from terminal import (A_BOLD, A_DIM, A_HIDDEN, A_INVERSE, A_ITALIC, A_STRIKE,
                      A_UNDERLINE, BLANK, Screen, color_hex)

DEFAULT_FG = "#d7dee8"
DEFAULT_BG = "#0e1116"
CURSOR_COLOR = "#d7dee8"

# modifier bits in Tk event.state
_SHIFT = 0x1
_CTRL = 0x4
_ALT = 0x8


def _blend(hex_a, hex_b, t):
    """Blend two #rrggbb colours (t=0 -> a, t=1 -> b)."""
    a = [int(hex_a[i:i + 2], 16) for i in (1, 3, 5)]
    b = [int(hex_b[i:i + 2], 16) for i in (1, 3, 5)]
    return "#%02x%02x%02x" % tuple(a[i] + (b[i] - a[i]) * t for i in range(3))


class TerminalView(tk.Frame):
    """A terminal emulator widget."""

    def __init__(self, master, on_input=None, on_resize=None, on_title=None,
                 font_family="DejaVu Sans Mono", font_size=11,
                 max_history_lines=4000, **kwargs):
        super().__init__(master, bg=DEFAULT_BG, **kwargs)
        self.on_input = on_input or (lambda _b: None)
        self.on_resize = on_resize or (lambda _c, _r: None)
        self.on_title_cb = on_title or (lambda _t: None)

        self.font_size = font_size
        self._font_family = font_family
        self._make_fonts()

        # history is trimmed by the view itself, which owns the Text lines
        self.screen = Screen(cols=80, rows=24, scrollback=10 ** 9,
                             on_response=self._respond,
                             on_title=self._title,
                             on_bell=self.bell)
        self.vbar = tk.Scrollbar(self, orient="vertical")
        self.text = tk.Text(
            self, wrap="none", state="disabled",
            font=self.font, bg=DEFAULT_BG, fg=DEFAULT_FG,
            insertwidth=0, padx=6, pady=4, borderwidth=0,
            highlightthickness=0, takefocus=True, cursor="xterm",
            yscrollcommand=self.vbar.set, spacing1=0, spacing2=0, spacing3=0,
            selectbackground="#31507a", inactiveselectbackground="#31507a",
        )
        self.vbar.config(command=self.text.yview)
        self.vbar.pack(side="right", fill="y")
        self.text.pack(side="left", fill="both", expand=True)

        self._tag_cache = {}
        self._tag_count = 0
        self._hist_in_text = 0
        self._draw_scheduled = False
        self._cursor_line = None
        self._cols = 80
        self._rows = 24
        self.max_history_lines = max_history_lines
        self._configured = False

        self.text.bind("<Key>", self._on_key)
        self.text.bind("<Button-1>", lambda e: self.text.focus_set())
        self.text.bind("<Configure>", self._on_configure)
        self.text.bind("<Control-Shift-c>", self._copy)
        self.text.bind("<Control-Shift-v>", self._paste)
        self.text.bind("<Shift-Insert>", self._paste)
        self.text.bind("<Control-Shift-plus>", lambda e: self.zoom(1))
        self.text.bind("<Control-Shift-equal>", lambda e: self.zoom(1))
        self.text.bind("<Control-Shift-minus>", lambda e: self.zoom(-1))
        self.text.bind("<Control-Shift-0>", lambda e: self.zoom(0))

        self.text.tag_configure("cursor", background=CURSOR_COLOR,
                                foreground=DEFAULT_BG)
        self._reset_text()

    # ------------------------------------------------------------------ fonts
    def _make_fonts(self):
        self.font = tkfont.Font(family=self._font_family, size=self.font_size)
        self.font_bold = self.font.copy()
        self.font_bold.configure(weight="bold")
        self.font_italic = self.font.copy()
        self.font_italic.configure(slant="italic")
        self.font_bold_italic = self.font.copy()
        self.font_bold_italic.configure(weight="bold", slant="italic")
        self.cell_w = max(1, self.font.measure("M"))
        self.cell_h = max(1, self.font.metrics("linespace"))

    def zoom(self, delta):
        """Change the font size (0 resets to 11)."""
        if delta == 0:
            self.font_size = 11
        else:
            self.font_size = max(6, min(40, self.font_size + delta))
        size = self.font_size
        self._make_fonts()
        for f in (self.font, self.font_bold, self.font_italic,
                  self.font_bold_italic):
            f.configure(size=size)
        self.text.configure(font=self.font)
        self._tag_cache.clear()
        for tag in self.text.tag_names():
            if tag.startswith("s") and tag[1:].isdigit():
                self.text.tag_delete(tag)
        self._configured = False
        self._on_configure(None)

    # ------------------------------------------------------------- text setup
    def _reset_text(self):
        self.text.configure(state="normal")
        self.text.delete("1.0", "end")
        self.text.insert("1.0", "\n" * (self.screen.rows - 1))
        self.text.configure(state="disabled")
        self._hist_in_text = 0
        self._cursor_line = None
        self.screen.dirty.update(range(self.screen.rows))

    def _ensure_text_lines(self, total):
        end_line = int(self.text.index("end-1c").split(".")[0])
        if end_line < total:
            self.text.configure(state="normal")
            self.text.insert("end", "\n" * (total - end_line))
            self.text.configure(state="disabled")

    # ------------------------------------------------------------------ input
    def feed(self, data):
        """Feed terminal output (bytes or str) and schedule a redraw."""
        self.screen.feed(data)
        self._schedule_draw()

    def write(self, data):
        """Send user input to the application."""
        self.on_input(data)

    # -------------------------------------------------------------- geometry
    def _on_configure(self, _event):
        w = max(1, self.text.winfo_width() - 12)
        h = max(1, self.text.winfo_height() - 8)
        cols = max(20, w // self.cell_w)
        rows = max(5, h // self.cell_h)
        if cols == self._cols and rows == self._rows and self._configured:
            return
        self._cols, self._rows = cols, rows
        self._configured = True
        self.screen.resize(cols, rows)
        # keep the text widget line count in sync: history + screen rows
        self._ensure_text_lines(self._hist_in_text + rows)
        excess = self._hist_in_text + rows
        end_line = int(self.text.index("end-1c").split(".")[0])
        if end_line > excess:
            self.text.configure(state="normal")
            self.text.delete(f"{excess + 1}.0", "end")
            self.text.configure(state="disabled")
        self.on_resize(cols, rows)
        self._draw_all()

    def size(self):
        return self._cols, self._rows

    # ---------------------------------------------------------------- drawing
    def _schedule_draw(self):
        if not self._draw_scheduled:
            self._draw_scheduled = True
            self.after(15, self._draw)

    def _draw_all(self):
        self.screen.dirty.update(range(self.screen.rows))
        self._draw()

    def _draw(self):
        self._draw_scheduled = False
        sc = self.screen
        at_bottom = self.text.yview()[1] >= 0.999
        dirty = sc.drain_dirty()

        self.text.configure(state="normal")
        try:
            self._sync_history(dirty)
            # the cursor line needs a repaint whenever the cursor moves
            cursor_line = sc.row if sc.cursor_visible else None
            if self._cursor_line is not None and cursor_line != self._cursor_line:
                dirty.add(self._cursor_line)
            self.text.tag_remove("cursor", "1.0", "end")
            if cursor_line is not None:
                dirty.add(cursor_line)
            for r in sorted(dirty):
                self._render_row(r)
            self._cursor_line = cursor_line
        finally:
            self.text.configure(state="disabled")
        if at_bottom:
            self.text.see("end")

    def _sync_history(self, dirty):
        sc = self.screen
        hist = len(sc.history)
        if hist > self._hist_in_text:
            new = hist - self._hist_in_text
            start = self._hist_in_text
            lines = []
            for i in range(start, hist):
                cells = sc.line_cells(sc.history[i])
                lines.append(self._cells_text(cells))
            chunk = "\n".join(lines) + "\n"
            self.text.insert(f"{start + 1}.0", chunk)
            self._hist_in_text = hist
            # style the newly inserted history lines
            for i in range(start, hist):
                self._render_cells(sc.line_cells(sc.history[i]), i + 1)
            dirty.update(range(sc.rows))
        elif hist < self._hist_in_text:
            drop = self._hist_in_text - hist
            self.text.delete("1.0", f"{drop + 1}.0")
            self._hist_in_text = hist
            dirty.update(range(sc.rows))
        # cap retained scrollback (trim both the model and the widget)
        excess = len(sc.history) - self.max_history_lines
        if excess > 0:
            del sc.history[:excess]
            self.text.delete("1.0", f"{excess + 1}.0")
            self._hist_in_text -= excess
            dirty.update(range(sc.rows))

    def _render_row(self, r):
        ln = self._hist_in_text + r + 1
        cells = self.screen.line_cells(self.screen.buffer[r])
        self._render_cells(cells, ln)
        if self.screen.cursor_visible and r == self.screen.row:
            self._draw_cursor(ln)

    def _draw_cursor(self, ln):
        col = self.screen.col
        line_text = self.text.get(f"{ln}.0", f"{ln}.end")
        if len(line_text) <= col:
            self.text.insert(f"{ln}.end", " " * (col - len(line_text) + 1))
        self.text.tag_add("cursor", f"{ln}.{col}", f"{ln}.{col + 1}")
        self.text.tag_raise("cursor")

    @staticmethod
    def _cells_text(cells):
        out = []
        for cell in cells:
            ch = cell[0]
            if ch == "":
                continue
            out.append(ch)
        return "".join(out).rstrip()

    def _render_cells(self, cells, ln):
        self.text.delete(f"{ln}.0", f"{ln}.end")
        # trim trailing blank cells (but keep coloured background cells)
        end = len(cells)
        while end > 0:
            ch, fg, bg, attr = cells[end - 1]
            if (ch in (" ", "")) and fg is None and bg is None and attr == 0:
                end -= 1
            else:
                break
        col = 0
        i = 0
        while i < end:
            ch, fg, bg, attr = cells[i]
            if ch == "":
                i += 1
                continue
            run = [ch]
            j = i + 1
            while j < end:
                c2 = cells[j]
                if c2[0] == "":
                    j += 1
                    continue
                if c2[1:] == (fg, bg, attr):
                    run.append(c2[0])
                    j += 1
                else:
                    break
            tag = self._style_tag(fg, bg, attr)
            self.text.insert(f"{ln}.end", "".join(run), tag)
            i = j

    # ----------------------------------------------------------------- styles
    def _style_tag(self, fg, bg, attr):
        key = (fg, bg, attr)
        tag = self._tag_cache.get(key)
        if tag:
            return tag
        self._tag_count += 1
        tag = f"s{self._tag_count}"
        self._tag_cache[key] = tag
        opts = {}
        f = color_hex(fg) or DEFAULT_FG
        b = color_hex(bg)
        if attr & A_INVERSE:
            f, b = (b or DEFAULT_BG), (color_hex(fg) or DEFAULT_FG)
        if attr & A_DIM:
            f = _blend(f, b or DEFAULT_BG, 0.45)
        if attr & A_HIDDEN:
            f = b or DEFAULT_BG
        opts["foreground"] = f
        if b:
            opts["background"] = b
        if attr & (A_BOLD | A_ITALIC):
            if attr & A_BOLD and attr & A_ITALIC:
                opts["font"] = self.font_bold_italic
            elif attr & A_BOLD:
                opts["font"] = self.font_bold
            else:
                opts["font"] = self.font_italic
        if attr & A_UNDERLINE:
            opts["underline"] = True
        if attr & A_STRIKE:
            opts["overstrike"] = True
        self.text.tag_configure(tag, **opts)
        return tag

    # ------------------------------------------------------------------ misc
    def clear_scrollback(self):
        """Drop the scrollback history (keeping the visible screen)."""
        self.screen.history.clear()
        self.text.configure(state="normal")
        if self._hist_in_text:
            self.text.delete("1.0", f"{self._hist_in_text + 1}.0")
            self._hist_in_text = 0
        self.text.configure(state="disabled")
        self._draw_all()

    def _respond(self, data):
        self.on_input(data)

    def _title(self, title):
        self.on_title_cb(title)

    # --------------------------------------------------------------- keyboard
    def _copy(self, _event=None):
        try:
            data = self.text.get("sel.first", "sel.last")
        except tk.TclError:
            return "break"
        if data:
            self.clipboard_clear()
            self.clipboard_append(data)
        return "break"

    def _paste(self, _event=None):
        try:
            data = self.clipboard_get()
        except tk.TclError:
            return "break"
        if self.screen.bracketed_paste:
            data = "\x1b[200~" + data + "\x1b[201~"
        self.write(data)
        return "break"

    def _on_key(self, event):
        ks = event.keysym
        if ks in ("F5", "F6"):
            return None  # app-level restart/stop shortcuts (bound on root)
        ctrl = bool(event.state & _CTRL)
        shift = bool(event.state & _SHIFT)
        alt = bool(event.state & _ALT)
        seq = self._key_sequence(ks, event.char, ctrl, shift, alt)
        if seq is not None:
            self.write(seq)
        return "break"

    def _key_sequence(self, ks, char, ctrl, shift, alt):
        sc = self.screen
        prefix = "\x1b" if alt else ""

        # --- special keys -------------------------------------------------
        if ks in ("Up", "Down", "Right", "Left", "Home", "End"):
            letters = {"Up": "A", "Down": "B", "Right": "C", "Left": "D",
                       "Home": "H", "End": "F"}
            mod = 1
            if ctrl:
                mod = 5
            elif shift:
                mod = 2
            if mod > 1:
                return f"\x1b[1;{mod}{letters[ks]}"
            if ks in ("Home", "End", "Up", "Down", "Right", "Left") and sc.app_cursor_keys:
                return "\x1bO" + letters[ks]
            return "\x1b[" + letters[ks]
        specials = {
            "Insert": "\x1b[2~", "Delete": "\x1b[3~",
            "Prior": "\x1b[5~", "Next": "\x1b[6~",
            "F1": "\x1bOP", "F2": "\x1bOQ", "F3": "\x1bOR", "F4": "\x1bOS",
            "F7": "\x1b[18~", "F8": "\x1b[19~", "F9": "\x1b[20~",
            "F10": "\x1b[21~", "F11": "\x1b[23~", "F12": "\x1b[24~",
        }
        if ks in specials:
            return prefix + specials[ks]
        if ks == "Escape":
            return "\x1b"
        if ks in ("Return", "KP_Enter"):
            return "\r"
        if ks == "Tab":
            return "\x1b[Z" if shift else "\t"
        if ks == "BackSpace":
            return "\x7f"
        if ks == "Delete":
            return "\x1b[3~"
        if ks == "space" and ctrl:
            return "\x00"

        # --- control chords ----------------------------------------------
        if ctrl:
            if len(ks) == 1:
                o = ord(ks.lower())
                if 0x61 <= o <= 0x7A:
                    return chr(o & 0x1F)
                if ks == "[":
                    return "\x1b"
                if ks == "\\":
                    return "\x1c"
                if ks == "]":
                    return "\x1d"
                if ks == "6" and shift:
                    return "\x1e"
                if ks == "-":
                    return "\x1f"
                if ks == "@":
                    return "\x00"
            return None

        # --- printable text ------------------------------------------------
        if char and len(char) >= 1 and ord(char[0]) >= 32 and char[0] != "\x7f":
            return prefix + char
        return None
