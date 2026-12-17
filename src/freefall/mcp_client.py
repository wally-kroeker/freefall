"""MCP servers for the Live model (`freefall talk --sandbox`).

The model connects a server by its command line (or URL) and calls its tools.
Servers that worked are remembered in `mcp.json`, in the usual `mcpServers`
format, and started again with the next conversation. Each server lives in one
task of its own: the MCP library wants a connection opened and closed there.
"""

from __future__ import annotations

import asyncio
import json
import os
import shlex
import tempfile
from pathlib import Path

from .types import ToolSpec

CONNECT_S = 120  # the first start of a uvx or npx server downloads it
CALL_S = 180
TEXT_CAP = 6000

MCP_TOOL = ToolSpec(
    "mcp",
    "Use MCP servers. op connect: start and remember a server (name, command such as 'uvx some-server' or an http URL), "
    "returns its tools. op list: connected servers and their tools with arguments. op call: run a tool "
    "(name = server, tool, arguments as a JSON object in a string). op remove: disconnect and forget a server.",
    {
        "type": "object",
        "properties": {
            "op": {"type": "string", "enum": ["connect", "list", "call", "remove"]},
            "name": {"type": "string", "description": "The server's short name, e.g. blender"},
            "command": {"type": "string", "description": "For connect: command line or URL"},
            "tool": {"type": "string", "description": "For call: the tool's name"},
            "arguments": {"type": "string", "description": 'For call: JSON object, e.g. {"path": "/tmp"}'},
        },
        "required": ["op"],
    },
)


def _why(exc: BaseException) -> str:
    while isinstance(exc, BaseExceptionGroup):
        exc = exc.exceptions[0]
    return f"{type(exc).__name__}: {exc}"[:300]


class _Server:
    def __init__(self, entry: dict):
        self.entry = entry
        self.session = None
        self.tools: list = []
        self.error = ""
        self.ready = asyncio.Event()
        self.leave = asyncio.Event()
        self.task = asyncio.create_task(self._live())

    async def _live(self) -> None:
        from mcp import ClientSession, StdioServerParameters
        from mcp.client.stdio import stdio_client
        from mcp.client.streamable_http import streamablehttp_client

        with tempfile.TemporaryFile("w+") as log:
            try:
                if url := self.entry.get("url"):
                    link = streamablehttp_client(url)
                else:
                    env = {k: v for k, v in os.environ.items() if not k.endswith("_API_KEY")}
                    env.update(self.entry.get("env") or {})
                    link = stdio_client(
                        StdioServerParameters(
                            command=self.entry["command"], args=list(self.entry.get("args") or []), env=env
                        ),
                        errlog=log,
                    )
                async with link as streams, ClientSession(streams[0], streams[1]) as session:
                    await session.initialize()
                    self.tools = (await session.list_tools()).tools
                    self.session = session
                    self.ready.set()
                    await self.leave.wait()
            except Exception as exc:
                log.seek(0)
                self.error = f"{_why(exc)} {log.read()[-600:].strip()}".strip()
            finally:
                self.session = None
                self.ready.set()

    async def close(self) -> None:
        self.leave.set()
        _, late = await asyncio.wait([self.task], timeout=5)
        for t in late:
            t.cancel()
        await asyncio.gather(self.task, return_exceptions=True)


class McpHub:
    def __init__(self, path: Path, out=print):
        self.path = path
        self.out = out
        self.servers: dict[str, _Server] = {}

    def saved(self) -> dict[str, dict]:
        try:
            found = json.loads(self.path.read_text())["mcpServers"]
            return {k: v for k, v in found.items() if isinstance(v, dict)}
        except (OSError, ValueError, KeyError, AttributeError):
            return {}

    def _save(self, servers: dict[str, dict]) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.touch(mode=0o600)
        self.path.write_text(json.dumps({"mcpServers": servers}, indent=2) + "\n")

    async def start_saved(self) -> None:
        await asyncio.gather(*(self._open(name, entry) for name, entry in self.saved().items()))

    async def _open(self, name: str, entry: dict) -> str:
        """Connect; returns what went wrong, or nothing."""
        if old := self.servers.pop(name, None):
            await old.close()
        server = self.servers[name] = _Server(entry)
        try:
            async with asyncio.timeout(CONNECT_S):
                await server.ready.wait()
        except TimeoutError:
            server.error = f"no answer after {CONNECT_S} s"
        if server.error:
            self.servers.pop(name, None)
            await server.close()
            self.out(f"  [mcp] {name}: {server.error}"[:400])
            return server.error
        self.out(f"  [mcp] {name} connected, {len(server.tools)} tools")
        return ""

    @staticmethod
    def _describe(server: _Server) -> list[dict]:
        return [
            {
                "tool": t.name,
                "does": " ".join((t.description or "").split())[:200],
                "arguments": {
                    k: v.get("type", "any") for k, v in ((t.inputSchema or {}).get("properties") or {}).items()
                },
                "required": (t.inputSchema or {}).get("required") or [],
            }
            for t in server.tools
        ]

    async def __call__(
        self, op: str = "list", name: str = "", command: str = "", tool: str = "", arguments: str | dict = ""
    ) -> dict:
        if op == "list":
            return {"ok": True, "servers": {n: self._describe(s) for n, s in self.servers.items()}}
        if not name:
            return {"ok": False, "error": "name is missing"}
        if op == "connect":
            return await self._connect(name, command)
        if op == "remove":
            if server := self.servers.pop(name, None):
                await server.close()
            kept = self.saved()
            known = kept.pop(name, None) is not None or server is not None
            self._save(kept)
            return {"ok": known} if known else {"ok": False, "error": f"no server {name!r}"}
        if op == "call":
            return await self._call(name, tool, arguments)
        return {"ok": False, "error": f"unknown op {op!r}"}

    async def _connect(self, name: str, command: str) -> dict:
        if command.startswith(("http://", "https://")):
            entry: dict = {"url": command}
        elif command.strip():
            try:
                words = shlex.split(command)
            except ValueError as exc:
                return {"ok": False, "error": f"bad command: {exc}"}
            entry = {"command": words[0], "args": words[1:]}
        elif name in self.saved():
            entry = self.saved()[name]
        else:
            return {"ok": False, "error": "command is missing"}
        if error := await self._open(name, entry):
            return {"ok": False, "error": error}
        self._save({**self.saved(), name: entry})
        return {"ok": True, "tools": self._describe(self.servers[name])}

    async def _call(self, name: str, tool: str, arguments: str | dict) -> dict:
        server = self.servers.get(name)
        if server is None or server.session is None:
            return {"ok": False, "error": f"{name!r} is not connected; connected: {', '.join(self.servers) or 'none'}"}
        try:
            args = json.loads(arguments or "{}") if isinstance(arguments, str) else arguments
        except ValueError as exc:
            return {"ok": False, "error": f"arguments is not JSON: {exc}"}
        if not isinstance(args, dict):
            return {"ok": False, "error": "arguments must be a JSON object"}
        self.out(f"  [mcp] {name}.{tool} {json.dumps(args)[:200]}")
        try:
            async with asyncio.timeout(CALL_S):
                res = await server.session.call_tool(tool, args)
        except TimeoutError:
            return {"ok": False, "error": f"no answer after {CALL_S} s"}
        except Exception as exc:
            return {"ok": False, "error": _why(exc)}
        parts = [c.text if c.type == "text" else f"({c.type}, look at the screen instead)" for c in res.content]
        text = "\n".join(parts)[:TEXT_CAP]
        return {"ok": False, "error": text or "failed"} if res.isError else {"ok": True, "output": text}

    async def close(self) -> None:
        servers, self.servers = list(self.servers.values()), {}
        await asyncio.gather(*(s.close() for s in servers))
