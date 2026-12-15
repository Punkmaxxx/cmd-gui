"""Searchable model selector for cmd-gui.

`parse_models` turns the output of ``cmd --list-models`` into a list of
(model_id, description) pairs; `ModelSelector` is a Tk widget that shows the
current choice and an expandable, filterable list of models.
"""
from __future__ import annotations

import re
import tkinter as tk

BAR_BG = "#161b22"
FG = "#d7dee8"
MUTED = "#8b949e"
ACCENT = "#58a6ff"
ENTRY_BG = "#0d1117"

_MODEL_RE = re.compile(r"^[\w.-]+/[\w.:-]+$")
_BARE_RE = re.compile(r"^[a-z][a-z0-9.:_-]*$")
_BARE_BLOCK = {"cmd", "models"}


def _looks_like_model(token):
    """Vendor-prefixed ids (`qwen/qwen4-max`) or bare slugs (`gpt-6-astra`)."""
    if _MODEL_RE.match(token):
        return True
    # bare names must be lowercase slugs containing a digit, dash or dot so
    # prose like "Pass the full id..." or section headers never get parsed
    return bool(_BARE_RE.match(token)) and token not in _BARE_BLOCK \
        and bool(re.search(r"[0-9.-]", token))


def parse_models(text):
    """Parse ``cmd --list-models`` output into [(model_id, description)]."""
    models = []
    seen = set()
    for line in text.splitlines():
        line = line.rstrip()
        if not line or line.startswith((" ", "\t")):
            continue
        if line.startswith("Decision models"):
            break  # headless-only decision models are not chat models
        parts = line.split(None, 1)
        if len(parts) != 2:
            continue
        model_id, desc = parts
        if not _looks_like_model(model_id) or model_id in seen:
            continue
        seen.add(model_id)
        models.append((model_id, desc.strip()))
    return models


def default_model(models):
    """Return the model id marked ``(default)``, if any."""
    for model_id, desc in models:
        if "(default)" in desc:
            return model_id
    return None


_PRICE_RE = re.compile(r"\$([0-9]+(?:\.[0-9]+)?)")


def parse_prices(cell):
    """'$0.15 $0.06 +1' -> [0.15, 0.06] (list price then discounted price)."""
    return [float(x) for x in _PRICE_RE.findall(cell or "")]


def effective_price(cell):
    """The price actually charged (last number in the cell), or None."""
    prices = parse_prices(cell)
    return prices[-1] if prices else None


def price_summary(row):
    """Compact one-liner for a pricing row used in the drawer list."""
    bits = []
    p_in = effective_price(row.get("input"))
    p_out = effective_price(row.get("output"))
    if p_in is not None:
        bits.append(f"in ${p_in:g}")
    if p_out is not None:
        bits.append(f"out ${p_out:g}")
    if row.get("context"):
        bits.append(f"{row['context']} ctx")
    intel = row.get("intelligence")
    if intel and intel != "—":
        bits.append(f"int {intel}")
    return " · ".join(bits)


class ModelSelector(tk.Frame):
    """Model dropdown with a filterable drawer list."""

    def __init__(self, master, on_change=None, on_refresh=None, **kwargs):
        kwargs.setdefault("bg", BAR_BG)
        super().__init__(master, **kwargs)
        self.on_change = on_change or (lambda _m: None)
        self.on_refresh = on_refresh or (lambda: None)
        self.model = ""
        self.models = []
        self.pricing = {}
        self._visible = []
        self._open = False
        self._loading = False
        self._display = tk.StringVar(value="default")
        self._filter = tk.StringVar()
        self._count = tk.StringVar(value="")
        self._build()

    # ------------------------------------------------------------------- UI
    def _build(self):
        row = tk.Frame(self, bg=BAR_BG)
        row.pack(fill="x")
        tk.Label(row, text="Model", fg=MUTED, bg=BAR_BG,
                 font=("DejaVu Sans", 9)).pack(side="left", padx=(0, 6))
        self.display = tk.Entry(
            row, textvariable=self._display, state="readonly",
            readonlybackground=ENTRY_BG, fg=FG, relief="flat", width=34,
            highlightthickness=1, highlightbackground="#30363d",
            font=("DejaVu Sans Mono", 10))
        self.display.pack(side="left", ipady=4, ipadx=4)
        self.toggle_btn = self._btn(row, "▾", self.toggle)
        self.toggle_btn.pack(side="left", padx=(4, 4))
        self.refresh_btn = self._btn(row, "⟳", self.on_refresh)
        self.refresh_btn.pack(side="left")
        tk.Label(row, textvariable=self._count, fg=MUTED, bg=BAR_BG,
                 font=("DejaVu Sans", 9)).pack(side="left", padx=(8, 0))
        self.clear_btn = self._btn(row, "✕", self.clear)
        self.clear_btn.pack(side="left", padx=(8, 0))

        self.drawer = tk.Frame(self, bg=BAR_BG)
        filter_row = tk.Frame(self.drawer, bg=BAR_BG)
        filter_row.pack(fill="x", pady=(6, 4))
        tk.Label(filter_row, text="Filter", fg=MUTED, bg=BAR_BG,
                 font=("DejaVu Sans", 9)).pack(side="left", padx=(0, 6))
        self.filter_entry = tk.Entry(
            filter_row, textvariable=self._filter, bg=ENTRY_BG, fg=FG,
            insertbackground=FG, relief="flat", highlightthickness=1,
            highlightbackground="#30363d", highlightcolor=ACCENT,
            font=("DejaVu Sans Mono", 10))
        self.filter_entry.pack(side="left", fill="x", expand=True,
                               ipady=3, ipadx=4)

        list_row = tk.Frame(self.drawer, bg=BAR_BG)
        list_row.pack(fill="both", expand=True)
        self.scroll = tk.Scrollbar(list_row, orient="vertical")
        self.listbox = tk.Listbox(
            list_row, height=9, bg=ENTRY_BG, fg=FG, selectbackground="#31507a",
            selectforeground="#ffffff", relief="flat", borderwidth=0,
            highlightthickness=0, activestyle="none",
            font=("DejaVu Sans Mono", 9), yscrollcommand=self.scroll.set)
        self.scroll.config(command=self.listbox.yview)
        self.scroll.pack(side="right", fill="y")
        self.listbox.pack(side="left", fill="both", expand=True)
        self.details = tk.Label(
            self.drawer, text="", fg=MUTED, bg=BAR_BG, anchor="w",
            justify="left", wraplength=1000, font=("DejaVu Sans", 9))
        self.details.pack(fill="x", pady=(4, 0))

        self._filter.trace_add("write", lambda *_: self._refresh_list())
        self.listbox.bind("<<ListboxSelect>>", lambda e: self._show_details())
        self.filter_entry.bind("<Down>", lambda e: self._move(1))
        self.filter_entry.bind("<Up>", lambda e: self._move(-1))
        self.filter_entry.bind("<Return>", lambda e: self._choose_selected())
        self.filter_entry.bind("<Escape>", lambda e: self.close())
        self.listbox.bind("<Double-Button-1>", lambda e: self._choose_selected())
        self.listbox.bind("<Return>", lambda e: self._choose_selected())
        self.listbox.bind("<Escape>", lambda e: self.close())

    def _btn(self, parent, text, command):
        return tk.Button(
            parent, text=text, command=command, fg=FG, bg="#21262d",
            activebackground="#30363d", activeforeground=FG, relief="flat",
            bd=0, padx=6, pady=2, cursor="hand2", highlightthickness=0,
            font=("DejaVu Sans", 9, "bold"))

    # --------------------------------------------------------------- drawer
    def is_open(self):
        return self._open

    def open(self):
        if self._open:
            return
        self._open = True
        self.drawer.pack(fill="x", pady=(4, 6))
        self.toggle_btn.configure(text="▴")
        self._refresh_list()
        self.filter_entry.focus_set()

    def close(self):
        if not self._open:
            return
        self._open = False
        self.drawer.pack_forget()
        self.toggle_btn.configure(text="▾")

    def toggle(self):
        self.close() if self._open else self.open()

    def _refresh_list(self):
        needle = self._filter.get().strip().lower()
        items = []
        if not needle or "default".startswith(needle):
            items.append("(default)")
        items += [
            model_id for model_id, desc in self.models
            if not needle or needle in model_id.lower() or needle in desc.lower()
        ]
        self._visible = items
        self.listbox.delete(0, "end")
        for item in items:
            self.listbox.insert("end", self._row_label(item))
        if items:
            self.listbox.selection_set(0)
            self.listbox.see(0)
        self._show_details()

    def _row_label(self, item):
        if item == "(default)":
            return item
        summary = price_summary(self.pricing[item]) if item in self.pricing else ""
        if not summary:
            return item
        return f"{item:<38}  {summary}"

    def _show_details(self):
        sel = self.listbox.curselection()
        if not sel:
            self.details.configure(text="")
            return
        item = self._visible[sel[0]]
        row = self.pricing.get(item)
        if item == "(default)":
            self.details.configure(text="Uses cmd's own default model.")
            return
        if not row:
            self.details.configure(text=f"{item} · no pricing data")
            return
        name = row.get("name", item)
        parts = [
            f"ctx {row.get('context')}" if row.get("context") else "",
            f"intelligence {row.get('intelligence')}" if row.get("intelligence") else "",
            f"input {row.get('input')}" if row.get("input") else "",
            f"output {row.get('output')}" if row.get("output") else "",
            f"cache read {row.get('cache_read')}" if row.get("cache_read") else "",
            f"cache write {row.get('cache_write')}" if row.get("cache_write") else "",
            f"caps {row.get('caps')}" if row.get("caps") else "",
        ]
        self.details.configure(
            text=f"{name}   ·   " + "   ·   ".join(p for p in parts if p))

    def _move(self, delta):
        if not self._visible:
            return
        sel = self.listbox.curselection()
        idx = (sel[0] if sel else 0) + delta
        idx = max(0, min(idx, len(self._visible) - 1))
        self.listbox.selection_clear(0, "end")
        self.listbox.selection_set(idx)
        self.listbox.see(idx)
        return "break"

    def _choose_selected(self):
        sel = self.listbox.curselection()
        if sel:
            self._choose(self._visible[sel[0]])
        return "break"

    def _choose(self, item):
        self.set("" if item == "(default)" else item)
        self.close()

    # ----------------------------------------------------------------- data
    def set_models(self, models):
        self.models = list(models)
        self._count.set(f"{len(self.models)} models" if self.models else "")
        if self._open:
            self._refresh_list()

    def set_pricing(self, pricing):
        self.pricing = pricing or {}
        if self._open:
            self._refresh_list()

    def get(self):
        return self.model

    def set(self, model, notify=True):
        self.model = model or ""
        self._display.set(self.model or "default")
        if notify:
            self.on_change(self.model)

    def clear(self):
        self.set("")

    def set_loading(self, loading):
        self._loading = loading
        self.refresh_btn.configure(text="…" if loading else "⟳",
                                   state="disabled" if loading else "normal")
