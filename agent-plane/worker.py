"""agent 面 worker：消费 Redis Stream 任务 → 执行场景 → 事件上报控制面。

链路（F1 端到端，issue #14）：
  gateway POST /api/v1/tasks → scheduler 入 Stream → 本 worker 消费
  → 统一接入层（注册表 + 数据分级校验）→ mcp_client 调真实工具
  → EventService.PushEvents 上报（审计落库在控制面）→ ACK

纪律：
- 集成命令/地址一律读 integrations.yaml（设计文档 §10.2，不许硬编码）
- 调用前数据分级校验（§14）：task 声明的数据级不得超集成的 data_level_max
- ACK 在事件上报之后：崩溃重投是幂等的（papers 表 arxiv_id 唯一）
"""

from __future__ import annotations

import asyncio
import base64
import json
import logging
import os
import re
import tempfile
import time
import uuid
from pathlib import Path
from typing import Any

import grpc
import jwt
import redis.asyncio as aioredis
from opentelemetry import trace
from rw.v1 import event_pb2, event_pb2_grpc, task_pb2

# 统一接入层（§10.3）：注册表/数据级校验/调用/审计/成本都在 integrations.py
from integrations import (  # noqa: F401  (check_data_level/DataLevelViolation 供测试复用)
    DataLevelViolation,
    IntegrationHub,
    check_data_level,
)
from telemetry import init_tracer, is_valid_trace_id, new_trace_id, remote_parent_ctx

logger = logging.getLogger("worker")

STREAM = "rw:stream:tasks"  # 技术设计 §6.2 冻结
GROUP = "agents"
CONSUMER = "agent-plane-1"

REGISTRY_PATH = Path(__file__).resolve().parent.parent / "integrations.yaml"

# arxiv-mcp 默认存储目录（可用环境变量覆盖）；下载的论文以 {id}.md 存放于此
ARXIV_MCP_STORAGE = Path(
    os.environ.get("ARXIV_MCP_STORAGE", Path.home() / ".arxiv-mcp-server" / "papers")
)

# F2 解析产物的落盘目录（仓库 workspace/papers/，gitignore）
WORKSPACE_PAPERS = Path(__file__).resolve().parent.parent / "workspace" / "papers"


def make_agent_token(secret: str) -> str:
    """agent 角色 JWT（§10：EventService 唯一合法身份）。"""
    now = int(time.time())
    return jwt.encode(
        {"role": "agent", "sub": "agent-plane", "iat": now, "exp": now + 24 * 3600},
        secret,
        algorithm="HS256",
    )


def _event_id() -> str:
    return f"{int(time.time())}-{uuid.uuid4().hex[:12]}"


class EventSink:
    """收集任务期间的事件，结束时经 PushEvents 一次性上报。"""

    def __init__(self, task_id: str, trace_id: str) -> None:
        self.task_id = task_id
        self.trace_id = trace_id
        self.events: list[event_pb2.Event] = []

    def _add(self, payload_field: str, payload: Any) -> None:
        ev = event_pb2.Event(
            event_id=_event_id(),
            task_id=self.task_id,
            trace_id=self.trace_id,
            at=int(time.time()),
        )
        getattr(ev, payload_field).CopyFrom(payload)
        self.events.append(ev)

    def tool_call(
        self, tool: str, summary: str, duration_ms: int, ok: bool, error: str = ""
    ) -> None:
        self._add(
            "tool_call",
            event_pb2.ToolCallEvent(
                tool_name=tool,
                input_summary=summary[:200],
                duration_ms=duration_ms,
                success=ok,
                error=error,
            ),
        )

    def progress(self, message: str, percent: int = 0) -> None:
        self._add(
            "progress", event_pb2.ProgressEvent(message=message[:200], percent=percent)
        )

    def lifecycle(self, state: str, detail: str, result_json: str = "") -> None:
        self._add(
            "lifecycle",
            event_pb2.TaskLifecycleEvent(
                state=state, detail=detail[:200], result_json=result_json
            ),
        )

    def token_usage(self, model: str, tokens_in: int, tokens_out: int) -> None:
        """invoke 四件事之成本事件：LLM 集成的 token 用量（驱动控制面台账结算）。"""
        self._add(
            "token_usage",
            event_pb2.TokenUsageEvent(
                model=model, input_tokens=tokens_in, output_tokens=tokens_out
            ),
        )

    async def flush(self, stub: event_pb2_grpc.EventServiceStub, token: str) -> int:
        """PushEvents 客户端流上报，返回服务端确认数。"""
        if not self.events:
            return 0
        resp = await stub.PushEvents(
            iter(self.events), metadata=[("authorization", f"Bearer {token}")]
        )
        self.events.clear()
        return resp.received


# ---- F1 场景：文献检索与入库 ----

_ARXIV_ID_RE = re.compile(r"\b(\d{4}\.\d{4,5})(v\d+)?\b")


def parse_search_result(text: str) -> list[dict[str, str]]:
    """从 search_papers 返回中抽取候选。

    arxiv-mcp 真实格式：{"papers": [{"id", "title", "authors": [...]}]}；
    兼容顶层 list；都失败退回 arXiv ID 正则（宁缺毋假）。
    """

    def norm(p: dict[str, Any]) -> dict[str, str]:
        authors = p.get("authors", "")
        if isinstance(authors, list):
            authors = ", ".join(str(a) for a in authors)
        return {
            "arxiv_id": str(p.get("id") or p.get("arxiv_id")),
            "title": str(p.get("title", "")),
            "authors": str(authors),
        }

    try:
        data = json.loads(text)
        if isinstance(data, dict) and isinstance(data.get("papers"), list):
            return [norm(p) for p in data["papers"]]
        if isinstance(data, list):
            return [norm(p) for p in data]
    except (json.JSONDecodeError, TypeError):
        pass
    # 自由文本：至少把 arXiv ID 抠出来（标题缺失时留空，宁缺毋假）
    seen: dict[str, dict[str, str]] = {}
    for m in _ARXIV_ID_RE.finditer(text):
        seen.setdefault(
            m.group(1), {"arxiv_id": m.group(1), "title": "", "authors": ""}
        )
    return list(seen.values())


async def run_lit_search(
    task: task_pb2.TaskRequest, hub: IntegrationHub, sink: EventSink
) -> str:
    """检索 → 选中前 N → 下载 → 解析，返回 result_json。所有工具调用过统一接入层。"""
    query = task.args["query"]
    max_results = int(task.args.get("max_results", "3"))

    sink.progress(f"检索 arXiv: {query}", 10)
    res = await hub.invoke(
        "arxiv-mcp",
        "search_papers",
        {"query": query, "max_results": max_results},
        sink,
    )
    text = res.text

    candidates = parse_search_result(text)
    selected = candidates[:max_results]
    sink.progress(f"命中 {len(candidates)} 篇，选中前 {len(selected)} 篇下载", 40)
    if not selected:
        raise RuntimeError(f"search returned 0 usable candidates for {query!r}")

    papers = []
    for p in selected:
        aid = p["arxiv_id"]
        for tool, args in (
            ("download_paper", {"paper_id": aid}),
            (
                "read_paper",
                {"paper_id": aid},
            ),  # 解析为 md（F2 的 MinerU 是深度解析，这里先走通）
        ):
            await hub.invoke("arxiv-mcp", tool, args, sink)
        # 落盘点是 arxiv-mcp 自己的存储（下载+转 md 一体）；F2 的 MinerU 深度解析
        # 产物才进 workspace/papers/——path 必须指真实位置，不指愿望位置
        papers.append({**p, "path": str(ARXIV_MCP_STORAGE / f"{aid}.md")})
        sink.progress(f"已入库 {aid}", 40 + 60 * len(papers) // max(len(selected), 1))

    return json.dumps({"papers": papers}, ensure_ascii=False)


# ---- F2 场景：PDF 解析 ----

_LINE_NO_RE = re.compile(r"^\d{1,4}$")


def strip_line_numbers(text: str) -> str:
    r"""剥掉孤立成行的行号（CVPR/NeurIPS 在审格式的侧栏行号）。

    MinerU 保留行号但孤立成行（试用笔记：546 行 ^\d{3}$），确定性后处理即可；
    Docling 把行号混进正文句子，无确定性解法——这正是 MinerU 主力的原因。
    """
    return "\n".join(
        line for line in text.splitlines() if not _LINE_NO_RE.match(line.strip())
    )


async def run_parse_pdf(
    task: task_pb2.TaskRequest, hub: IntegrationHub, sink: EventSink
) -> str:
    """解析一篇 PDF → md（去行号）落 workspace/papers/，返回 result_json。

    走统一接入层：§14 校验 → mineru（失败自动降级 docling，审计留痕）。
    在审论文按 L1（§14），args.data_level 可显式声明。
    """
    pdf = task.args["input"]
    data_level = task.args.get("data_level", "L1")
    stem = Path(pdf).stem
    work_dir = Path(tempfile.mkdtemp(prefix=f"parse-{stem}-"))
    # mineru 的 -o 是文件路径；docling 的 --output 是目录。统一传"文件形路径"：
    # mineru 恰好写到这；docling 会把它当目录建，产物在里面，rglob 兜底找回
    out_path = work_dir / f"{stem}.md"

    sink.progress(f"解析 PDF: {Path(pdf).name}", 20)
    res = await hub.invoke(
        "mineru",
        "parse",
        {"input": pdf, "output": str(out_path)},
        sink,
        data_level=data_level,
    )

    # 找产物 md：output 是文件（mineru）直接用；是目录（docling）取 stem 同名或最新
    if out_path.is_file():
        md = out_path
    else:
        mds = sorted(
            (p for p in work_dir.rglob("*.md") if p.is_file()),
            key=lambda p: p.stat().st_mtime,
        )
        if not mds:
            raise RuntimeError(
                f"{res.integration} produced no markdown under {work_dir}"
            )
        md = next((p for p in mds if p.stem == stem), mds[-1])

    text = strip_line_numbers(md.read_text(encoding="utf-8"))
    WORKSPACE_PAPERS.mkdir(parents=True, exist_ok=True)
    dest = WORKSPACE_PAPERS / f"{stem}.md"
    dest.write_text(text, encoding="utf-8")
    sink.progress(f"已产出 {dest.name}（{len(text)} chars）", 90)

    return json.dumps(
        {
            "parsed": [
                {
                    "input": pdf,
                    "md_path": str(dest),
                    "engine": res.integration,
                    "degraded_from": res.degraded_from,
                }
            ]
        },
        ensure_ascii=False,
    )


async def run_scene(
    task: task_pb2.TaskRequest, hub: IntegrationHub, sink: EventSink
) -> str:
    """场景路由。W3：lit-workflow/search + parse/pdf。"""
    if task.scene == "lit-workflow" and task.action == "search":
        return await run_lit_search(task, hub, sink)
    if task.scene == "parse" and task.action == "pdf":
        return await run_parse_pdf(task, hub, sink)
    raise RuntimeError(f"unknown scene/action: {task.scene}/{task.action}")


async def main() -> None:
    logging.basicConfig(
        level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s"
    )
    # OTel：JSONL 导出（§9 初期形态）；span 与控制面同 trace
    init_tracer(os.environ.get("RW_TRACE_PATH", "../data/traces-ap.jsonl"))

    redis_addr = os.environ.get("REDIS_ADDR", "127.0.0.1:6379")
    grpc_addr = os.environ.get("RW_GRPC_ADDR", "127.0.0.1:50051")
    secret = os.environ["RW_JWT_SECRET"]
    token = make_agent_token(secret)

    # 统一接入层（§10.3）：注册表驱动，invoke 懒启动各集成
    hub = IntegrationHub(REGISTRY_PATH)

    host, _, port = redis_addr.partition(":")
    r = aioredis.Redis(host=host, port=int(port or 6379), decode_responses=False)
    try:
        await r.xgroup_create(STREAM, GROUP, id="0", mkstream=True)
    except aioredis.ResponseError as e:
        if "BUSYGROUP" not in str(e):
            raise

    channel = grpc.aio.insecure_channel(grpc_addr)
    stub = event_pb2_grpc.EventServiceStub(channel)

    logger.info("worker ready: stream=%s group=%s consumer=%s", STREAM, GROUP, CONSUMER)

    try:
        while True:
            resp = await r.xreadgroup(
                GROUP, CONSUMER, {STREAM: ">"}, count=1, block=2000
            )
            for _, msgs in resp or []:
                for msg_id, fields in msgs:
                    task = task_pb2.TaskRequest.FromString(
                        base64.b64decode(fields[b"payload"])
                    )
                    # trace 穿通：优先用 gateway 产生的 trace_id（32-hex）
                    trace_id = (
                        task.trace_id
                        if is_valid_trace_id(task.trace_id)
                        else new_trace_id()
                    )
                    sink = EventSink(task.task_id, trace_id)
                    logger.info("task %s: %s/%s", task.task_id, task.scene, task.action)
                    tracer = trace.get_tracer("worker")
                    with tracer.start_as_current_span(
                        f"task {task.scene}/{task.action}",
                        context=remote_parent_ctx(task.trace_id),
                    ) as task_span:
                        task_span.set_attribute("task_id", task.task_id)
                        try:
                            result = await run_scene(task, hub, sink)
                            sink.lifecycle(
                                "DONE", f"{len(result)} bytes result", result
                            )
                        except Exception as e:
                            logger.exception("task %s failed", task.task_id)
                            task_span.set_attribute("error", True)
                            sink.lifecycle("FAILED", str(e)[:200])
                    received = await sink.flush(stub, token)
                    logger.info(
                        "task %s: %d events acknowledged", task.task_id, received
                    )
                    await r.xack(STREAM, GROUP, msg_id)  # ACK 在上报之后
    finally:
        await hub.close()
        await r.aclose()


if __name__ == "__main__":
    asyncio.run(main())
