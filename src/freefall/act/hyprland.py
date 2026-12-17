"""Live input on Hyprland, the stop key, and the app in front.

- Pointer position: Hyprland's own cursor dispatcher. Buttons, wheel and keys:
  two uinput devices made here (no dependency), which exist only while a
  --live run does. Needs write access to /dev/uinput.
- Keys are sent as US-layout key codes. Text outside US ASCII is refused
  before anything is typed. wtype is not used on purpose: Hyprland can read its
  made-up keymap as Escape, which would set off the stop key.
- The Super key is refused: Hyprland's own shortcuts sit on it, and some of
  them end the session.
- Stop: reading /dev/input needs root or the `input` group, so Escape is seen
  through a temporary Hyprland bind instead. The bind passes Escape on to the
  app as usual. It is read back after it is made; without it --live refuses to
  start. A pointer that moves without us counts as the user taking over. Other
  keys the user presses are NOT seen, unlike on macOS and Windows.
"""

from __future__ import annotations

import fcntl
import os
import select
import struct
import threading
import time
from collections import deque

from .. import _hypr
from .events import OSEvent

# linux/uinput.h and linux/input-event-codes.h
UI_SET_EVBIT = 0x40045564
UI_SET_KEYBIT = 0x40045565
UI_SET_RELBIT = 0x40045566
UI_DEV_SETUP = 0x405C5503
UI_DEV_CREATE = 0x5501
EV_SYN, EV_KEY, EV_REL = 0, 1, 2
REL_X, REL_Y, REL_HWHEEL, REL_WHEEL = 0, 1, 6, 8
BUTTONS = {"left": 0x110, "right": 0x111, "middle": 0x112}
BUS_VIRTUAL = 0x06
# The compositor needs a moment to pick up a new device.
DEVICE_SETTLE_S = 0.6
KEY_GAP_S = 0.006

KEYS: dict[str, int] = {}
for _first, _row in ((2, "1234567890-="), (16, "qwertyuiop[]"), (30, "asdfghjkl;'`"), (43, "\\zxcvbnm,./")):
    KEYS.update({ch: _first + i for i, ch in enumerate(_row)})
KEYS.update({f"f{n}": 58 + n for n in range(1, 11)})
KEYS.update(
    {
        "+": 13,
        "f11": 87,
        "f12": 88,
        "escape": 1,
        "delete": 14,  # Backspace: the shared key table's name for it
        "tab": 15,
        "return": 28,
        "space": 57,
        "capslock": 58,
        "home": 102,
        "up": 103,
        "pageup": 104,
        "left": 105,
        "right": 106,
        "end": 107,
        "down": 108,
        "pagedown": 109,
        "forwarddelete": 111,
        "mute": 113,
        "volumedown": 114,
        "volumeup": 115,
        "help": 138,
        "control": 29,
        "shift": 42,
        "option": 56,
        "rightshift": 54,
        "rightcontrol": 97,
        "rightoption": 100,
    }
)
SUPER = frozenset({"cmd", "rightcmd"})
_SHIFTED = dict(zip('!@#$%^&*()_+{}:"~|<>?', "1234567890-=[];'`\\,./"))


def char_key(ch: str) -> tuple[int, bool] | None:
    """(key code, needs shift) on a US keyboard, None if it has no such key."""
    if ch in "\n\r":
        return KEYS["return"], False
    if ch == "\t":
        return KEYS["tab"], False
    if ch == " ":
        return KEYS["space"], False
    if ch in _SHIFTED:
        return KEYS[_SHIFTED[ch]], True
    if ch.isascii() and ch.isupper():
        return KEYS[ch.lower()], True
    if len(ch) == 1 and ch in KEYS:
        return KEYS[ch], False
    return None


class _Device:
    def __init__(self, name: str, keys: list[int], rels: tuple[int, ...] = ()):
        self.fd = os.open("/dev/uinput", os.O_WRONLY | os.O_NONBLOCK)
        try:
            fcntl.ioctl(self.fd, UI_SET_EVBIT, EV_KEY)
            for k in keys:
                fcntl.ioctl(self.fd, UI_SET_KEYBIT, k)
            if rels:
                fcntl.ioctl(self.fd, UI_SET_EVBIT, EV_REL)
                for r in rels:
                    fcntl.ioctl(self.fd, UI_SET_RELBIT, r)
            setup = struct.pack("<HHHH80sI", BUS_VIRTUAL, 0x1209, 0xFF01, 1, name.encode(), 0)
            fcntl.ioctl(self.fd, UI_DEV_SETUP, setup)
            fcntl.ioctl(self.fd, UI_DEV_CREATE)
        except BaseException:
            os.close(self.fd)
            raise

    def emit(self, kind: int, code: int, value: int) -> None:
        event = struct.Struct("@llHHi")
        os.write(self.fd, event.pack(0, 0, kind, code, value) + event.pack(0, 0, EV_SYN, 0, 0))


class _Own:
    """What the agent itself just did, so the monitor does not take it for
    the user: an event socket and a cursor position carry no sender."""

    ESC_S = 0.5
    MOVE_S = 1.0
    NEAR_PX = 3.0

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._escapes: deque[float] = deque(maxlen=16)
        self._moves: deque[tuple[float, float, float]] = deque(maxlen=128)

    def escape(self) -> None:
        with self._lock:
            self._escapes.append(time.monotonic())

    def move(self, x: float, y: float) -> None:
        with self._lock:
            self._moves.append((time.monotonic(), x, y))

    def took_escape(self, now: float) -> bool:
        """One agent Escape explains one Escape event."""
        with self._lock:
            while self._escapes:
                if now - self._escapes.popleft() <= self.ESC_S:
                    return True
        return False

    def moved_to(self, x: float, y: float, now: float) -> bool:
        with self._lock:
            return any(
                now - t <= self.MOVE_S and abs(x - mx) <= self.NEAR_PX and abs(y - my) <= self.NEAR_PX
                for t, mx, my in self._moves
            )


OWN = _Own()


class HyprlandBackend:
    name = "hyprland-uinput"
    max_type_chars = 1_000  # keeps one line short enough to stop between lines

    def __init__(self) -> None:
        _hypr.cursor()  # fail here, before any device exists, outside Hyprland
        try:
            self._keyboard = _Device("freefall-keyboard", sorted(set(KEYS.values())))
            self._mouse = _Device("freefall-mouse", list(BUTTONS.values()), (REL_X, REL_Y, REL_HWHEEL, REL_WHEEL))
        except OSError as exc:
            raise RuntimeError(
                f"cannot use /dev/uinput ({exc.strerror or exc}); --live needs write access to it"
            ) from exc
        time.sleep(DEVICE_SETTLE_S)

    @staticmethod
    def refuses(events: list[OSEvent]) -> str | None:
        """Why a whole line is refused, checked before its first event."""
        for e in events:
            if e.kind == "key_down" and e.key in SUPER:
                return "the Super key is refused on Hyprland: it runs the desktop's own shortcuts. Nothing was pressed."
            if e.kind == "key_down" and e.key not in KEYS:
                return f"no {e.key!r} key on Linux. Nothing was pressed."
            if e.kind == "unicode":
                bad = next((ch for ch in e.text or "" if char_key(ch) is None), None)
                if bad is not None:
                    return f"cannot type {bad!r} here: only plain US-ASCII text. Nothing was typed."
        return None

    def _move(self, x: float, y: float) -> None:
        ix, iy = round(x), round(y)
        OWN.move(ix, iy)
        _hypr.run(f"dispatch hl.dsp.cursor.move({{ x = {ix}, y = {iy} }})")

    def _tap(self, code: int, shift: bool) -> None:
        if shift:
            self._keyboard.emit(EV_KEY, KEYS["shift"], 1)
        try:
            self._keyboard.emit(EV_KEY, code, 1)
            self._keyboard.emit(EV_KEY, code, 0)
        finally:
            if shift:
                self._keyboard.emit(EV_KEY, KEYS["shift"], 0)
        time.sleep(KEY_GAP_S)

    def post(self, e: OSEvent) -> None:
        if e.kind == "sleep":
            time.sleep(e.ms / 1000.0)
        elif e.kind in {"mouse_move", "mouse_drag", "mouse_down", "mouse_up", "scroll"}:
            if e.x is not None and e.y is not None:
                self._move(e.x, e.y)
            if e.kind in {"mouse_down", "mouse_up"}:
                self._mouse.emit(EV_KEY, BUTTONS[e.button], 1 if e.kind == "mouse_down" else 0)
                time.sleep(KEY_GAP_S)
            elif e.kind == "scroll":
                # OSEvent: vertical negative = down (as REL_WHEEL), horizontal
                # positive = left (REL_HWHEEL positive = right).
                for axis, n in ((REL_WHEEL, e.dy), (REL_HWHEEL, -e.dx)):
                    for _ in range(abs(n)):
                        self._mouse.emit(EV_REL, axis, 1 if n > 0 else -1)
                        time.sleep(KEY_GAP_S)
        elif e.kind in {"key_down", "key_up"}:
            if e.key in SUPER or e.key not in KEYS:
                raise ValueError(f"unavailable key on Hyprland: {e.key!r}")
            if e.key == "escape" and e.kind == "key_down":
                OWN.escape()
            self._keyboard.emit(EV_KEY, KEYS[e.key], 1 if e.kind == "key_down" else 0)
            time.sleep(KEY_GAP_S)
        elif e.kind == "unicode":
            keys = [char_key(ch) for ch in (e.text or "").replace("\r\n", "\n")]
            if None in keys:
                raise ValueError("text outside US ASCII")
            for code, shift in keys:
                self._tap(code, shift)
        else:
            raise ValueError(f"unknown event kind {e.kind}")


# ---------------------------------------------------------------- stop monitor
ESC_EVENT = "freefall-escape"
BIND_GLOBAL = "__freefall_escape"
# Seen in every submap, with any modifier, on the lock screen and when an app
# inhibits shortcuts; never swallowed.
BIND = (
    f'eval {BIND_GLOBAL} = hl.bind("escape", hl.dsp.event("{ESC_EVENT}"), '
    "{ non_consuming = true, ignore_mods = true, locked = true, dont_inhibit = true, submap_universal = true })"
)
UNBIND = f"eval if {BIND_GLOBAL} then {BIND_GLOBAL}:unbind(); {BIND_GLOBAL} = nil end"
POLL_S = 0.05
ESC_KEYCODE = 53  # the shared key table's Escape (interrupt.ESC_KEYCODE)


def _bound() -> bool:
    return any(str(b.get("key", "")).lower() == "escape" and b.get("non_consuming") for b in _hypr.query("binds"))


def run_monitor(monitor) -> None:
    """UserInputMonitor's thread on Hyprland, until stop_monitor."""
    monitor._hypr_stop = stop = threading.Event()
    events = _hypr.event_socket()
    try:
        _hypr.run(UNBIND)  # left over from a run that was killed
        _hypr.run(BIND)
        if not _bound():
            raise _hypr.HyprError("the Escape stop key did not bind")
        last = _hypr.cursor()
        monitor._ready.set()
        buffer = b""
        while not stop.is_set():
            if select.select([events], [], [], POLL_S)[0]:
                data = events.recv(65536)
                if not data:
                    raise _hypr.HyprError("Hyprland closed its event socket")
                *lines, buffer = (buffer + data).split(b"\n")
                now = time.monotonic()
                for line in lines:
                    if line.startswith(b"custom>>") and ESC_EVENT.encode() in line:
                        monitor.handle("key_down", ESC_KEYCODE, OWN.took_escape(now), now)
                    elif line.startswith(b"configreloaded") and not _bound():
                        _hypr.run(BIND)  # a config reload drops runtime binds
                        if not _bound():
                            raise _hypr.HyprError("the Escape stop key was lost in a config reload")
            here = _hypr.cursor()
            if here != last:
                last = here
                now = time.monotonic()
                monitor.handle("mouse_move", None, OWN.moved_to(*here, now), now)
    finally:
        events.close()
        try:
            _hypr.run(UNBIND)
        except _hypr.HyprError:
            pass


def stop_monitor(monitor) -> None:
    stop = getattr(monitor, "_hypr_stop", None)
    if stop is None:
        return
    stop.set()
    thread = monitor._thread
    if thread is not None and thread is not threading.current_thread():
        thread.join(timeout=3.0)


# ---------------------------------------------------------------- app in front
class HyprFrontApp:
    """focus.FrontApp: after a confirmation in the terminal, keys go back to
    the window that had focus before, not into the terminal."""

    def front_pid(self) -> int | None:
        try:
            return int(_hypr.query("activewindow")["pid"])
        except (_hypr.HyprError, KeyError, TypeError, ValueError):
            return None

    def activate(self, pid: int) -> bool:
        try:
            _hypr.run(f'dispatch hl.dsp.focus({{ window = "pid:{int(pid)}" }})')
        except _hypr.HyprError:
            return False
        return True

    def open_app(self, pid: int) -> bool:
        return False

    def bundle_id(self, pid: int) -> str | None:
        try:
            classes = [c.get("class") for c in _hypr.query("clients") if c.get("pid") == pid]
        except _hypr.HyprError:
            return None
        return next((c for c in classes if c), None)

    def app_name(self, pid: int) -> str | None:
        name = "".join(ch for ch in self.bundle_id(pid) or "" if ch.isprintable())[:60].strip()
        return name or None
