"""Live input, the stop monitor and the app in front, on X11.

Input goes through XTest. Characters are looked up in the user's own keyboard
layout; a character the layout cannot type is refused before anything of the
line is typed. The monitor reads XInput2 raw events, which need no special
permission and arrive even while an app grabs the keyboard.
"""

from __future__ import annotations

import ctypes as C
import os
import select
import threading
import time

from .. import _x11
from .events import OSEvent
from .own import OWN

KEY_GAP_S = 0.006
BUTTONS = {"left": 1, "middle": 2, "right": 3}
WHEEL_UP, WHEEL_DOWN, WHEEL_LEFT, WHEEL_RIGHT = 4, 5, 6, 7
# An OSEvent scroll line stands for 40 px (events.SCROLL_PX_PER_LINE); one wheel
# notch moves a page in Chromium by 120 px (measured 2026-12-17).
LINES_PER_NOTCH = 3
KEYS_UP_S = 1.0  # how long a press waits for the user to let go of the keys
SHIFT = 0xFFE1
ESCAPE = 0xFF1B
RETURN, TAB, KP_ENTER = 0xFF0D, 0xFF09, 0xFF8D

# Shared key names (act/keys.py) that are not a character -> X keysyms.
KEYSYMS: dict[str, int] = {
    "return": RETURN,
    "tab": TAB,
    "space": 0x20,
    "delete": 0xFF08,  # BackSpace: the shared key table's name for it
    "escape": ESCAPE,
    "forwarddelete": 0xFFFF,
    "home": 0xFF50,
    "left": 0xFF51,
    "up": 0xFF52,
    "right": 0xFF53,
    "down": 0xFF54,
    "pageup": 0xFF55,
    "pagedown": 0xFF56,
    "end": 0xFF57,
    "help": 0xFF6A,
    "capslock": 0xFFE5,
    "volumedown": 0x1008FF11,
    "mute": 0x1008FF12,
    "volumeup": 0x1008FF13,
    "shift": SHIFT,
    "rightshift": 0xFFE2,
    "control": 0xFFE3,
    "rightcontrol": 0xFFE4,
    "option": 0xFFE9,
    "rightoption": 0xFFEA,
    "cmd": 0xFFEB,
    "rightcmd": 0xFFEC,
    **{f"f{n}": 0xFFBD + n for n in range(1, 13)},
}


def keysym(name: str | None) -> int | None:
    if not name:
        return None
    if len(name) == 1:
        return ord("=") if name == "+" else ord(name)  # "+" is the = key, as on the other platforms
    return KEYSYMS.get(name)


def char_keysym(ch: str) -> int:
    if ch in "\n\r":
        return RETURN
    if ch == "\t":
        return TAB
    code = ord(ch)
    return code if code < 0x100 else 0x01000000 | code


class X11Backend:
    name = "xtest"
    max_type_chars = 1_000  # keeps one line short enough to stop between lines

    def __init__(self) -> None:
        self._t = _x11.lib("Xtst")
        self._c = _x11.Connection()
        self._c.x.XQueryKeymap.argtypes = [C.c_void_p, C.c_char_p]
        self._down: set[int] = set()  # keycodes this backend holds
        n = C.c_int()
        if not self._t.XTestQueryExtension(self._c.d, *[C.byref(n)] * 4):
            self._c.close()
            raise RuntimeError("this X server has no XTest extension, so --live cannot post input")

    def _keycode(self, sym: int | None) -> int:
        return self._c.x.XKeysymToKeycode(self._c.d, sym) if sym else 0

    def _char(self, ch: str) -> tuple[int, bool] | None:
        """(keycode, needs shift) in the active layout, None if it has none."""
        sym = char_keysym(ch)
        code = self._keycode(sym)
        for level in (0, 1) if code else ():
            if self._c.x.XkbKeycodeToKeysym(self._c.d, code, 0, level) == sym:
                return code, bool(level)
        return None

    def refuses(self, events: list[OSEvent]) -> str | None:
        """Why a whole line is refused, checked before its first event."""
        for e in events:
            if e.kind == "key_down" and not self._keycode(keysym(e.key)):
                return f"this keyboard has no {e.key!r} key. Nothing was pressed."
            if e.kind == "unicode":
                bad = next((ch for ch in (e.text or "").replace("\r\n", "\n") if self._char(ch) is None), None)
                if bad is not None:
                    return f"this keyboard layout cannot type {bad!r}. Nothing was typed."
        return None

    def _others_down(self) -> set[int]:
        """Keycodes that are down and were not pressed by this backend."""
        keys = C.create_string_buffer(32)
        self._c.x.XQueryKeymap(self._c.d, keys)
        return {c for c in range(8, 256) if keys.raw[c >> 3] >> (c & 7) & 1} - self._down

    def _wait_for_fingers(self) -> None:
        """The server drops a press of a key that is already down, and a held
        modifier changes what any key means. So wait until the user's fingers
        are off the keys (the Return that just answered a question), and let go
        of what is still down after that."""
        end = time.monotonic() + KEYS_UP_S
        while held := self._others_down():
            if time.monotonic() >= end:
                for code in held:
                    self._t.XTestFakeKeyEvent(self._c.d, code, 0, 0)
                self._c.x.XSync(self._c.d, 0)
                return
            time.sleep(0.01)

    def _key(self, code: int, down: bool) -> None:
        if down:
            if code not in self._down:
                self._wait_for_fingers()
            self._down.add(code)
            OWN.press(("key", code))
        else:
            self._down.discard(code)
        self._t.XTestFakeKeyEvent(self._c.d, code, int(down), 0)
        self._c.x.XSync(self._c.d, 0)

    def _button(self, button: int, down: bool) -> None:
        if down:
            OWN.press(("button", button))
        self._t.XTestFakeButtonEvent(self._c.d, button, int(down), 0)
        self._c.x.XSync(self._c.d, 0)

    def _move(self, x: float, y: float) -> None:
        ix, iy = round(x), round(y)
        OWN.move(ix, iy)
        self._t.XTestFakeMotionEvent(self._c.d, -1, ix, iy, 0)
        self._c.x.XSync(self._c.d, 0)

    def post(self, e: OSEvent) -> None:
        if e.kind == "sleep":
            time.sleep(e.ms / 1000.0)
        elif e.kind in {"mouse_move", "mouse_drag", "mouse_down", "mouse_up", "scroll"}:
            if e.x is not None and e.y is not None:
                self._move(e.x, e.y)
            if e.kind in {"mouse_down", "mouse_up"}:
                self._button(BUTTONS[e.button], e.kind == "mouse_down")
            elif e.kind == "scroll":
                # OSEvent: vertical negative = down, horizontal positive = left.
                for n, plus, minus in ((e.dy, WHEEL_UP, WHEEL_DOWN), (e.dx, WHEEL_LEFT, WHEEL_RIGHT)):
                    for _ in range(max(1, round(abs(n) / LINES_PER_NOTCH)) if n else 0):
                        self._button(plus if n > 0 else minus, True)
                        self._button(plus if n > 0 else minus, False)
        elif e.kind in {"key_down", "key_up"}:
            code = self._keycode(keysym(e.key))
            if not code:
                raise ValueError(f"unavailable key on this keyboard: {e.key!r}")
            self._key(code, e.kind == "key_down")
        elif e.kind == "unicode":
            keys = [self._char(ch) for ch in (e.text or "").replace("\r\n", "\n")]
            if None in keys:
                raise ValueError("text this keyboard layout cannot type")
            shift_code = self._keycode(SHIFT)
            for code, shift in keys:
                if shift:
                    self._key(shift_code, True)
                try:
                    self._key(code, True)
                    self._key(code, False)
                finally:
                    if shift:
                        self._key(shift_code, False)
                time.sleep(KEY_GAP_S)
        else:
            raise ValueError(f"unknown event kind {e.kind}")


# ---------------------------------------------------------------- stop monitor
XI_ALL_MASTER_DEVICES = 1
XI_RAW_KEY_PRESS, XI_RAW_BUTTON_PRESS = 13, 15
GENERIC_EVENT = 35
POLL_S = 0.05
# The codes the shared monitor and the brain compare with (act/keys.py).
# Every other key is moved out of their way: X11's own code 53 is the x key.
ESC_CODE, RETURN_CODE, OTHER_KEY = 53, 36, 1000


def _select_raw_events(c: _x11.Connection) -> int:
    """Ask for raw input events; returns XInput's extension code."""
    xi = _x11.lib("Xi")
    op, ev, err = C.c_int(), C.c_int(), C.c_int()
    if not c.x.XQueryExtension(c.d, b"XInputExtension", C.byref(op), C.byref(ev), C.byref(err)):
        raise _x11.XError("this X server has no XInput extension")
    major, minor = C.c_int(2), C.c_int(1)  # from 2.1 raw events arrive during grabs too
    if xi.XIQueryVersion(c.d, C.byref(major), C.byref(minor)) or (major.value, minor.value) < (2, 1):
        raise _x11.XError("this X server has no XInput 2.1")
    bits = (C.c_ubyte * 3)()
    for kind in (XI_RAW_KEY_PRESS, XI_RAW_BUTTON_PRESS):
        bits[kind >> 3] |= 1 << (kind & 7)
    mask = _x11.XIEventMask(XI_ALL_MASTER_DEVICES, len(bits), C.cast(bits, C.POINTER(C.c_ubyte)))
    if xi.XISelectEvents(c.d, c.root, C.byref(mask), 1):
        raise _x11.XError("the X server refused to report input events")
    c.x.XSync(c.d, 0)
    return op.value


def run_monitor(monitor) -> None:
    """UserInputMonitor's thread on X11, until stop_monitor."""
    monitor._x11_stop = stop = threading.Event()
    with _x11.Connection() as c:
        opcode = _select_raw_events(c)
        codes = {c.x.XKeysymToKeycode(c.d, ESCAPE): ESC_CODE}
        codes.update({c.x.XKeysymToKeycode(c.d, s): RETURN_CODE for s in (RETURN, KP_ENTER)})
        if 0 in codes and codes[0] == ESC_CODE:
            raise _x11.XError("this keyboard layout has no Escape key to stop with")
        fd = c.x.XConnectionNumber(c.d)
        event = _x11.XEvent()
        last, looked = c.pointer(), time.monotonic()
        monitor._ready.set()
        while not stop.is_set():
            # The pointer is looked at, not listened for: a program that warps
            # it (some remote desktops do) sends no raw motion event.
            if (now := time.monotonic()) - looked >= POLL_S:
                looked, here = now, c.pointer()
                if here != last:
                    last = here
                    monitor.handle("mouse_move", None, OWN.moved_to(*here, now), now)
            if not c.x.XPending(c.d):
                select.select([fd], [], [], POLL_S)
                continue
            c.x.XNextEvent(c.d, C.byref(event))
            cookie = event.xcookie
            if event.type != GENERIC_EVENT or cookie.extension != opcode:
                continue
            if not c.x.XGetEventData(c.d, C.byref(event.xcookie)):
                continue
            kind = event.xcookie.evtype
            detail = C.cast(event.xcookie.data, C.POINTER(_x11.XIRawEvent)).contents.detail
            c.x.XFreeEventData(c.d, C.byref(event.xcookie))
            now = time.monotonic()
            if kind == XI_RAW_KEY_PRESS:
                monitor.handle(
                    "key_down", codes.get(detail, OTHER_KEY + detail), OWN.took_press(("key", detail), now), now
                )
            elif kind == XI_RAW_BUTTON_PRESS:
                what = "scroll" if detail in (WHEEL_UP, WHEEL_DOWN, WHEEL_LEFT, WHEEL_RIGHT) else "mouse_down"
                monitor.handle(what, None, OWN.took_press(("button", detail), now), now)


def stop_monitor(monitor) -> None:
    stop = getattr(monitor, "_x11_stop", None)
    if stop is None:
        return
    stop.set()
    thread = monitor._thread
    if thread is not None and thread is not threading.current_thread():
        thread.join(timeout=3.0)


# ---------------------------------------------------------------- app in front
def _ask_active(c: _x11.Connection, window: int) -> None:
    """Ask the window manager to give `window` the focus."""
    e = _x11.XEvent()
    e.xclient.type = 33  # ClientMessage
    e.xclient.window = window
    e.xclient.message_type = c.atom("_NET_ACTIVE_WINDOW")
    e.xclient.format = 32
    e.xclient.data[0] = 2  # asked for by the user, through a tool
    masks = (1 << 19) | (1 << 20)  # SubstructureNotify | SubstructureRedirect
    c.x.XSendEvent(c.d, c.root, 0, masks, C.byref(e))
    c.x.XSync(c.d, 0)


def raise_own_terminal() -> bool:
    """Bring the terminal Freefall runs in to the front, so the answer to a
    question typed there does not land in the app being driven. The terminal
    names its window in WINDOWID; without it nothing happens."""
    try:
        window = int(os.environ.get("WINDOWID", ""))
        with _x11.Connection() as c:
            if window not in c.longs(c.root, "_NET_CLIENT_LIST"):
                return False
            _ask_active(c, window)
    except (ValueError, _x11.XError):
        return False
    return True


def own_terminal_in_front() -> bool:
    """True when the window with the focus is the terminal Freefall runs in."""
    try:
        window = int(os.environ.get("WINDOWID", ""))
        with _x11.Connection() as c:
            return c.longs(c.root, "_NET_ACTIVE_WINDOW")[:1] == [window]
    except (ValueError, _x11.XError):
        return False


class X11FrontApp:
    """focus.FrontApp through the window manager's EWMH properties: after a
    confirmation in the terminal, keys go back to the app, not the terminal."""

    def _windows(self, c: _x11.Connection, pid: int) -> list[int]:
        return [w for w in c.longs(c.root, "_NET_CLIENT_LIST") if c.longs(w, "_NET_WM_PID") == [pid]]

    def front_pid(self) -> int | None:
        try:
            with _x11.Connection() as c:
                active = c.longs(c.root, "_NET_ACTIVE_WINDOW")
                pid = c.longs(active[0], "_NET_WM_PID") if active and active[0] else []
        except _x11.XError:
            return None
        return pid[0] if pid else None

    def activate(self, pid: int) -> bool:
        try:
            with _x11.Connection() as c:
                windows = self._windows(c, pid)
                if not windows:
                    return False
                _ask_active(c, windows[-1])
        except _x11.XError:
            return False
        return True

    def open_app(self, pid: int) -> bool:
        return False

    def bundle_id(self, pid: int) -> str | None:
        try:
            with _x11.Connection() as c:
                return next((k for w in self._windows(c, pid) if (k := c.window_class(w))), None)
        except _x11.XError:
            return None

    def app_name(self, pid: int) -> str | None:
        name = "".join(ch for ch in self.bundle_id(pid) or "" if ch.isprintable())[:60].strip()
        return name or None


Backend, FrontApp = X11Backend, X11FrontApp
