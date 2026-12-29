# Skyhook

Talk or type, and Claude Code operates your niri desktop while you watch.

| Shortcut | |
|---|---|
| Super+Space | Talk. It stops listening when you do, or press again. |
| Super+A | Type a request. Also: mode, model and recent requests. |
| Super+Backspace | Stop now. |

    ./install.sh        # command, user service and niri shortcuts, for this user
    skyhook doctor      # check everything it needs
    ./uninstall.sh

Needs niri, Quickshell, PipeWire, uv, and Claude Code signed in. For an Arch package instead:
`cd packaging && makepkg -si`, then include `/usr/share/doc/skyhook/skyhook.kdl` from your niri
config and run `systemctl --user enable --now skyhook`.

## Modes

- **Do it**: acts, and asks before risky steps.
- **Ask each step**: every action needs your yes.
- **Show me**: points at the steps and explains, never acts.

Also `skyhook ask "…"`, `skyhook set model opus`, `skyhook history`. Settings are in
`~/.config/skyhook/config.json`; restart with `systemctl --user restart skyhook` after editing it.

## How it works

`skyhook daemon` keeps an unmodified `claude -p` running with its own sign-in. Claude's shell, file and web tools are
off; it only gets the desktop tools in `tools.py`, over MCP. Screenshots use wlr-screencopy, input uses niri's virtual
pointer and keyboard (`wl.py`), and windows come from niri's IPC. The overlay is `ui/shell.qml`.

## Safety, and its limits

- Commands in a terminal, sending in chat and mail apps, and buttons labelled Send, Delete, Pay and so on need your
  yes. `safety.py` decides that, not Claude. Claude is also told to flag anything else that is hard to undo.
- A click is judged by the label Claude reports. A button that does something its label does not say can get through.
- Password managers are black in screenshots and Skyhook refuses to act on them. Passwords shown elsewhere, for
  example in a web page, are visible to Claude.
- If the focus moves to another window, the step stops and Claude looks again.

## What leaves this computer

Screenshots of the focused screen, window titles and your request go to Anthropic while a request runs, on your
Claude plan. Speech is turned into text here. History (text only) is in `~/.local/share/skyhook/history.jsonl`; set
`keep_history` to false to turn it off.

This is a personal tool. To give it to other people, have each of them sign in to their own Claude Code; see
https://code.claude.com/docs/en/legal-and-compliance.

## Tests

`uv run pytest`. Rotated screens are covered by calculation only, not on a real rotated monitor.
