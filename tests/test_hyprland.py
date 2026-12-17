"""Hyprland backend with a fake compositor and fake devices: nothing here
touches a real desktop, /dev/uinput or a real Hyprland socket."""

from __future__ import annotations

import asyncio
import json
import socket
import threading
import time
from types import SimpleNamespace

import pytest

from freefall import _hypr
from freefall.act import hyprland as hy
from freefall.act import interrupt, own
from freefall.act.events import HeldState, OSEvent, plan_events
from freefall.act.executor import Executor
from freefall.act.keys import KEY_CODES
from freefall.act.mapping import Mapping
from freefall.capture import hyprland as cap
from freefall.clock import SessionClock
from freefall.commands import parse_line
from freefall.safety.killswitch import KillSwitch
from freefall.types import DisplayGeometry, Frame

MONITORS = [
    {
        "id": 1,
        "name": "DP-1",
        "width": 3440,
        "height": 1440,
        "x": 0,
        "y": 1440,
        "scale": 1,
        "transform": 0,
        "focused": True,
    },
    {
        "id": 0,
        "name": "DP-2",
        "width": 2560,
        "height": 1440,
        "x": 440,
        "y": 0,
        "scale": 1,
        "transform": 0,
        "focused": False,
    },
]


class FakeHyprland:
    """Both Hyprland sockets, enough of them for the monitor."""

    def __init__(self, root, binds_work=True):
        self.cursor, self.bound, self.binds_work = [100, 100], False, binds_work
        self.requests: list[str] = []
        self.clients: list[socket.socket] = []
        d = root / "hypr" / "sig"
        d.mkdir(parents=True)
        self.servers = []
        for name, serve in ((".socket.sock", self._answer), (".socket2.sock", self.clients.append)):
            s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            s.bind(str(d / name))
            s.listen(16)
            self.servers.append(s)
            threading.Thread(target=self._accept, args=(s, serve), daemon=True).start()

    def _accept(self, server, serve):
        while True:
            try:
                conn, _ = server.accept()
            except OSError:
                return
            serve(conn)

    def _answer(self, conn):
        with conn:
            req = conn.recv(65536).decode()
            self.requests.append(req)
            out = "ok"
            if req == "j/cursorpos":
                out = json.dumps({"x": self.cursor[0], "y": self.cursor[1]})
            elif req == "j/monitors":
                out = json.dumps(MONITORS)
            elif req == "j/binds":
                out = json.dumps([{"key": "escape", "non_consuming": True}] if self.bound else [])
            elif req == hy.BIND:
                self.bound = self.binds_work
            elif req == hy.UNBIND:
                self.bound = False
            conn.sendall(out.encode())

    def event(self, line: str):
        for c in self.clients:
            c.sendall(line.encode() + b"\n")

    def close(self):
        for s in [*self.servers, *self.clients]:
            s.close()


@pytest.fixture
def desktop(monkeypatch, tmp_path_factory):
    # Short path: unix socket names are limited to about 100 bytes.
    import tempfile
    from pathlib import Path

    with tempfile.TemporaryDirectory(prefix="ffh") as d:
        monkeypatch.setenv("XDG_RUNTIME_DIR", d)
        monkeypatch.setenv("HYPRLAND_INSTANCE_SIGNATURE", "sig")
        monkeypatch.setattr(hy, "OWN", own.Own())
        monkeypatch.setattr(interrupt, "sys", SimpleNamespace(platform="linux"))
        fake = FakeHyprland(Path(d))
        yield fake
        fake.close()


def until(check, timeout=2.0):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if check():
            return True
        time.sleep(0.01)
    return False


@pytest.fixture
def monitor(desktop):
    seen: list = []
    m = interrupt.UserInputMonitor(KillSwitch(), on_user_input=lambda kind, code, at: seen.append(kind)).start()
    m.seen = seen
    assert m.error is None and until(lambda: desktop.clients)
    yield m
    m.stop()


# ------------------------------------------------------------- stop and takeover
def test_escape_twice_stops_and_the_bind_is_removed_after(desktop, monitor):
    assert desktop.bound
    desktop.event(f"custom>>{hy.ESC_EVENT}")
    desktop.event(f"custom>>{hy.ESC_EVENT}")
    assert until(lambda: monitor.killswitch.stopped)
    monitor.stop()
    assert not desktop.bound


def test_the_agents_own_escapes_never_stop_it_but_the_users_still_do(desktop, monitor):
    for _ in range(2):
        hy.OWN.press("escape")
        desktop.event(f"custom>>{hy.ESC_EVENT}")
        time.sleep(0.05)
    time.sleep(0.15)
    assert not monitor.killswitch.stopped and monitor.seen == []
    desktop.event(f"custom>>{hy.ESC_EVENT}")
    desktop.event(f"custom>>{hy.ESC_EVENT}")
    assert until(lambda: monitor.killswitch.stopped)


def test_a_moved_mouse_is_a_takeover_and_the_agents_move_is_not(desktop, monitor):
    hy.OWN.move(500, 500)
    desktop.cursor = [500, 500]
    time.sleep(0.2)
    assert monitor.seen == []
    desktop.cursor = [700, 300]
    assert until(lambda: monitor.seen == ["mouse_move"])


def test_a_bind_that_did_not_take_is_an_error(desktop):
    desktop.binds_work = False
    m = interrupt.UserInputMonitor(KillSwitch()).start()
    assert "did not bind" in m.error


def test_a_lost_compositor_stops_the_agent(desktop, monitor):
    for c in desktop.clients:
        c.shutdown(socket.SHUT_RDWR)
    assert until(lambda: monitor.killswitch.stopped)


def test_a_config_reload_binds_the_stop_key_again(desktop, monitor):
    desktop.bound = False
    desktop.event("configreloaded>>")
    assert until(lambda: desktop.bound)
    assert not monitor.killswitch.stopped


def test_outside_hyprland_is_a_clear_error(monkeypatch):
    monkeypatch.delenv("HYPRLAND_INSTANCE_SIGNATURE", raising=False)
    with pytest.raises(_hypr.HyprError, match="not inside a Hyprland session"):
        _hypr.cursor()


# ------------------------------------------------------------------------ input
class FakeDevice:
    def __init__(self, log):
        self.log = log

    def emit(self, kind, code, value):
        self.log.append((kind, code, value))


@pytest.fixture
def backend(desktop, monkeypatch):
    monkeypatch.setattr(hy, "KEY_GAP_S", 0)
    b = hy.HyprlandBackend.__new__(hy.HyprlandBackend)
    b.log = []
    b._keyboard = b._mouse = FakeDevice(b.log)
    return b


DISPLAY = DisplayGeometry(1, 0, 1440, 3440, 1440, 1.0)
FRAME = Frame(b"", 1280, 536, 0.0, display=DISPLAY)


def post(backend, line, live=True):
    ex = Executor(backend, SessionClock(), KillSwitch(), live=live)
    cmd = parse_line(line)
    return asyncio.run(ex.execute(cmd, FRAME))


def test_click_moves_in_layout_coordinates_then_presses(desktop, backend):
    assert post(backend, "click 640 268").error is None
    x, y = Mapping.for_frame(FRAME).to_global(640, 268)
    assert y > 1440, "the second monitor's offset is kept"
    assert f"dispatch hl.dsp.cursor.move({{ x = {round(x)}, y = {round(y)} }})" in desktop.requests
    assert backend.log == [(hy.EV_KEY, 0x110, 1), (hy.EV_KEY, 0x110, 0)]


def test_scroll_down_is_wheel_down(backend):
    assert post(backend, "scroll 640 268 0 80").error is None
    assert backend.log == [(hy.EV_REL, hy.REL_WHEEL, -1)] * 2


def test_typing_uses_us_keys_and_shift(backend):
    assert post(backend, 'type "aB!"').error is None
    s = hy.KEYS["shift"]
    assert [c[1:] for c in backend.log] == [
        (30, 1), (30, 0),
        (s, 1), (48, 1), (48, 0), (s, 0),
        (s, 1), (2, 1), (2, 0), (s, 0),
    ]  # fmt: skip


@pytest.mark.parametrize(
    "line, why",
    [
        ("press super+m", "Super key"),
        ("press cmd+c", "Super key"),
        ("hold cmd", "Super key"),
        ('type "ok é"', "US-ASCII"),
    ],
)
def test_refused_lines_post_nothing(backend, line, why):
    res = post(backend, line)
    assert why in res.error and not res.injected
    assert backend.log == []


def test_every_printable_ascii_character_and_shared_key_is_covered():
    assert all(hy.char_key(chr(c)) for c in range(32, 127))
    assert set(KEY_CODES) - set(hy.KEYS) == {"fn", "cmd", "rightcmd"}
    codes = [hy.char_key(chr(c)) for c in range(32, 127)]
    assert len(set(codes)) == len(codes), "no two characters share a key and shift"


def test_letting_go_works_for_every_key_that_can_be_held(backend):
    held = HeldState()
    for ev in plan_events(parse_line("hold shift"), None, held):
        backend.post(ev)
    backend.post(OSEvent("key_up", key="shift"))
    assert backend.log == [(hy.EV_KEY, 42, 1), (hy.EV_KEY, 42, 0)]


# ---------------------------------------------------------------------- capture
def test_displays_focused_first_scaled_and_rotated(desktop):
    assert [d.display_id for d in cap.list_displays()] == [1, 0]
    g = cap._geometry({**MONITORS[0], "scale": 2, "transform": 1})
    assert (g.width_pt, g.height_pt, g.scale) == (720, 1720, 2)


def test_grim_grabs_the_named_output_through_a_pipe(desktop, monkeypatch):
    monkeypatch.setattr(cap.shutil, "which", lambda _n: "/usr/bin/grim")
    calls = []

    def run(argv, **_kw):
        calls.append(argv)
        return SimpleNamespace(returncode=0, stdout=b"P6 4 2 255\n" + bytes(24), stderr=b"")

    monkeypatch.setattr(cap.subprocess, "run", run)
    img = cap.GrimBackend().grab(DISPLAY, 1280)
    assert img.size == (4, 2)
    assert calls[0][calls[0].index("-o") + 1] == "DP-1" and calls[0][-1] == "-"
