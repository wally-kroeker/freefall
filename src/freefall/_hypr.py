"""Hyprland IPC over its own unix sockets (no subprocess, no dependency).

Linux support in the Python CLI is for Hyprland only. The desktop portals are
not used: Hyprland's portal has no RemoteDesktop interface, so it cannot post
input.
"""

from __future__ import annotations

import json
import os
import socket
from pathlib import Path
from typing import Any

TIMEOUT_S = 2.0


class HyprError(RuntimeError):
    pass


def socket_path(name: str) -> Path:
    sig = os.environ.get("HYPRLAND_INSTANCE_SIGNATURE")
    runtime = os.environ.get("XDG_RUNTIME_DIR")
    if not sig or not runtime:
        raise HyprError("not inside a Hyprland session (HYPRLAND_INSTANCE_SIGNATURE is not set)")
    return Path(runtime) / "hypr" / sig / name


def request(command: str) -> str:
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as s:
            s.settimeout(TIMEOUT_S)
            s.connect(str(socket_path(".socket.sock")))
            s.sendall(command.encode())
            chunks = []
            while chunk := s.recv(65536):
                chunks.append(chunk)
    except OSError as exc:
        raise HyprError(f"Hyprland did not answer: {exc}") from exc
    return b"".join(chunks).decode("utf-8", "replace")


def query(what: str) -> Any:
    raw = request(f"j/{what}")
    try:
        return json.loads(raw)
    except ValueError as exc:
        raise HyprError(f"unexpected answer to {what}: {raw[:80]!r}") from exc


def run(command: str) -> None:
    """A command that answers `ok`; anything else is an error."""
    answer = request(command).strip()
    if answer != "ok":
        raise HyprError(f"Hyprland refused {command.split(' ', 1)[0]}: {answer[:200]}")


def event_socket() -> socket.socket:
    s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    try:
        s.connect(str(socket_path(".socket2.sock")))
    except OSError as exc:
        s.close()
        raise HyprError(f"cannot listen to Hyprland events: {exc}") from exc
    return s


def cursor() -> tuple[float, float]:
    p = query("cursorpos")
    return float(p["x"]), float(p["y"])
