"""Hyprland displays (IPC) and screen capture (grim, wlr-screencopy)."""

from __future__ import annotations

import io
import shutil
import subprocess

from PIL import Image

from .. import _hypr
from ..types import DisplayGeometry
from .gate import downscale

GRIM_TIMEOUT_S = 5.0


def _geometry(m: dict) -> DisplayGeometry:
    """Hyprland's layout coordinates are logical: pixels divided by the
    monitor's scale, with width and height swapped on a rotated monitor."""
    scale = float(m.get("scale") or 1.0)
    w, h = float(m["width"]), float(m["height"])
    if int(m.get("transform", 0)) % 2:
        w, h = h, w
    return DisplayGeometry(
        display_id=int(m["id"]),
        x=float(m["x"]),
        y=float(m["y"]),
        width_pt=w / scale,
        height_pt=h / scale,
        scale=scale,
        is_main=bool(m.get("focused")),
    )


def list_displays() -> list[DisplayGeometry]:
    out = [_geometry(m) for m in _hypr.query("monitors") if not m.get("disabled") and m.get("dpmsStatus", True)]
    out.sort(key=lambda d: (not d.is_main, d.x, d.y))
    return out


cursor_position = _hypr.cursor


class GrimBackend:
    name = "grim"

    def __init__(self) -> None:
        path = shutil.which("grim")
        if path is None:
            raise RuntimeError("grim is not installed")
        self._grim = path
        self._names: dict[int, str] = {}

    def _output(self, display: DisplayGeometry) -> str:
        if display.display_id not in self._names:
            self._names = {int(m["id"]): str(m["name"]) for m in _hypr.query("monitors")}
        try:
            return self._names[display.display_id]
        except KeyError:
            raise RuntimeError(f"display {display.display_id} is gone") from None

    def grab(self, display: DisplayGeometry, max_edge: int) -> Image.Image:
        # -c draws the cursor in, so the model sees where it is. The picture
        # goes through a pipe and is never written to disk.
        argv = [self._grim, "-c", "-t", "ppm", "-o", self._output(display), "-"]
        done = subprocess.run(argv, capture_output=True, timeout=GRIM_TIMEOUT_S, check=False)
        if done.returncode != 0 or not done.stdout:
            raise RuntimeError(f"grim failed: {done.stderr.decode('utf-8', 'replace').strip()[:200]}")
        return downscale(Image.open(io.BytesIO(done.stdout)).convert("RGB"), max_edge)


make_backend = GrimBackend
