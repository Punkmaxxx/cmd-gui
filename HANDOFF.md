# HANDOFF.md

> Read this first if you are taking over this project. It captures the current
> state, how to run it, the traps, and what is worth doing next.

## Project at a glance

| | |
|---|---|
| **Name** | cmd-gui |
| **What it is** | Native desktop GUI for the Command Code CLI (`cmd`): an embedded pty-backed VT100/xterm terminal plus a searchable model selector with pricing |
| **Language / stack** | Python 3.10+ (stdlib only), Tkinter |
| **Local path** | `/home/zoat/Public/sandbox/CC/cmd-gui` |
| **Remote** | https://github.com/Punkmaxxx/cmd-gui |
| **Entry point(s)** | `cmd_gui.py` (launcher: `./cmd-gui`) |

## Current state

- Build / test status: `test_terminal.py` 26/26, `test_pty.py` 6/6,
  `test_models.py` 10/10, `test_gui.py` 15/15 (needs a display or `xvfb-run`)
- Working tree / last commit: initial commit
- Verified working: real `cmd` and `top` TUIs render in the embedded terminal
  (screenshot-verified under Xvfb); the model drawer loads all 115 models from
  `cmd --list-models`; pricing is merged for 114/115 models
- Known-broken or not yet done: mouse reporting is not implemented;
  `tencent/hy3-paid` has no pricing row on the MOAT page; no kitty keyboard
  protocol support

## Architecture

- `terminal.py` — VT100/xterm screen emulator: cell grid, escape-sequence
  parser, scrollback, alternate screen, scroll regions, SGR colors, wide chars
- `pty_session.py` — runs a command in a pty (`openpty` + `Popen`, controlling
  tty via `TIOCSCTTY`), reader thread, resize via `TIOCSWINSZ`, signal control
- `terminal_view.py` — Tk widget: renders the `Screen` into a `Text` widget
  (dirty-row diffing, history sync, cursor, tag cache), maps keys to escapes
- `model_selector.py` — parses `cmd --list-models` (vendor-prefixed *and* bare
  ids), searchable drawer widget, price formatting helpers
- `cmd_gui.py` — main window: command/directory/model bars, menu, status bar,
  session lifecycle, background model refresh, config persistence
- `model_pricing.json` — merged per-model pricing metadata (generated)
- `extract_moat.py` — regenerates `model_pricing.json` from a saved MOAT page
- `screenshot_gui.py` — dev helper: launch the GUI, screenshot, quit

## Runbook

```bash
./cmd-gui                                   # or: python3 cmd_gui.py
python3 test_terminal.py
python3 test_pty.py
python3 test_models.py
xvfb-run -a -s "-screen 0 1400x900x24" python3 test_gui.py
python3 extract_moat.py "MOAT - Command Code ....html"   # refresh pricing
```

## Key behaviors to preserve

- Model ids always come from `cmd` itself; the MOAT page only supplies display
  metadata (display names are not valid `-m` values).
- The child must keep the pty as its controlling terminal, otherwise `Ctrl-C`
  never generates SIGINT for the foreground job.
- Text widget layout invariant: scrollback history lines first, then exactly
  `screen.rows` screen lines (`_sync_history` / `_render_row` rely on it).
- Only the discounted (last) price in a MOAT cell is the effective price.

## Gotchas

- On Wayland, X11 root-window captures are black even though the app renders:
  verify visually under `xvfb-run` instead.
- Tk widget *constructor* padding takes one screen distance; a `(top, bottom)`
  tuple raises `TclError` (tuples are only valid in `pack()`/`grid()`).
- `cmd --list-models` mixes `vendor/model` and bare `model` ids and ends with a
  headless-only "Decision models" section: parse accordingly or lose entries.
- `pty.fork()` warns in threaded processes on Python 3.14; `openpty` +
  `Popen` + `TIOCSCTTY` avoids the fork-in-thread hazard.
- The model list takes ~3 s to load: fetch it in a thread and keep a disk cache
  so the drawer is usable immediately.

## Next steps / ideas

- Mouse reporting (1000/1002/1006 SGR) and kitty keyboard protocol
- Multiple sessions (tabs)
- Re-export the MOAT page to refresh pricing when `cmd` adds models

## Environment notes

- Linux (Wayland session; `:0` is Xwayland), Python 3.14, Tk 9.0
- `cmd` v1.96.1 installed at `/usr/local/bin/cmd`
- Config: `~/.config/cmd-gui/config.json`; model cache:
  `~/.cache/cmd-gui/models.json`
