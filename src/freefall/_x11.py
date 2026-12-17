"""The few Xlib, XTest and XInput2 calls Freefall needs (ctypes, no dependency).

Xlib connections are not shared between threads here: each user opens its own.
"""

from __future__ import annotations

import ctypes as C
import ctypes.util
from functools import lru_cache

c_window = C.c_ulong
c_atom = C.c_ulong


class XError(RuntimeError):
    pass


class XErrorEvent(C.Structure):
    _fields_ = [
        ("type", C.c_int),
        ("display", C.c_void_p),
        ("resourceid", C.c_ulong),
        ("serial", C.c_ulong),
        ("error_code", C.c_ubyte),
        ("request_code", C.c_ubyte),
        ("minor_code", C.c_ubyte),
    ]


class XGenericEventCookie(C.Structure):
    _fields_ = [
        ("type", C.c_int),
        ("serial", C.c_ulong),
        ("send_event", C.c_int),
        ("display", C.c_void_p),
        ("extension", C.c_int),
        ("evtype", C.c_int),
        ("cookie", C.c_uint),
        ("data", C.c_void_p),
    ]


class XClientMessageEvent(C.Structure):
    _fields_ = [
        ("type", C.c_int),
        ("serial", C.c_ulong),
        ("send_event", C.c_int),
        ("display", C.c_void_p),
        ("window", c_window),
        ("message_type", c_atom),
        ("format", C.c_int),
        ("data", C.c_long * 5),
    ]


class XEvent(C.Union):
    _fields_ = [
        ("type", C.c_int),
        ("xcookie", XGenericEventCookie),
        ("xclient", XClientMessageEvent),
        ("pad", C.c_long * 24),
    ]


class XIEventMask(C.Structure):
    _fields_ = [("deviceid", C.c_int), ("mask_len", C.c_int), ("mask", C.POINTER(C.c_ubyte))]


class XIRawEvent(C.Structure):
    """Its head; the valuators after `flags` are not read."""

    _fields_ = [
        ("type", C.c_int),
        ("serial", C.c_ulong),
        ("send_event", C.c_int),
        ("display", C.c_void_p),
        ("extension", C.c_int),
        ("evtype", C.c_int),
        ("time", C.c_ulong),
        ("deviceid", C.c_int),
        ("sourceid", C.c_int),
        ("detail", C.c_int),
        ("flags", C.c_int),
    ]


class XClassHint(C.Structure):
    _fields_ = [("res_name", C.c_void_p), ("res_class", C.c_void_p)]


ERROR_HANDLER = C.CFUNCTYPE(C.c_int, C.c_void_p, C.POINTER(XErrorEvent))
P = C.POINTER
_SIGNATURES = {
    "X11": {
        "XInitThreads": (C.c_int, []),
        "XOpenDisplay": (C.c_void_p, [C.c_char_p]),
        "XCloseDisplay": (C.c_int, [C.c_void_p]),
        "XDefaultRootWindow": (c_window, [C.c_void_p]),
        "XConnectionNumber": (C.c_int, [C.c_void_p]),
        "XSetErrorHandler": (C.c_void_p, [ERROR_HANDLER]),
        "XSync": (C.c_int, [C.c_void_p, C.c_int]),
        "XFlush": (C.c_int, [C.c_void_p]),
        "XPending": (C.c_int, [C.c_void_p]),
        "XNextEvent": (C.c_int, [C.c_void_p, P(XEvent)]),
        "XGetEventData": (C.c_int, [C.c_void_p, P(XGenericEventCookie)]),
        "XFreeEventData": (None, [C.c_void_p, P(XGenericEventCookie)]),
        "XQueryExtension": (C.c_int, [C.c_void_p, C.c_char_p, P(C.c_int), P(C.c_int), P(C.c_int)]),
        "XQueryPointer": (
            C.c_int,
            [
                C.c_void_p,
                c_window,
                P(c_window),
                P(c_window),
                P(C.c_int),
                P(C.c_int),
                P(C.c_int),
                P(C.c_int),
                P(C.c_uint),
            ],
        ),
        "XKeysymToKeycode": (C.c_ubyte, [C.c_void_p, C.c_ulong]),
        "XkbKeycodeToKeysym": (C.c_ulong, [C.c_void_p, C.c_uint, C.c_int, C.c_int]),
        "XInternAtom": (c_atom, [C.c_void_p, C.c_char_p, C.c_int]),
        "XGetWindowProperty": (
            C.c_int,
            [C.c_void_p, c_window, c_atom, C.c_long, C.c_long, C.c_int, c_atom]
            + [P(c_atom), P(C.c_int), P(C.c_ulong), P(C.c_ulong), P(C.c_void_p)],
        ),
        "XGetClassHint": (C.c_int, [C.c_void_p, c_window, P(XClassHint)]),
        "XSendEvent": (C.c_int, [C.c_void_p, c_window, C.c_int, C.c_long, P(XEvent)]),
        "XFree": (C.c_int, [C.c_void_p]),
    },
    "Xtst": {
        "XTestQueryExtension": (C.c_int, [C.c_void_p] + [P(C.c_int)] * 4),
        "XTestFakeKeyEvent": (C.c_int, [C.c_void_p, C.c_uint, C.c_int, C.c_ulong]),
        "XTestFakeButtonEvent": (C.c_int, [C.c_void_p, C.c_uint, C.c_int, C.c_ulong]),
        "XTestFakeMotionEvent": (C.c_int, [C.c_void_p, C.c_int, C.c_int, C.c_int, C.c_ulong]),
    },
    "Xi": {
        "XIQueryVersion": (C.c_int, [C.c_void_p, P(C.c_int), P(C.c_int)]),
        "XISelectEvents": (C.c_int, [C.c_void_p, c_window, P(XIEventMask), C.c_int]),
    },
}

# Xlib's own handler ends the whole process on any error, such as a window
# that closed while it was being read.
_last_error = [0]


@ERROR_HANDLER
def _on_error(_display, event):
    _last_error[0] = event.contents.error_code
    return 0


@lru_cache(maxsize=None)
def lib(name: str) -> C.CDLL:
    path = ctypes.util.find_library(name) or {"X11": "libX11.so.6", "Xtst": "libXtst.so.6", "Xi": "libXi.so.6"}[name]
    try:
        so = C.CDLL(path)
    except OSError as exc:
        raise XError(f"{path} is missing ({exc})") from exc
    for fn, (res, args) in _SIGNATURES[name].items():
        f = getattr(so, fn)
        f.restype, f.argtypes = res, args
    if name == "X11":
        so.XInitThreads()
        so.XSetErrorHandler(_on_error)
    return so


class Connection:
    def __init__(self) -> None:
        self.x = lib("X11")
        self.d = self.x.XOpenDisplay(None)
        if not self.d:
            raise XError("cannot open the X display (is DISPLAY right, and may this user use it?)")
        self.root = self.x.XDefaultRootWindow(self.d)

    def close(self) -> None:
        if self.d:
            self.x.XCloseDisplay(self.d)
            self.d = None

    def __enter__(self) -> "Connection":
        return self

    def __exit__(self, *_exc) -> None:
        self.close()

    def pointer(self) -> tuple[float, float]:
        w, i, x, y, m = c_window(), C.c_int(), C.c_int(), C.c_int(), C.c_uint()
        self.x.XQueryPointer(
            self.d, self.root, C.byref(w), C.byref(w), C.byref(x), C.byref(y), C.byref(i), C.byref(i), C.byref(m)
        )
        return float(x.value), float(y.value)

    def window_at_pointer(self, windows: list[int]) -> int | None:
        """The one of `windows` the pointer is in, None if it is in none."""
        at = self.root
        root, child, i, m = c_window(), c_window(), C.c_int(), C.c_uint()
        while at:
            if at in windows:
                return at
            child.value = 0
            same_screen = self.x.XQueryPointer(
                self.d, at, C.byref(root), C.byref(child), *[C.byref(i)] * 4, C.byref(m)
            )  # fmt: skip
            at = child.value if same_screen else 0
        return None

    def atom(self, name: str) -> int:
        return self.x.XInternAtom(self.d, name.encode(), 0)

    def longs(self, window: int, name: str) -> list[int]:
        """A 32-bit property (windows, cardinals); [] when there is none."""
        kind, fmt, n, left, data = c_atom(), C.c_int(), C.c_ulong(), C.c_ulong(), C.c_void_p()
        bad = self.x.XGetWindowProperty(
            self.d, window, self.atom(name), 0, 4096, 0, 0,
            C.byref(kind), C.byref(fmt), C.byref(n), C.byref(left), C.byref(data),
        )  # fmt: skip
        if bad or not data.value:
            return []
        try:
            return list(C.cast(data, P(C.c_ulong))[: n.value]) if fmt.value == 32 else []
        finally:
            self.x.XFree(data)

    def window_class(self, window: int) -> str | None:
        hint = XClassHint()
        if not self.x.XGetClassHint(self.d, window, C.byref(hint)):
            return None
        out = C.string_at(hint.res_class).decode("utf-8", "replace") if hint.res_class else None
        for p in (hint.res_name, hint.res_class):
            if p:
                self.x.XFree(p)
        return out or None
