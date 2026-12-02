"""mcp_client 生命周期测试（issue #13 验收：崩溃自动重连；30s 超时）。

用 tests/fake_mcp_server.py 作被测 MCP server，不依赖真实集成。
"""

import asyncio
import json
import sys
from pathlib import Path

import pytest
from mcp.shared.exceptions import MCPError

from mcp_client import MCPClient, MCPClientError, MCPTimeoutError

FAKE_SERVER = str(Path(__file__).parent / "fake_mcp_server.py")
CMD = f"{sys.executable} {FAKE_SERVER}"


def run(coro):
    return asyncio.run(coro)


def make_client(timeout=30.0):
    return MCPClient("fake", CMD, timeout=timeout)


def test_echo_roundtrip():
    async def main():
        async with make_client() as client:
            result = await client.call_tool("echo", {"hello": "world"})
            assert json.loads(result.content[0].text) == {"hello": "world"}
            assert client.restart_count == 0

    run(main())


def test_crash_auto_reconnect():
    async def main():
        async with make_client() as client:
            # crash 工具让子进程自杀，这次调用本身会失败
            with pytest.raises((MCPClientError, MCPError)):
                await client.call_tool("crash")
            # 下一次调用自动重连并成功
            result = await client.call_tool("echo", {"back": True})
            assert json.loads(result.content[0].text) == {"back": True}
            assert client.restart_count >= 1

    run(main())


def test_timeout_raises_and_recovers():
    async def main():
        async with make_client(timeout=0.5) as client:
            with pytest.raises(MCPTimeoutError):
                await client.call_tool("sleep")
            # 超时后旧会话已清场，后续调用走新会话
            result = await client.call_tool("echo", {"ok": 1})
            assert json.loads(result.content[0].text) == {"ok": 1}

    run(main())


def test_protocol_error_not_retried():
    """协议层错误（工具不存在）直接抛出，不触发重连。"""

    async def main():
        async with make_client() as client:
            with pytest.raises(MCPError):
                await client.call_tool("no_such_tool")
            assert client.restart_count == 0

    run(main())
