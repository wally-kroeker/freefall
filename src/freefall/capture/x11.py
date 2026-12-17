"""X11 monitors and pointer position. Capture itself is the mss backend."""

from __future__ import annotations

from .._x11 import Connection
from ..types import DisplayGeometry


def list_displays() -> list[DisplayGeometry]:
    import mss

    with mss.MSS() as sct:
        monitors = sct.monitors[1:]  # [0] is all of them together
    # A virtual screen may name no primary monitor: then the first one is it.
    main = next((n for n, m in enumerate(monitors, 1) if m.get("is_primary")), 1)
    out = [
        DisplayGeometry(
            display_id=n,
            x=float(m["left"]),
            y=float(m["top"]),
            width_pt=float(m["width"]),
            height_pt=float(m["height"]),
            scale=1.0,
            is_main=n == main,
        )
        for n, m in enumerate(monitors, 1)
    ]
    out.sort(key=lambda d: (not d.is_main, d.x, d.y))
    return out


def cursor_position() -> tuple[float, float]:
    with Connection() as c:
        return c.pointer()


def make_backend():
    from .backends import MSSBackend

    return MSSBackend()
