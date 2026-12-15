#!/usr/bin/env python3
"""Regenerate model_pricing.json from a saved Command Code MOAT page export.

The MOAT page (commandcode.ai/.../settings/moat) lists every model with its
context size, intelligence score, per-1M-token prices and capabilities.  This
script parses the saved HTML, matches the display names against the ids from
``cmd --list-models`` and writes the merged metadata to model_pricing.json.

Usage:
    python3 extract_moat.py "MOAT - Command Code (....html)" [-o model_pricing.json]
"""
from __future__ import annotations

import argparse
import html
import json
import os
import re
import subprocess
import sys
from html.parser import HTMLParser


class TableParser(HTMLParser):
    """Collect <table> rows even when the export omits end tags."""

    def __init__(self):
        super().__init__()
        self.rows = []
        self._row = None
        self._cell = None
        self._in_table = False

    def _flush_cell(self):
        if self._cell is not None and self._row is not None:
            text = html.unescape(" ".join(self._cell))
            self._row.append(" ".join(text.split()))
        self._cell = None

    def _flush_row(self):
        self._flush_cell()
        if self._row is not None:
            self.rows.append(self._row)
        self._row = None

    def handle_starttag(self, tag, attrs):
        if tag == "table":
            self._in_table = True
        elif not self._in_table:
            return
        elif tag == "tr":
            self._flush_row()
            self._row = []
        elif tag in ("td", "th"):
            self._flush_cell()
            if self._row is None:
                self._row = []
            self._cell = []

    def handle_endtag(self, tag):
        if tag == "table":
            self._flush_row()
            self._in_table = False
        elif tag == "tr":
            self._flush_row()
        elif tag in ("td", "th"):
            self._flush_cell()

    def handle_data(self, data):
        if self._cell is not None:
            self._cell.append(data)


def parse_moat_table(html_text):
    """Return [{name, context, intelligence, input, output, cache_read,
    cache_write, caps}] from a saved MOAT page."""
    parser = TableParser()
    parser.feed(html_text)
    rows = [r for r in parser.rows if len(r) >= 8]
    if not rows:
        raise SystemExit("no pricing table found in the HTML file")
    header, rows = rows[0], rows[1:]
    index = {name.lower(): i for i, name in enumerate(header)}
    out = []
    for r in rows:
        name = r[index.get("model", 0)].strip()
        if not name:
            continue
        out.append({
            "name": name,
            "context": r[index.get("context", 1)],
            "intelligence": r[index.get("intelligence", 2)],
            "input": r[index.get("input", 3)],
            "output": r[index.get("output", 4)],
            "cache_read": r[index.get("cache read", 5)],
            "cache_write": r[index.get("cache write", 6)],
            "caps": r[index.get("caps", 7)],
        })
    return out


def list_cli_models():
    proc = subprocess.run(["cmd", "--list-models"], capture_output=True,
                          text=True, timeout=90)
    text = proc.stdout or proc.stderr or ""
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    from model_selector import parse_models
    return [m for m, _desc in parse_models(text)]


def normalize(name):
    """'GLM-5.3 Flash -70%' -> 'glm-5-3-flash'."""
    name = name.strip()
    name = re.sub(r"\s*-\d+%$", "", name)          # trailing discount
    name = re.split(r"\s+[·|]\s+|Off-peak", name)[0]
    name = re.sub(r"\((latest|beta|preview)\)", "", name, flags=re.I)
    name = name.lower().replace(".", "-")
    name = re.sub(r"[^a-z0-9]+", "-", name).strip("-")
    return name


def compact(name):
    """'Qwen 3.8 Max-0902' -> 'qwen38max0902' (for fuzzy matching)."""
    return re.sub(r"[^a-z0-9]+", "", normalize(name))


def match_models(moat_rows, cli_ids):
    """Map CLI model ids to MOAT rows by normalized short name."""
    from difflib import SequenceMatcher

    cli_keys = {}
    for mid in cli_ids:
        short = compact(mid.split("/")[-1])
        full = compact(mid)
        cli_keys[mid] = (short, full)

    matched = {}
    used = set()
    for row in moat_rows:
        key = compact(row["name"])
        if not key:
            continue
        scores = []
        for mid, (short, full) in cli_keys.items():
            ratio = max(SequenceMatcher(None, key, short).ratio(),
                        SequenceMatcher(None, key, full).ratio())
            scores.append((ratio, mid))
        if not scores:
            continue
        best = max(r for r, _ in scores)
        if best < 0.80:
            # prefix fallback: 'nemotron3ultra' is a prefix of the full id;
            # for 'subqsavant14free...' pick the longest matching id
            candidates = []
            for mid, (short, full) in cli_keys.items():
                for k in (short, full):
                    if len(k) >= 8 and (k.startswith(key) or key.startswith(k)):
                        candidates.append((len(k), mid, k))
            if candidates:
                longest = max(c[0] for c in candidates)
                for length, mid, _k in candidates:
                    if length == longest:
                        matched[mid] = row
                        used.add(id(row))
            continue
        for ratio, mid in scores:
            if ratio >= best - 0.001 and ratio >= 0.80:
                matched[mid] = row
                used.add(id(row))
    unmatched_moat = [r["name"] for r in moat_rows if id(r) not in used]
    unmatched_cli = [m for m in cli_ids if m not in matched]
    return matched, unmatched_moat, unmatched_cli


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("html_file")
    ap.add_argument("-o", "--output", default="model_pricing.json")
    args = ap.parse_args()
    with open(args.html_file, encoding="utf-8", errors="replace") as f:
        moat_rows = parse_moat_table(f.read())
    cli_ids = list_cli_models()
    matched, unmatched_moat, unmatched_cli = match_models(moat_rows, cli_ids)

    data = {
        "source": os.path.basename(args.html_file),
        "models": {mid: matched[mid] for mid in cli_ids if mid in matched},
        "unmatched_moat": unmatched_moat,
        "unmatched_cli": unmatched_cli,
    }
    with open(args.output, "w") as f:
        json.dump(data, f, indent=1, ensure_ascii=False)
    print(f"MOAT rows: {len(moat_rows)} · CLI models: {len(cli_ids)} · "
          f"matched: {len(data['models'])}")
    print(f"  unmatched in MOAT page: {len(unmatched_moat)}")
    print(f"  unmatched in cmd list:  {len(unmatched_cli)}")
    print(f"wrote {args.output}")


if __name__ == "__main__":
    main()
