# Freefall on Hyprland (this fork)

Runs the Python CLI (`freefall run`) on a Hyprland desktop. Upstream's Linux
client is not used: it takes typed text only, refuses Drive mode, and posts
Wayland input through the RemoteDesktop portal, which Hyprland does not have.

| Part | How |
|---|---|
| Screen | `grim`, one whole monitor (the one under the cursor). Through a pipe, never saved |
| Pointer | Hyprland's cursor dispatcher; buttons, wheel and keys through `/dev/uinput` |
| Voice | microphone (`--voice`) and speech-to-text on this computer (`--stt parakeet:v3`) |
| Stop | Escape, seen through a temporary Hyprland bind that is removed at exit |

## Start (everything on this computer, no key)

Start a vision model server on 127.0.0.1 first, then, in a terminal inside Hyprland:

    export FREEFALL_LMSTUDIO_BASE_URL=http://127.0.0.1:8082/v1
    F="freefall run --provider lmstudio:qwen3-vl-8b --decider local --stt parakeet:v3"
    $F --text "click the search box"          # dry run: plans, posts nothing
    $F --voice                                # the same, spoken
    $F --voice --live                         # acts; asks you to type `live` first

One request per run. `freefall doctor` shows what is missing.

## Stop

- Escape twice within a second.
- Moving the mouse interrupts what it is doing.
- Ctrl+C in its terminal, or close the terminal, or `pkill -f 'freefall run'`.

`--live` refuses to start when the Escape bind did not take, and stops if
Hyprland stops answering.

## Know before you use it

- It sees the WHOLE monitor, including open password managers and messages.
- With the commands above nothing leaves the computer. With a hosted
  `--provider`, the screenshot and the request go to that company every turn.
- Run logs, including typed text, are kept in `runs/` under the folder it was
  started in (owner-only files).
- Keys YOU press (other than Escape) do not pause it, unlike on macOS.
- Types plain US-ASCII only; assumes a US keyboard layout.
- The Super key is refused, so it cannot open apps: have the window open first.
- No reading of app elements (accessibility), no Live conversation mode, no
  push-to-talk key, no spoken replies, no on-screen drawing.
