"""`freefall talk`: the client's end of a Live session, without sound or a real screen."""

from __future__ import annotations

import asyncio
from io import BytesIO

from PIL import Image

from brain_host import as_brain_host
from freefall.act.executor import Executor
from freefall.clock import SessionClock
from freefall.config import load_config
from freefall.safety import KillSwitch
from freefall.talk import Client, Speaker
from freefall.types import DisplayGeometry, Frame


class Recorder:
    name = "recorder"

    def __init__(self):
        self.events = []

    def post(self, ev):
        self.events.append(ev)


def frame(t: float = 0.0, w: int = 640, h: int = 400) -> Frame:
    buf = BytesIO()
    Image.new("RGB", (w, h), (200, 200, 200)).save(buf, "JPEG")
    return Frame(buf.getvalue(), w, h, t, display=DisplayGeometry(0, 0.0, 0.0, 1280.0, 800.0, 2.0))


def client(monkeypatch, tmp_path, *, answer: bool = True, live: bool = True):
    monkeypatch.chdir(tmp_path)
    as_brain_host(monkeypatch, "linux")
    cfg = load_config(None, {"provider": "fake:", "decider": "local"})
    lines: list[str] = []

    async def confirm(summary):
        lines.append(f"asked: {summary}")
        return answer

    ex = Executor(Recorder(), SessionClock(), KillSwitch(), live=live)
    c = Client(cfg, ex, live=live, confirm=confirm, out=lines.append)
    ex.clock = c.session.clock
    return c, lines


async def act(c: Client, lines, mode: str = "drive"):
    await c.session.create(
        {
            "modes": ["dry-run", mode],
            "mode": mode,
            "drive_consent": mode == "drive",
            "displays": [{"id": 0}],
            "platform": "linux",
        }
    )
    jobs = [asyncio.create_task(c.pump()), asyncio.create_task(c.act())]
    try:
        c.add_frame(frame())
        await asyncio.sleep(0.05)
        newer = asyncio.get_running_loop().call_later(0.1, lambda: c.add_frame(frame(c.session.clock.now())))
        async with asyncio.timeout(10):
            out = await c.session.live_act(lines)
        newer.cancel()
        return out
    finally:
        for j in jobs:
            j.cancel()
        await c.session.close()


def test_a_click_reaches_the_input_backend_in_screen_points(monkeypatch, tmp_path):
    c, lines = client(monkeypatch, tmp_path)
    out = asyncio.run(act(c, ["click 100 50"]))
    assert out[-1].endswith("(ok)"), (out, lines)
    down = [e for e in c.executor.backend.events if e.kind == "mouse_down"]
    assert [(e.x, e.y) for e in down] == [(201.0, 101.0)]


def test_text_is_typed_only_after_a_yes(monkeypatch, tmp_path):
    for answer in (True, False):
        c, lines = client(monkeypatch, tmp_path, answer=answer)
        out = asyncio.run(act(c, ['type "hello there"']))
        typed = [e for e in c.executor.backend.events if e.kind == "unicode"]
        assert any(line.startswith("asked: ") for line in lines)
        assert bool(typed) is answer, (out, lines)


def test_a_dry_run_client_refuses_a_drive_command(monkeypatch, tmp_path):
    c, _ = client(monkeypatch, tmp_path, live=False)
    c.add_frame(frame())
    error = asyncio.run(c._run({"cmd_id": "c_1", "line": "click 1 1", "frame_seq": 1, "mode": "drive"}))
    assert error == "this conversation is a dry run"


def test_the_voice_is_played_in_order_and_dropped_when_interrupted():
    s = Speaker()
    s.add(b"abcd")
    assert s.take(2) == b"ab"
    assert s.take(4) == b"cd\0\0"
    s.add(b"late")
    s.drop()
    assert s.take(2) == b"\0\0"


def test_a_closed_conversation_ends_the_command(monkeypatch, tmp_path):
    async def run():
        c, _ = client(monkeypatch, tmp_path)
        await c.session.emit("live.state", on=False, provider="x", error="no key")
        return c.ended.is_set(), c.why

    assert asyncio.run(run()) == (True, "no key")


def test_keys_never_go_to_its_own_terminal(monkeypatch, tmp_path):
    for line in ('type "hello there"', "press enter", 'type "word"'):
        c, lines = client(monkeypatch, tmp_path)
        c.own_front = lambda: True
        out = asyncio.run(act(c, [line]))
        assert c.executor.backend.events == []
        assert not any(text.startswith("asked: ") for text in lines)
        assert "own terminal" in out[-1], out


def test_failed_tool_calls_are_shown_once():
    from freefall.talk import show_failures

    trace = [
        {
            "tool": "act",
            "args": {"lines": ['click @"address bar"']},
            "result": {"ok": False, "error": "could not find it"},
        },
        {"tool": "act", "args": {"lines": ["wait 1"]}, "result": {"ok": True}},
        {"user": "hello"},
    ]
    lines: list[str] = []
    n = show_failures(trace, 0, lines.append)
    assert show_failures(trace, n, lines.append) == 3
    assert len(lines) == 1 and "could not find it" in lines[0]


def test_the_read_tool_is_offered_only_with_a_reader(monkeypatch, tmp_path):
    from freefall.live import LiveAgent, Resolver
    from freefall.live.fake import FakeLiveBackend

    async def run(reader):
        c, _ = client(monkeypatch, tmp_path)
        c.session.live_reader = reader
        c.session.ring.push(frame())
        backend = FakeLiveBackend()
        agent = LiveAgent(c.session, backend, Resolver(None, None, c.session.ring.newest), None)
        await agent.start()
        try:
            return backend.tools, await agent.tool_read("what is first?")
        finally:
            await agent.close()
            await c.session.close()

    async def reader(question, f):
        return f"{question} {f.width}"

    tools, result = asyncio.run(run(reader))
    assert "read" in tools and result == {"ok": True, "text": "what is first? 640"}
    tools, result = asyncio.run(run(None))
    assert "read" not in tools and result["ok"] is False


def test_the_sandbox_runs_commands_and_leaves_programs_open(monkeypatch, tmp_path):
    from freefall.talk import Runner

    monkeypatch.setenv("GEMINI_API_KEY", "secret")
    lines: list[str] = []
    run = Runner(lines.append, timeout=1.0)

    async def go():
        assert await run("echo hi; echo ${GEMINI_API_KEY:-none}") == {"ok": True, "output": "hi\nnone"}
        failed = await run("echo no >&2; exit 3")
        assert failed == {"ok": False, "error": "exit code 3", "output": "no"}
        assert (await run("sleep 5 &"))["ok"] is True  # at once, not after 5 s
        slow = await run("echo begun; sleep 30")
        assert slow["still_running"] is True and slow["output"] == "begun"
        (p,) = run.going
        run.stop()
        assert p.wait(5) != 0

    asyncio.run(asyncio.wait_for(go(), 10))
    assert lines[0].startswith("  [runs] echo hi")


def test_only_the_sandbox_offers_run_and_drops_the_limits(monkeypatch, tmp_path):
    from freefall.live import LiveAgent, Resolver
    from freefall.live.fake import FakeLiveBackend
    from freefall.talk import NOTES, sandbox_notes

    async def run(runner):
        c, _ = client(monkeypatch, tmp_path)
        c.session.live_runner = runner
        backend = FakeLiveBackend()
        agent = LiveAgent(c.session, backend, Resolver(None, None, c.session.ring.newest), None)
        await agent.start()
        try:
            return backend.tools, await agent.tool_run("ls")
        finally:
            await agent.close()
            await c.session.close()

    async def runner(command):
        return {"ok": True, "output": command}

    tools, result = asyncio.run(run(runner))
    assert "run" in tools and result == {"ok": True, "output": "ls"}
    tools, result = asyncio.run(run(None))
    assert "run" not in tools and result["ok"] is False
    assert "You cannot start programs" in NOTES and "type y in your terminal" in NOTES
    assert "You cannot start programs" not in sandbox_notes() and "type y in your terminal" not in sandbox_notes()


def test_a_slow_command_goes_on_when_the_user_speaks_and_reports_its_end():
    from freefall.talk import Runner

    notes: list[str] = []

    async def notify(text):
        notes.append(text)

    async def go():
        run = Runner(lambda _: None, timeout=5, notify=notify)
        call = asyncio.create_task(run("sleep 0.6; echo installed"))
        await asyncio.sleep(0.2)
        call.cancel()  # what talking over it does
        await asyncio.gather(call, return_exceptions=True)
        while not notes:
            await asyncio.sleep(0.05)

    asyncio.run(asyncio.wait_for(go(), 10))
    assert "finished" in notes[0] and "installed" in notes[0]
