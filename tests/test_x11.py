"""The X11 backend against a private, empty X server (Xvfb) this file starts.

Never the real screen: DISPLAY is replaced for every test, and without Xvfb the
tests are skipped. `xdotool` plays the user: it injects through XTest, as a
remote desktop does, so it looks exactly like the agent's own input.
"""

from __future__ import annotations

import asyncio
import ctypes as C
import shutil
import subprocess
import sys
import time

import pytest

from freefall import _linux
from freefall.act.keys import KEY_CODES
from freefall.act.own import Own

needs_x = pytest.mark.skipif(
    sys.platform != "linux" or not shutil.which("Xvfb") or not shutil.which("xdotool"), reason="needs Xvfb and xdotool"
)


@pytest.fixture(scope="module")
def server():
    p = subprocess.Popen(
        ["Xvfb", "-displayfd", "1", "-screen", "0", "1280x800x24", "-nolisten", "tcp"],
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        text=True,
    )
    yield ":" + p.stdout.readline().strip()
    p.terminate()
    p.wait()


@pytest.fixture
def x11(server, monkeypatch):
    for name in ("WAYLAND_DISPLAY", "XDG_SESSION_TYPE", "HYPRLAND_INSTANCE_SIGNATURE"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("DISPLAY", server)
    from freefall.act import x11 as module

    monkeypatch.setattr(module, "OWN", Own())
    return module


def user(*args):
    subprocess.run(["xdotool", *map(str, args)], check=True)


def until(check, timeout=3.0):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if check():
            return True
        time.sleep(0.01)
    return False


@pytest.fixture
def monitor(x11):
    from freefall.act.interrupt import UserInputMonitor
    from freefall.safety.killswitch import KillSwitch

    seen: list = []
    m = UserInputMonitor(KillSwitch(), on_user_input=lambda kind, code, at: seen.append((kind, code))).start()
    assert m.error is None
    m.seen = seen
    yield m
    m.stop()


class Window:
    """A window with the keyboard focus that records what reaches it."""

    def __init__(self):
        from freefall import _x11

        self.c = c = _x11.Connection()
        x = c.x
        x.XCreateSimpleWindow.restype = C.c_ulong
        x.XCreateSimpleWindow.argtypes = [C.c_void_p, C.c_ulong] + [C.c_int] * 2 + [C.c_uint] * 3 + [C.c_ulong] * 2
        x.XSelectInput.argtypes = [C.c_void_p, C.c_ulong, C.c_long]
        x.XMapWindow.argtypes = [C.c_void_p, C.c_ulong]
        x.XSetInputFocus.argtypes = [C.c_void_p, C.c_ulong, C.c_int, C.c_ulong]
        x.XLookupString.argtypes = [C.c_void_p, C.c_char_p, C.c_int, C.c_void_p, C.c_void_p]
        self.w = x.XCreateSimpleWindow(c.d, c.root, 0, 0, 1280, 800, 0, 0, 0xFFFFFF)
        x.XSelectInput(c.d, self.w, 1 | 4 | 8)  # key press, button press, button release
        x.XMapWindow(c.d, self.w)
        x.XSync(c.d, 0)
        x.XSetInputFocus(c.d, self.w, 1, 0)
        x.XSync(c.d, 0)
        self.text, self.buttons = "", []

    def read(self):
        from freefall import _x11

        e, buf = _x11.XEvent(), C.create_string_buffer(16)
        while self.c.x.XPending(self.c.d):
            self.c.x.XNextEvent(self.c.d, C.byref(e))
            if e.type == 2:
                n = self.c.x.XLookupString(C.byref(e), buf, 16, None, None)
                self.text += buf.raw[:n].decode("latin-1")
            elif e.type in (4, 5):
                # XButtonEvent: x, y after four window ids and a time; button after state.
                ints = C.cast(C.byref(e), C.POINTER(C.c_int))
                self.buttons.append((e.type, ints[16], ints[17], ints[21]))
        return self


@pytest.fixture
def window(x11):
    w = Window()
    yield w
    w.c.close()


def run(x11, line, live=True):
    from freefall.act.executor import Executor
    from freefall.clock import SessionClock
    from freefall.commands import parse_line
    from freefall.safety.killswitch import KillSwitch
    from freefall.types import DisplayGeometry, Frame

    frame = Frame(b"", 1280, 800, 0.0, display=DisplayGeometry(1, 0, 0, 1280, 800, 1.0))
    return asyncio.run(
        Executor(x11.X11Backend(), SessionClock(), KillSwitch(), live=live).execute(parse_line(line), frame)
    )


# ------------------------------------------------------------------------ input
@needs_x
def test_every_printable_ascii_character_arrives_as_typed(x11, window):
    from freefall.act.events import OSEvent

    text = "".join(map(chr, range(32, 127)))
    x11.X11Backend().post(OSEvent("unicode", text=text))
    assert until(lambda: len(window.read().text) >= len(text))
    assert window.text == text


@needs_x
def test_click_lands_where_it_was_aimed(x11, window):
    assert run(x11, "click 640 300").error is None
    assert until(lambda: len(window.read().buttons) >= 2)
    assert window.buttons == [(4, 640, 300, 1), (5, 640, 300, 1)]


@needs_x
def test_scroll_down_is_button_5(x11, window):
    # 240 px: two wheel notches of 120 px, each a press and a release.
    assert run(x11, "scroll 640 300 0 240").error is None
    assert until(lambda: len(window.read().buttons) >= 4)
    assert [b[3] for b in window.buttons] == [5] * 4


@needs_x
def test_text_the_layout_cannot_type_is_refused_whole(x11, window):
    res = run(x11, 'type "ok 漢"')
    assert "cannot type" in res.error and not res.injected
    time.sleep(0.1)
    assert window.read().text == ""


@needs_x
def test_every_shared_key_has_a_keysym(x11):
    assert {k for k in KEY_CODES if x11.keysym(k) is None} == {"fn"}


# ------------------------------------------------------------- stop and takeover
@needs_x
def test_the_user_stops_it_with_escape_twice(monitor):
    user("key", "Escape")
    user("key", "Escape")
    assert until(lambda: monitor.killswitch.stopped)


@needs_x
def test_the_agents_own_input_is_never_taken_for_the_user(x11, monitor, window):
    for line in ("press escape", "press escape", "click 200 200", "scroll 300 300 0 120", 'type "Hello, World"'):
        assert run(x11, line).error is None
    time.sleep(0.3)
    assert not monitor.killswitch.stopped and monitor.seen == []


@needs_x
def test_user_input_is_seen_by_kind_and_the_x_key_is_not_escape(monitor):
    user("mousemove", 901, 77)
    assert until(lambda: ("mouse_move", None) in monitor.seen)
    user("click", 1)
    assert until(lambda: ("mouse_down", None) in monitor.seen)
    user("key", "Return")
    assert until(lambda: ("key_down", 36) in monitor.seen)
    user("key", "x")
    user("key", "x")
    assert until(lambda: ("key_down", 1053) in monitor.seen)
    assert not monitor.killswitch.stopped


@needs_x
def test_the_user_stops_it_while_the_agent_types(x11, monitor, window):
    from freefall.act.events import OSEvent

    backend = x11.X11Backend()
    for n in range(40):
        backend.post(OSEvent("unicode", text="abcdefgh"))
        if n in (5, 6):
            user("key", "Escape")
        if monitor.killswitch.stopped:
            break
    assert until(lambda: monitor.killswitch.stopped)


# ------------------------------------------------------------- screen and desktop
@needs_x
def test_capture_and_displays(x11):
    from freefall.capture.backends import make_backend
    from freefall.capture.displays import cursor_position, list_displays

    (d,) = list_displays()
    assert (d.x, d.y, d.width_pt, d.height_pt, d.scale, d.is_main) == (0, 0, 1280, 800, 1.0, True)
    assert make_backend().grab(d, 640).size == (640, 400)
    user("mousemove", 33, 44)
    assert cursor_position() == (33, 44)


def test_other_desktops_are_named_or_refused(monkeypatch):
    for name in ("WAYLAND_DISPLAY", "XDG_SESSION_TYPE", "HYPRLAND_INSTANCE_SIGNATURE", "DISPLAY"):
        monkeypatch.delenv(name, raising=False)
    with pytest.raises(RuntimeError, match="no graphical session"):
        _linux.desktop()
    monkeypatch.setenv("DISPLAY", ":0")
    assert _linux.desktop() == "x11"
    monkeypatch.setenv("WAYLAND_DISPLAY", "wayland-0")
    with pytest.raises(RuntimeError, match="not supported"):
        _linux.desktop()
    monkeypatch.setenv("HYPRLAND_INSTANCE_SIGNATURE", "x")
    assert _linux.desktop() == "hyprland"


def test_raise_own_terminal_without_a_usable_window_does_nothing(monkeypatch):
    from freefall.act import x11

    class NoConnection:
        def __init__(self):
            raise x11._x11.XError("no display")

    monkeypatch.setattr(x11._x11, "Connection", NoConnection)
    for value in (None, "", "not a number", "123"):
        if value is None:
            monkeypatch.delenv("WINDOWID", raising=False)
        else:
            monkeypatch.setenv("WINDOWID", value)
        assert x11.raise_own_terminal() is False


@needs_x
@pytest.mark.parametrize("held_s", [0.25, 5.0])
def test_return_arrives_while_the_user_still_holds_return(x11, window, held_s):
    """A `y` and Return answer a question; the agent's own Return follows
    before the finger is off the key. The server drops a press of a key that
    is already down, so the agent waits for it, or lets go of it itself."""
    import threading

    user("keydown", "Return")
    assert until(lambda: "\r" in window.read().text)
    up = threading.Timer(held_s, user, ("keyup", "Return"))
    up.start()
    try:
        before = window.text.count("\r")
        t0 = time.monotonic()
        assert run(x11, "press return").error is None
        assert time.monotonic() - t0 < 2.5
        assert until(lambda: window.read().text.count("\r") > before)
    finally:
        up.cancel()
        user("keyup", "Return")


@needs_x
def test_a_key_the_agent_holds_is_left_down(x11, window):
    backend = x11.X11Backend()
    from freefall.act.events import OSEvent

    t0 = time.monotonic()
    for kind, key in (("key_down", "shift"), ("key_down", "a"), ("key_up", "a"), ("key_up", "shift")):
        backend.post(OSEvent(kind, key=key))
    assert time.monotonic() - t0 < 0.5
    assert until(lambda: window.read().text == "A")
