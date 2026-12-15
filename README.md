# Command Code GUI

A native desktop window for the **Command Code** coding agent (`cmd`).

It embeds a real VT100/xterm terminal (pty + custom emulator) inside a
Tkinter app, so the full `cmd` TUI works exactly as it does in a terminal,
with the usual GUI conveniences around it.

![screenshot](screenshot.png)

## Features

- Full terminal emulation: alternate screen, scroll regions, 256-color and
  truecolor SGR, wide characters, scrollback, bracketed paste, cursor keys
- Toolbar to set the command line and working directory, then Start / Stop /
  Restart the session
- Model selector: searchable list of every model from `cmd --list-models`
  (cached on disk, refreshed in the background); the chosen model is passed
  to the session as `-m <model>`
- Per-model pricing: input/output price, context size and intelligence score
  shown next to each model, merged from a saved MOAT page export
  (`model_pricing.json`, regenerate with `extract_moat.py`)
- Scrollback with the mouse wheel + scrollbar; copy/paste
- Font zoom (`Ctrl+Shift++` / `Ctrl+Shift+-` / `Ctrl+Shift+0`)
- Remembers command, directory, font size and window geometry between runs
- Works with any CLI, not just `cmd` (test with `top`, `less`, `htop`, …)

## Run

```bash
./cmd-gui                       # or: python3 cmd_gui.py
python3 cmd_gui.py --command "cmd" --dir ~/myproject
```

Requires Python 3.10+ with Tkinter (`python3-tk` on Debian/Ubuntu).
No third-party packages.

Optional desktop launcher:

```bash
cp cmd-gui.desktop ~/.local/share/applications/
```

## Keyboard

| Keys | Action |
| --- | --- |
| everything else | goes to the terminal (`Ctrl+C` interrupts, arrows, F-keys, …) |
| `Ctrl+Shift+C` | copy selection |
| `Ctrl+Shift+V` / `Shift+Insert` | paste |
| `Ctrl+Shift++` / `-` / `0` | zoom in / out / reset |
| `F5` | restart session |
| `F6` | stop session |

## Layout

| File | Purpose |
| --- | --- |
| `terminal.py` | VT100/xterm screen emulator (cell grid, parser, scrollback) |
| `pty_session.py` | runs the command in a pty, streams output, handles resize/signals |
| `terminal_view.py` | Tk widget: renders the screen, maps keys to escape sequences |
| `model_selector.py` | model list parsing + searchable selector drawer |
| `model_pricing.json` | per-model pricing/context/intelligence from a MOAT page export |
| `extract_moat.py` | regenerates `model_pricing.json` from a saved MOAT HTML page |
| `cmd_gui.py` | application window, toolbar, menu, config |
| `test_terminal.py` | emulator unit tests (headless) |
| `test_pty.py` | pty session tests (headless) |
| `test_models.py` | model list parsing tests (headless) |
| `test_gui.py` | end-to-end GUI tests (needs a display) |
| `screenshot_gui.py` | dev helper: launch, screenshot, quit |

## Tests

```bash
python3 test_terminal.py
python3 test_pty.py
python3 test_models.py
xvfb-run -a -s "-screen 0 1400x900x24" python3 test_gui.py   # headless
```

## Notes

- Model ids always come from `cmd` itself (they are what `-m` accepts); the
  MOAT page only contributes display metadata, matched by model name.
- On Wayland, screenshots of the window come out black through X11 grab;
  run under `xvfb-run` for visual checks (the app itself runs fine).
- Mouse reporting is not implemented; apps that require the mouse still
  work through their keyboard bindings.
