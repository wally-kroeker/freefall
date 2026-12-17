# Freefall's Python CLI on Linux (this fork)

`freefall run` on an X11 desktop (Xfce, or any X11 session), and on Hyprland
([HYPRLAND.md](HYPRLAND.md)). Other Wayland desktops are refused.

On X11: capture with mss, input through XTest, and XInput2 raw events for Esc
twice and for noticing the user. No root, no new dependency; needs libX11,
libXtst and libXi. Voice needs the `voice` and `local-stt` extras.

## Start, with a model server on this computer or a trusted one

    export FREEFALL_LMSTUDIO_BASE_URL=http://127.0.0.1:8082/v1
    F="freefall run --provider lmstudio:qwen3-vl-8b --decider local --stt whisper:small"
    $F --text "click the search box"       # dry run: plans, posts nothing
    $F --text "click the search box" --live  # acts; asks you to type `live` first

Name `--provider` and `--decider` every time. The default checker is a hosted
OpenAI model that gets the screenshot too if an OpenAI key is in the environment.
Install the speech model first: `freefall speech-model install whisper:small`.
(`parakeet:v3` cannot be downloaded at the moment, upstream issue #1720.)

It cannot read which field has the focus, so it asks in its terminal before text
with a space or line break in it, and before Return or Space. A single word goes
in without asking. Answer `y` there; it then goes back to the app by itself.

## Stop

Esc twice within a second, Ctrl+C in its terminal, or close the terminal.
Moving the mouse or pressing a key interrupts what it is doing.

## Limits

- It sees the whole monitor. With a hosted `--provider` the screenshot and the
  request go to that company every turn.
- Run logs, including typed text, are kept in `runs/` where it was started.
- It cannot read button names here, so the check that asks before pressing Send,
  Delete or Pay does not work for clicks. The key-combination rules and the
  deny list still apply. Do not use it signed in to anything that matters.
- Through a remote desktop in a browser, keep the tab windowed: a fullscreen
  browser can keep Esc for itself.
- One request per run. No accessibility tree, no Live conversation mode, no
  push-to-talk key, no spoken replies, no on-screen drawing.
- Text the keyboard layout cannot type is refused.

## Talking with it

`freefall talk --live` holds a spoken conversation through a Live model (default
`gemini-live:gemini-live-1`, key `GEMINI_API_KEY`): it hears the microphone, sees
the screen, answers aloud and acts. Without `--live` nothing is clicked or typed.
The microphone and the screen go to that model for as long as it runs, so it ends
by itself after 15 minutes (`--minutes N`). Esc twice or Ctrl+C ends it earlier.
Name `--provider` too: long jobs are handed to that planner. A second model finds what
to click (`--grounder`, default `gemini:gemini-3.5-flash`).

Questions before typing are still answered in the terminal with `y`. Keys never go
to Freefall's own terminal: the app to type into has to be on the screen.
It cannot open programs or draw on the screen here.

`--sandbox` is for a throwaway computer (a container or a VM with nothing private
in it). It never asks, and the model gets a `run` tool: any shell command, as your
user, including starting and installing programs. A web page it reads could then
talk it into running something, so never use it on your own computer.
