"""Which Linux desktop this is, and the modules that drive it.

Hyprland has its own backend; every other supported desktop is X11. Other
Wayland desktops are refused in plain words: an X11 program sees only
XWayland's windows there, so it would look at and act on half a screen.
"""

from __future__ import annotations

import os


def desktop() -> str:
    if os.environ.get("HYPRLAND_INSTANCE_SIGNATURE"):
        return "hyprland"
    if os.environ.get("WAYLAND_DISPLAY") or os.environ.get("XDG_SESSION_TYPE", "").lower() == "wayland":
        raise RuntimeError("this Wayland desktop is not supported here: use an X11 session, or Hyprland")
    if os.environ.get("DISPLAY"):
        return "x11"
    raise RuntimeError("no graphical session (DISPLAY is not set)")


def act():
    """Backend, FrontApp, run_monitor and stop_monitor of this desktop."""
    if desktop() == "hyprland":
        from .act import hyprland as module
    else:
        from .act import x11 as module
    return module


def capture():
    """list_displays, cursor_position and make_backend of this desktop."""
    if desktop() == "hyprland":
        from .capture import hyprland as module
    else:
        from .capture import x11 as module
    return module
