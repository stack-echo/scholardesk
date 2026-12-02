"""MCP stdio 客户端：子进程生命周期管理（启动/握手/崩溃重连/超时）。

设计要点（issue #13，技术设计 §10）：
- 每次调用硬上限 30s（集成调用统一超时，防挂死）
- 传输层崩溃（子进程退出/管道断裂）→ 杀旧进程、重启、重新握手，调用重试一次
- 协议层错误（MCPError，工具自身报错）不重连，直接抛出——那是工具的答案，不是故障
- 超时后旧会话状态不可信：重连清场，但调用不重试（慢工具重试还是超时）
"""

from __future__ import annotations

import asyncio
import logging
import shlex
from contextlib import AsyncExitStack
from typing import Any, Self

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client
from mcp.shared.exceptions import MCPError

logger = logging.getLogger(__name__)

DEFAULT_TIMEOUT = 30.0  # 技术设计 §10：集成调用统一 30s 上限


# mcp SDK 2.x 把传输层"连接关闭"也包装成 MCPError（code=-32000，见 jsonrpc_dispatcher.CONNECTION_CLOSED）。
# 与协议层错误（工具自身报错）只能靠 code 区分：-32000=传输故障重连重试，其余=工具的答案原样抛出。
_CONNECTION_CLOSED = -32000


class MCPClientError(Exception):
    """传输层故障（重连后仍失败）。"""


class MCPTimeoutError(MCPClientError):
    """调用超时。"""


class MCPClient:
    """单个 MCP server（stdio）的托管连接。"""

    def __init__(
        self,
        name: str,
        command: str,
        env: dict[str, str] | None = None,
        timeout: float = DEFAULT_TIMEOUT,
    ) -> None:
        self.name = name
        argv = shlex.split(command)
        self._params = StdioServerParameters(command=argv[0], args=argv[1:], env=env)
        self.timeout = timeout
        self._stack: AsyncExitStack | None = None
        self._session: ClientSession | None = None
        self._restart_count = 0

    @property
    def restart_count(self) -> int:
        """重连次数（观测用，判据②的稳定性证据）。"""
        return self._restart_count

    async def start(self) -> None:
        """启动子进程并完成 initialize 握手。"""
        await self._connect()

    async def _connect(self) -> None:
        stack = AsyncExitStack()
        read, write = await stack.enter_async_context(stdio_client(self._params))
        session = await stack.enter_async_context(ClientSession(read, write))
        await asyncio.wait_for(session.initialize(), timeout=self.timeout)
        self._stack = stack
        self._session = session
        logger.info("mcp server started: %s", self.name)

    async def close(self) -> None:
        """终止子进程并释放资源。"""
        if self._stack is not None:
            stack, self._stack, self._session = self._stack, None, None
            await stack.aclose()
            logger.info("mcp server stopped: %s", self.name)

    async def _reconnect(self) -> None:
        """崩溃恢复：杀旧进程 → 重启 → 重新握手。"""
        self._restart_count += 1
        logger.warning(
            "mcp reconnecting: %s (restart #%d)", self.name, self._restart_count
        )
        try:
            await self.close()
        except Exception:  # 旧栈可能已损坏，尽力清理
            logger.debug("cleanup of broken session failed", exc_info=True)
        await self._connect()

    async def call_tool(
        self, tool: str, arguments: dict[str, Any] | None = None
    ) -> Any:
        """调用工具。崩溃自动重连重试一次；超时抛 MCPTimeoutError。"""
        if self._session is None:
            raise MCPClientError(f"{self.name}: not started")
        try:
            return await self._call_once(tool, arguments)
        except MCPError as e:
            if e.code != _CONNECTION_CLOSED:
                raise  # 协议层错误是工具的答案，原样抛出
            logger.warning(
                "mcp connection closed: %s.%s, reconnecting", self.name, tool
            )
            return await self._retry_after_reconnect(tool, arguments)
        except TimeoutError as e:
            await self._reconnect()  # 超时会话状态不可信，清场
            raise MCPTimeoutError(
                f"{self.name}.{tool} timed out after {self.timeout}s"
            ) from e
        except Exception as e:  # noqa: BLE001 — 传输层崩溃形态不可枚举（管道断裂/进程退出/流关闭），一律重连重试
            logger.warning(
                "mcp call crashed: %s.%s (%r), reconnecting", self.name, tool, e
            )
            return await self._retry_after_reconnect(tool, arguments)

    async def _call_once(self, tool: str, arguments: dict[str, Any] | None) -> Any:
        return await asyncio.wait_for(
            self._session.call_tool(tool, arguments or {}),  # type: ignore[union-attr]
            timeout=self.timeout,
        )

    async def _retry_after_reconnect(
        self, tool: str, arguments: dict[str, Any] | None
    ) -> Any:
        try:
            await self._reconnect()
            return await self._call_once(tool, arguments)
        except MCPError as e:
            if e.code != _CONNECTION_CLOSED:
                raise
            raise MCPClientError(
                f"{self.name}.{tool} connection lost again after reconnect"
            ) from e
        except (
            Exception
        ) as e2:  # 重连后的失败统一收敛为 MCPClientError（抛出即不算 blind catch）
            raise MCPClientError(
                f"{self.name}.{tool} failed after reconnect: {e2!r}"
            ) from e2

    async def list_tools(self) -> Any:
        """枚举工具（W1 试用结论：工具集以 list_tools 为准）。"""
        if self._session is None:
            raise MCPClientError(f"{self.name}: not started")
        return await asyncio.wait_for(self._session.list_tools(), timeout=self.timeout)

    async def __aenter__(self) -> Self:
        await self.start()
        return self

    async def __aexit__(self, *exc_info: object) -> None:
        await self.close()
