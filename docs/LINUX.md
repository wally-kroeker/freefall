# Freefall's Python CLI on Linux (this fork)

`freefall run` on an X11 desktop (Xfce, or any X11 session), and on Hyprland
([HYPRLAND.md](HYPRLAND.md)). Other Wayland desktops are refused.

On X11: capture with mss, input through XTest, and XInput2 raw events for Esc
twice and for noticing the user. No root, no new dependency; needs libX11,
libXtst and libXi. Voice needs the `voice` and `local-stt` extras.

## Start, with a model server on this computer or a trusted one

    export FREEFALL_LMSTUDIO_BASE_URL=http://127.0.0.1:8082/v1
    F="freefall run --provider lmstudio:qwen3-vl-8b --decider local --stt parakeet:v3"
    $F --text "click the search box"       # dry run: plans, posts nothing
    $F --text "click the search box" --live  # acts; asks you to type `live` first

Before typing text it asks in its terminal, because it cannot read which field
has the focus. Answer `y` there; it then goes back to the app by itself.

## Stop

Esc twice within a second, Ctrl+C in its terminal, or close the terminal.
Moving the mouse or pressing a key interrupts what it is doing.

## Limits

- It sees the whole monitor. With a hosted `--provider` the screenshot and the
  request go to that company every turn.
- Run logs, including typed text, are kept in `runs/` where it was started.
- One request per run. No accessibility tree, no Live conversation mode, no
  push-to-talk key, no spoken replies, no on-screen drawing.
- Text the keyboard layout cannot type is refused.
