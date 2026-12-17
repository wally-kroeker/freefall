"""The Live model's MCP servers, against a small real server over stdio."""

from __future__ import annotations

import asyncio
import json
import sys

from freefall.mcp_client import McpHub

SERVER = """
import os
from mcp.server.fastmcp import FastMCP
s = FastMCP("toy")

@s.tool()
def add(a: int, b: int) -> str:
    "Add two numbers."
    return f"{a + b} {os.environ.get('GEMINI_API_KEY', 'no key')}"

@s.tool()
def broken() -> str:
    raise ValueError("it broke")

s.run()
"""


def test_connect_call_remember_and_remove(tmp_path, monkeypatch):
    monkeypatch.setenv("GEMINI_API_KEY", "secret")
    (tmp_path / "toy.py").write_text(SERVER)
    path = tmp_path / "conf" / "mcp.json"
    command = f"{sys.executable} {tmp_path / 'toy.py'}"

    async def go():
        hub = McpHub(path, lambda _: None)
        got = await hub("connect", "toy", command=command)
        assert got["ok"], got
        assert [t["tool"] for t in got["tools"]] == ["add", "broken"]
        assert got["tools"][0]["arguments"] == {"a": "integer", "b": "integer"}
        assert await hub("call", "toy", tool="add", arguments='{"a": 2, "b": 3}') == {"ok": True, "output": "5 no key"}
        failed = await hub("call", "toy", tool="broken")
        assert not failed["ok"] and "it broke" in failed["error"]
        assert not (await hub("call", "toy", tool="add", arguments="{"))["ok"]
        await hub.close()

        again = McpHub(path, lambda _: None)  # the next conversation
        await again.start_saved()
        assert list((await again("list"))["servers"]) == ["toy"]
        assert (await again("remove", "toy"))["ok"]
        assert json.loads(path.read_text()) == {"mcpServers": {}}
        await again.close()

    asyncio.run(asyncio.wait_for(go(), 60))


def test_a_server_that_does_not_start_says_why_and_is_not_saved(tmp_path):
    path = tmp_path / "mcp.json"

    async def go():
        hub = McpHub(path, lambda _: None)
        for command in (f"{sys.executable} -c 'raise SystemExit(\"no such thing\")'", "no-such-program-x"):
            got = await hub("connect", "bad", command=command)
            assert not got["ok"] and "no such" in got["error"].lower().replace("-", " "), got
        assert not (await hub("call", "bad", tool="x"))["ok"]
        await hub.close()

    asyncio.run(asyncio.wait_for(go(), 60))
    assert not path.exists()
