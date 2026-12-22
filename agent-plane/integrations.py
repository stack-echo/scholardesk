"""统一接入层（设计文档 §10.3）：所有外部工具调用必须穿过 IntegrationHub.invoke。

invoke 固定四件事：数据分级校验（§14，越限拒绝并记审计）→ 调真实工具
→ 写审计事件 → 上报成本事件。审计与成本因此免费获得，换工具只动 adapter。

降级：调用失败且注册表有 fallback → 自动转备用，审计事件记 degraded: a→b。
适配器：mcp（MCPClient 管 stdio 生命周期）/ cli（subprocess + 超时 + 返回码检查）。
"""

from __future__ import annotations

import asyncio
import http.client
import json
import os
import shlex
import shutil
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import urlencode, urlsplit

import yaml
from opentelemetry import trace

from mcp_client import MCPClient

DATA_LEVEL_ORDER = {"L0": 0, "L1": 1, "L2": 2}  # 设计文档 §14

DEFAULT_CLI_TIMEOUT_SEC = 300  # CLI 类默认 5 分钟（PDF 解析是分钟级活）


class DataLevelViolation(Exception):
    """任务数据级超过集成允许的 data_level_max——拒绝，判据②流量。"""


class IntegrationError(Exception):
    """适配器层失败（返回码非零 / 超时 / 违禁参数 / 结果级错误）。"""


def check_data_level(entry: dict[str, Any], required: str) -> None:
    """invoke 四件事之一：数据分级校验（§14）。未定级默认按 L1。"""
    allowed = entry.get("data_level_max", "L1")
    if DATA_LEVEL_ORDER[required] > DATA_LEVEL_ORDER[allowed]:
        raise DataLevelViolation(
            f"{entry['name']} allows {allowed}, task requires {required}"
        )


@dataclass
class InvokeResult:
    text: str
    integration: str  # 实际出活的集成（降级时是 fallback 的名）
    duration_ms: int
    degraded_from: str | None = None
    usage: tuple[int, int] | None = None  # (input_tokens, output_tokens)，LLM 集成才有


@dataclass
class CallResult:
    """适配器原始返回；usage 只有 LLM 类集成有。"""

    text: str
    usage: tuple[int, int] | None = None


def _summarize(args: dict[str, Any]) -> str:
    return ", ".join(str(v) for v in args.values())[:60]


# ---- 适配器 ----


class Integration:
    """适配器基类：持注册表条目，子类实现 start/close/call/health_check。"""

    def __init__(self, entry: dict[str, Any]) -> None:
        self.entry = entry
        self.name: str = entry["name"]

    async def start(self) -> None: ...

    async def close(self) -> None: ...

    async def health_check(self) -> bool:
        raise NotImplementedError

    async def call(self, tool: str, args: dict[str, Any]) -> CallResult:
        raise NotImplementedError


class MCPIntegration(Integration):
    """MCP 类：mcp_client 统一管 stdio 进程生命周期（崩溃重连、超时）。"""

    async def start(self) -> None:
        self._client = MCPClient(
            self.name, self.entry["command"], self.entry.get("env")
        )
        await self._client.start()

    async def close(self) -> None:
        await self._client.close()

    async def health_check(self) -> bool:
        try:
            await self._client.list_tools()
            return True
        except Exception:  # noqa: BLE001  探活语义就是"任何异常=不健康"
            return False

    async def call(self, tool: str, args: dict[str, Any]) -> CallResult:
        """协议层错误（MCPError）与结果级错误（isError=True）都归一成 raise。"""
        res = await self._client.call_tool(tool, args)
        text = res.content[0].text if res.content else ""
        # mcp SDK 2.x 字段名是 is_error（1.x 时代序列化别名 isError），两个都查
        if getattr(res, "is_error", getattr(res, "isError", False)):
            raise IntegrationError(f"{tool} returned error: {text[:200]}")
        return CallResult(text)


class CLIIntegration(Integration):
    """CLI 类：subprocess + 超时 + 返回码检查。

    command 是模板（如 "mineru parse {input} -p all -o {output}"），args 渲染。
    forbid_args（注册表声明）在渲染后逐 token 封死——mineru 的 --remote 出口
    就是这么被拦的（4.x 默认云端 mineru.net，L1 数据绝不允许出域）。
    """

    def render(self, args: dict[str, Any]) -> list[str]:
        argv = shlex.split(self.entry["command"].format(**args))
        forbidden = set(self.entry.get("forbid_args", []))
        bad = forbidden.intersection(argv)
        if bad:
            raise IntegrationError(
                f"{self.name}: forbidden args {sorted(bad)} blocked by registry"
            )
        return argv

    async def health_check(self) -> bool:
        binary = shlex.split(self.entry["command"])[0]
        return shutil.which(binary) is not None

    async def call(self, tool: str, args: dict[str, Any]) -> str:
        argv = self.render(args)
        timeout = float(self.entry.get("timeout_sec", DEFAULT_CLI_TIMEOUT_SEC))
        # 注册表 env 注入（如 paperbanana 的 OPENAI_* 供应商配置）；
        # 值支持 ${VAR} 引用 worker 环境变量——密钥不落 yaml（§8）
        env = dict(os.environ)
        for k, v in self.entry.get("env", {}).items():
            env[k] = os.path.expandvars(str(v))
        proc = await asyncio.create_subprocess_exec(
            *argv,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            env=env,
        )
        try:
            out, err = await asyncio.wait_for(proc.communicate(), timeout)
        except TimeoutError:
            proc.kill()
            await proc.wait()
            raise IntegrationError(
                f"{self.name} timed out after {timeout:.0f}s"
            ) from None
        if proc.returncode != 0:
            tail = err.decode(errors="replace")[-200:]
            raise IntegrationError(f"{self.name} exited {proc.returncode}: {tail}")
        return CallResult(out.decode(errors="replace"))


class APIIntegration(Integration):
    """API 类：OpenAI 兼容 chat 端点（deepseek 等）。

    注册表条目：base_url / model / api_key_env（密钥只走环境变量，§8）。
    tool 固定为 "chat"，args = {"messages": [...], "max_tokens": int?}。
    token 用量从响应里拿真的——这是 invoke 第四件事（成本事件）的数据源。
    """

    def _client(self) -> Any:
        key = os.environ.get(self.entry.get("api_key_env", ""), "")
        if not key:
            raise IntegrationError(
                f"{self.name}: env {self.entry.get('api_key_env')} not set"
            )
        from openai import OpenAI

        # 显式超时与有限重试：默认 600s×2 重试会让任务假死半小时（#28 冒烟教训）
        return OpenAI(
            api_key=key,
            base_url=self.entry["base_url"],
            timeout=float(self.entry.get("timeout_sec", 120)),
            max_retries=1,
        )

    async def health_check(self) -> bool:
        return bool(os.environ.get(self.entry.get("api_key_env", "")))

    async def call(self, tool: str, args: dict[str, Any]) -> CallResult:
        if tool != "chat":
            raise IntegrationError(f"{self.name}: unsupported tool {tool!r}")
        client = self._client()

        def _chat() -> Any:
            return client.chat.completions.create(
                model=self.entry["model"],
                messages=args["messages"],
                max_tokens=int(args.get("max_tokens", 2048)),
                temperature=float(args.get("temperature", 0.0)),
            )

        resp = await asyncio.to_thread(_chat)
        text = resp.choices[0].message.content or ""
        usage = None
        if resp.usage is not None:
            usage = (resp.usage.prompt_tokens, resp.usage.completion_tokens)
        return CallResult(text, usage)


class GoogleScholarIntegration(Integration):
    """SerpApi 的 Google Scholar 检索。密钥只在发请求时加入，不进入 Hub 参数。"""

    async def health_check(self) -> bool:
        return bool(os.environ.get(self.entry["api_key_env"], "").strip())

    async def call(self, tool: str, args: dict[str, Any]) -> CallResult:
        from citeverify import parse_google_scholar_items

        if tool != "search":
            raise IntegrationError(f"{self.name}: unsupported tool {tool!r}")
        key = os.environ.get(self.entry["api_key_env"], "").strip()
        if not key:
            raise IntegrationError(f"{self.name}: 缺少 {self.entry['api_key_env']}")
        # SerpApi 使用查询参数鉴权。避免 httpx 的 INFO 日志记录整个 URL，
        # 禁止重定向及自动重试，防止密钥转发或重复消耗搜索配额。
        endpoint = urlsplit(self.entry["base_url"])
        params = {"engine": "google_scholar", "q": args["q"], "num": 5, "as_vis": 1}

        def request() -> str:
            conn = http.client.HTTPSConnection(
                endpoint.netloc, timeout=float(self.entry.get("timeout_sec", 30))
            )
            try:
                query = urlencode({**params, "api_key": key})
                conn.request("GET", f"{endpoint.path}?{query}")
                resp = conn.getresponse()
                if resp.status != 200:
                    raise IntegrationError(f"{self.name}: HTTP {resp.status}")
                text = resp.read().decode("utf-8")
                if key in text:
                    raise IntegrationError(f"{self.name}: 响应包含密钥，已丢弃")
                return text
            except (http.client.HTTPException, OSError, UnicodeError) as exc:
                raise IntegrationError(f"{self.name}: {type(exc).__name__}") from None
            finally:
                conn.close()

        # HTTP 200 也可能是检索失败。在 Hub 记成功事件前检查业务状态，
        # 仅返回并缓存文献元数据，丢弃原始响应中的临时链接和账号信息。
        text = await asyncio.to_thread(request)
        try:
            items = parse_google_scholar_items(text)
        except (TypeError, ValueError, AttributeError):
            raise IntegrationError(f"{self.name}: 检索未成功或响应格式异常") from None
        return CallResult(json.dumps(items, ensure_ascii=False))


class HttpIntegration(Integration):
    """HTTP GET 类：公共文献数据库等只读 REST API（F6a，ADR-007）。

    注册表条目：base_url；tool 固定为 "get"，args = {"path": str, "params": dict?}。
    只支持 GET——只读数据源不需要写语义，收窄即安全边界。
    """

    async def health_check(self) -> bool:
        try:
            import httpx

            async with httpx.AsyncClient(
                base_url=self.entry["base_url"], timeout=10
            ) as client:
                resp = await client.get(self.entry.get("health_path", "/"))
                return resp.status_code < 500
        except Exception:  # noqa: BLE001  探活语义就是"任何异常=不健康"
            return False

    async def call(self, tool: str, args: dict[str, Any]) -> CallResult:
        if tool == "download":
            return await self._download(args)
        if tool != "get":
            raise IntegrationError(f"{self.name}: unsupported tool {tool!r}")
        import httpx

        # 间歇性连接失败是常态（试用实测：同进程第 9 次请求 ConnectError，
        # 独立进程 8/8 成功）——有限重试 + 退避，超过才抛给降级链。
        # 429 同样可重试（OpenAlex 限流实测多次），退避更长。
        last_exc: Exception | None = None
        params = {**self.entry.get("default_params", {}), **(args.get("params") or {})}
        for attempt in range(3):
            try:
                async with httpx.AsyncClient(
                    base_url=self.entry["base_url"],
                    timeout=float(self.entry.get("timeout_sec", 30)),
                    follow_redirects=True,
                    headers={
                        "User-Agent": self.entry.get("user_agent", "scholardesk/1.0")
                    },
                ) as client:
                    resp = await client.get(args["path"], params=params or None)
                    if resp.status_code == 404:
                        return CallResult("")  # 查无此条是正常业务语义，不是错误
                    if resp.status_code == 429:
                        last_exc = IntegrationError(f"{self.name}: HTTP 429")
                        await asyncio.sleep(3.0 * (attempt + 1))
                        continue
                    if resp.status_code >= 400:
                        raise IntegrationError(f"{self.name}: HTTP {resp.status_code}")
                    if not resp.text.strip():
                        raise IntegrationError(f"{self.name}: 响应内容为空")
                    return CallResult(resp.text)
            except httpx.TransportError as e:
                last_exc = e
                await asyncio.sleep(1.5 * (attempt + 1))
        raise IntegrationError(f"{self.name}: 重试 3 次仍失败: {last_exc}")

    async def _download(self, args: dict[str, Any]) -> CallResult:
        """二进制下载落盘（cite/expand 抓论文 PDF）。仍是只读 GET，只是返回体
        走文件而非内存。dest 由 worker 代码构造（workspace/papers/），不接受
        LLM 传入——收窄与 get 同理。"""
        import httpx

        dest = Path(args["dest"])
        dest.parent.mkdir(parents=True, exist_ok=True)
        last_exc: Exception | None = None
        for attempt in range(3):
            try:
                async with httpx.AsyncClient(
                    base_url=self.entry["base_url"],
                    timeout=float(self.entry.get("timeout_sec", 30)),
                    follow_redirects=True,
                    headers={
                        "User-Agent": self.entry.get("user_agent", "scholardesk/1.0")
                    },
                ) as client:
                    async with client.stream("GET", args["path"]) as resp:
                        if resp.status_code == 404:
                            return CallResult("")
                        if resp.status_code >= 400:
                            raise IntegrationError(
                                f"{self.name}: HTTP {resp.status_code}"
                            )
                        ctype = resp.headers.get("content-type", "")
                        content = await resp.aread()  # 论文 PDF 量级 MB，可入内存
                    await asyncio.to_thread(dest.write_bytes, content)
                    return CallResult(
                        json.dumps(
                            {
                                "dest": str(dest),
                                "bytes": len(content),
                                "content_type": ctype,
                            },
                            ensure_ascii=False,
                        )
                    )
            except (httpx.ConnectError, httpx.ConnectTimeout, httpx.ReadTimeout) as e:
                last_exc = e
                await asyncio.sleep(1.5 * (attempt + 1))
        raise IntegrationError(f"{self.name}: 重试 3 次仍失败: {last_exc}")


_KINDS: dict[str, type[Integration]] = {
    "mcp": MCPIntegration,
    "cli": CLIIntegration,
    "api": APIIntegration,
    "http": HttpIntegration,
    "serpapi": GoogleScholarIntegration,
}


def build_integration(entry: dict[str, Any]) -> Integration:
    cls = _KINDS.get(entry["kind"])
    if cls is None:
        raise IntegrationError(f"unsupported integration kind: {entry['kind']}")
    return cls(entry)


# ---- Hub：注册表驱动 + invoke 四件事 + 降级 ----


class IntegrationHub:
    """统一接入层入口。worker 持有唯一实例，懒启动、复用进程。"""

    def __init__(self, registry_path: Path) -> None:
        self._registry_path = registry_path
        self._integrations: dict[str, Integration] = {}

    def entry(self, name: str) -> dict[str, Any]:
        registry = yaml.safe_load(self._registry_path.read_text())
        for entry in registry["integrations"]:
            if entry["name"] == name:
                if entry.get("status") != "enabled":
                    raise IntegrationError(
                        f"integration {name} status={entry.get('status')}"
                    )
                return entry
        raise IntegrationError(f"integration {name} not in registry")

    async def get(self, name: str) -> Integration:
        if name not in self._integrations:
            integration = build_integration(self.entry(name))
            await integration.start()
            self._integrations[name] = integration
        return self._integrations[name]

    async def close(self) -> None:
        for integration in self._integrations.values():
            await integration.close()
        self._integrations.clear()

    async def invoke(
        self,
        name: str,
        tool: str,
        args: dict[str, Any],
        sink: Any,
        data_level: str = "L0",
    ) -> InvokeResult:
        """固定四件事：数据级校验 → 调用 → 审计事件 → 成本事件。

        sink 是 EventSink（worker.py），本层只依赖其 tool_call/token_usage 接口。
        """
        summary = f"{tool}({_summarize(args)})"
        # 1. 数据分级校验——拒绝也记审计（§14：拒绝即记，贡献判据②）
        entry = self.entry(name)
        try:
            check_data_level(entry, data_level)
        except DataLevelViolation as e:
            sink.tool_call(name, summary, 0, False, f"data_level denied: {e}")
            raise

        # 2-3. 调用 + 审计（含降级链）
        tracer = trace.get_tracer("worker")
        with tracer.start_as_current_span(f"invoke {name}") as span:
            span.set_attribute("integration", name)
            span.set_attribute("data_level", data_level)
            try:
                result = await self._call_once(name, tool, args)
            except Exception as e:
                fallback = entry.get("fallback")
                if not fallback:
                    span.set_attribute("error", True)
                    sink.tool_call(name, summary, 0, False, str(e)[:100])
                    raise
                # 降级：失败记一条，备用出活再记一条（degraded: a→b）
                sink.tool_call(
                    name, summary, 0, False, f"degrading to {fallback}: {str(e)[:80]}"
                )
                fb_entry = self.entry(fallback)
                check_data_level(fb_entry, data_level)  # fallback 同样过 §14
                result = await self._call_once(fallback, tool, args)
                result.degraded_from = name
                span.set_attribute("degraded", f"{name}->{fallback}")
                sink.tool_call(
                    fallback,
                    f"degraded: {name}->{fallback} {summary}",
                    result.duration_ms,
                    True,
                )
            else:
                sink.tool_call(name, summary, result.duration_ms, True)

        # 4. 成本事件：LLM 集成才有 token 用量；纯工具调用为 0，不发空事件
        # 模型名取注册表声明的真实 model id（deepseek-chat）而非集成名
        # （deepseek）——控制面定价表按 model id 匹配，否则静默按 0 计价
        # （W7 面板成本图表暴露的这个口径错位）
        if result.usage:
            model = self.entry(result.integration).get("model", result.integration)
            sink.token_usage(model, *result.usage)
        return result

    async def _call_once(
        self, name: str, tool: str, args: dict[str, Any]
    ) -> InvokeResult:
        integration = await self.get(name)
        t0 = time.monotonic()
        res = await integration.call(tool, args)
        return InvokeResult(
            res.text, name, int((time.monotonic() - t0) * 1000), usage=res.usage
        )
