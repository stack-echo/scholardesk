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
import hashlib
import json
import logging
import os
import re
import shutil
import tempfile
import time
import uuid
from pathlib import Path
from typing import Any

import grpc
import jwt
import redis.asyncio as aioredis
import yaml
from desk.v1 import audit_pb2, audit_pb2_grpc, event_pb2, event_pb2_grpc, task_pb2
from opentelemetry import trace

import memory_hygiene
import tracelib

# 统一接入层（§10.3）：注册表/数据级校验/调用/审计/成本都在 integrations.py
from integrations import (  # noqa: F401  (check_data_level/DataLevelViolation 供测试复用)
    DATA_LEVEL_ORDER,
    DataLevelViolation,
    IntegrationError,
    IntegrationHub,
    check_data_level,
)
from memory import recall as memory_recall
from memory import slugify as memory_slugify
from memory import write_entry as memory_write_entry
from retriever import BM25Retriever, Retriever
from telemetry import init_tracer, is_valid_trace_id, new_trace_id, remote_parent_ctx

logger = logging.getLogger("worker")

STREAM = "desk:stream:tasks"  # 技术设计 §6.2 冻结
GROUP = "agents"
CONSUMER = "agent-plane-1"

# issue #48 ②：单条 lifecycle 事件的 result_json 字节上限（消息总量对齐 64MB，
# 单事件留一半余量给事件流本身）
MAX_EVENT_RESULT_BYTES = 32 << 20

REGISTRY_PATH = Path(__file__).resolve().parent.parent / "integrations.yaml"

# arxiv-mcp 默认存储目录（可用环境变量覆盖）；下载的论文以 {id}.md 存放于此
ARXIV_MCP_STORAGE = Path(
    os.environ.get("ARXIV_MCP_STORAGE", Path.home() / ".arxiv-mcp-server" / "papers")
)

# F2 解析产物的落盘目录（仓库 workspace/papers/，gitignore）
WORKSPACE_PAPERS = Path(__file__).resolve().parent.parent / "workspace" / "papers"

# F4 前置：md 分层记忆的落盘目录（仓库 workspace/memory/，gitignore）
WORKSPACE_MEMORY = Path(__file__).resolve().parent.parent / "workspace" / "memory"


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
        # issue #48 ②：单条 lifecycle 事件的字节上限（grpc 双侧 64MB 对齐）。
        # 超限换截断标记对象（合法 JSON + 原始字节数 + 预览）——eventsrv 的产物
        # 登记拿不到 papers/entries 就安静跳过，不再撑爆消息杀死 worker
        if result_json and len(result_json.encode("utf-8")) > MAX_EVENT_RESULT_BYTES:
            result_json = json.dumps(
                {
                    "__truncated__": True,
                    "original_bytes": len(result_json.encode("utf-8")),
                    "preview": result_json[:4096],
                },
                ensure_ascii=False,
            )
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


async def _parse_pdf_to_md(
    pdf: str, data_level: str, hub: IntegrationHub, sink: EventSink
) -> dict[str, Any]:
    """解析一篇 PDF → md（去行号）落 workspace/papers/，返回解析记录。

    parse/pdf 场景与 sync/file-changed 场景共用的核心段（F8 复用 F2）。
    """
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

    return {
        "input": pdf,
        "md_path": str(dest),
        "engine": res.integration,
        "degraded_from": res.degraded_from,
    }


async def run_parse_pdf(
    task: task_pb2.TaskRequest, hub: IntegrationHub, sink: EventSink
) -> str:
    """解析一篇 PDF → md（去行号）落 workspace/papers/，返回 result_json。

    走统一接入层：§14 校验 → mineru（失败自动降级 docling，审计留痕）。
    在审论文按 L1（§14），args.data_level 可显式声明。
    """
    pdf = task.args["input"]
    data_level = task.args.get("data_level", "L1")
    record = await _parse_pdf_to_md(pdf, data_level, hub, sink)
    return json.dumps({"parsed": [record]}, ensure_ascii=False)


# ---- F3 场景：文献 QA ----

QA_SYSTEM_PROMPT = """你是科研工作台的文献问答助手。规则：
1. 只能基于给定的证据片段回答，不得使用任何外部知识
2. 每个关键论断后标注出处，格式 [论文标识 p.页码]；证据无页码时用 [论文标识]
3. 证据片段可能来自多篇论文，其中混有噪声——你的任务是甄别出真正回答问题的片段
4. 只要任一证据片段包含回答问题所需的具体事实/数字，就必须作答；只有所有片段都与问题无关时才回复 INSUFFICIENT_EVIDENCE
5. 问题所问的指标/任务若在证据中没有直接对应内容，必须拒答——严禁把证据里其他任务、其他指标的数字挪用过来充当答案（张冠李戴也是幻觉）
6. 拒答是最后手段：该拒不拒是幻觉，不该拒而拒是失职"""

_CITATION_RE = re.compile(r"\[([^\[\]\s]+)(?:\s+p\.(\d+))?\]")
_REFUSAL = "INSUFFICIENT_EVIDENCE"


def extract_citations(answer: str) -> list[tuple[str, int | None]]:
    """从回答中抽出处引用：[(paper, page|None)]。"""
    return [
        (m.group(1), int(m.group(2)) if m.group(2) else None)
        for m in _CITATION_RE.finditer(answer)
    ]


def is_refusal(answer: str) -> bool:
    return _REFUSAL in answer


def _load_paper_levels(papers_dir: Path) -> dict[str, str]:
    # 合并两份登记表：仓库根是声明源（可提交），workspace 内的本地覆盖优先
    # （私有新增论文登记）。YAML 会把 1706.03762 这类 stem 解析成浮点键——必须
    # 归一成字符串，否则查表永远落空、默认 L1，L0 论文全被误过滤（实测踩坑）。
    # ⚠️ 曾是 return-on-first-exists：workspace levels.yaml 一出现，声明源就被
    # 整个短路，5 篇 L0 经典论文静默降级 L1 → QA 全部无证据拒答（2026-12-07
    # 判据④ 对账抓出：平台侧 0 token 的假达标）。
    merged: dict[str, str] = {}
    for candidate in (
        REGISTRY_PATH.parent / "paper_levels.yaml",
        papers_dir / "levels.yaml",  # 后读覆盖声明源
    ):
        if candidate.exists():
            raw = yaml.safe_load(candidate.read_text()).get("levels", {})
            merged.update({str(k): str(v) for k, v in raw.items()})
    return merged


def _default_retriever() -> Retriever:
    """索引 workspace/papers/ 全部 md（懒加载单例）。换向量检索只动这里。"""
    global _RETRIEVER
    if _RETRIEVER is None:
        _RETRIEVER = BM25Retriever()
        if WORKSPACE_PAPERS.exists():
            for md in sorted(WORKSPACE_PAPERS.glob("*.md")):
                _RETRIEVER.index_file(md)
                _INDEXED_MD.add(str(md))
    return _RETRIEVER


_RETRIEVER = None
_INDEXED_MD: set[str] = set()  # 已入检索器的 md 路径（幂等防重，F8 增量索引用）


def index_paper_md(path: Path) -> int:
    """把论文 md 增量索引进默认检索器，返回新增块数（同路径幂等返回 0）。

    F8 闭环的"索引"动作：watchdog 发现的新 md 从这里进 qa/ask 的检索视野，
    同进程内立即生效——跨进程则靠 _default_retriever 启动时全量索引兜底。
    """
    key = str(path)
    if key in _INDEXED_MD:
        return 0
    n = _default_retriever().index_file(path)
    _INDEXED_MD.add(key)
    return n


async def run_qa_ask(
    task: task_pb2.TaskRequest, hub: IntegrationHub, sink: EventSink
) -> str:
    """库内文献 QA：BM25 检索 → 证据拼装 → LLM（过统一接入层）→ 出处核验。

    数据分级双保险（§14）：① invoke 前的集成级校验（deepseek 只收 L0）；
    ② 检索结果按 levels.yaml 过滤——L0 任务的证据里绝不混入 L1 在审论文。
    """
    question = task.args["question"]
    data_level = task.args.get("data_level", "L1")
    k = int(task.args.get("k", "8"))

    retriever = _default_retriever()
    levels = _load_paper_levels(WORKSPACE_PAPERS)
    allowed = DATA_LEVEL_ORDER[data_level]
    hits = [
        h
        for h in retriever.search(question, k=k * 3)
        if DATA_LEVEL_ORDER[levels.get(h.chunk.paper, "L1")] <= allowed  # 未登记默认 L1
    ][:k]
    sink.progress(f"检索到 {len(hits)} 个证据块（数据级 {data_level}）", 20)

    if not hits:
        answer = _REFUSAL
        usage_note = "no evidence, refused without LLM call"
    else:
        evidence = "\n\n".join(
            f"--- 证据{i + 1} [{h.chunk.paper}"
            + (f" p.{h.chunk.page}" if h.chunk.page else "")
            + f"] ---\n{h.chunk.text}"
            for i, h in enumerate(hits)
        )
        messages = [
            {"role": "system", "content": QA_SYSTEM_PROMPT},
            {"role": "user", "content": f"证据片段：\n{evidence}\n\n问题：{question}"},
        ]
        res = await hub.invoke(
            "deepseek", "chat", {"messages": messages}, sink, data_level=data_level
        )
        answer = res.text
        usage_note = None

    # 出处核验（确定性）：引用的 (paper, page) 必须真的在检索到的证据里
    cited = extract_citations(answer)
    evidence_keys = {(h.chunk.paper, h.chunk.page) for h in hits}
    evidence_papers = {h.chunk.paper for h in hits}
    supported = [
        {"paper": p, "page": pg}
        for p, pg in cited
        if (p, pg) in evidence_keys
        or (pg is None and p in evidence_papers)
        or (p in evidence_papers and (p, None) in evidence_keys)
    ]

    sink.progress(f"回答完成：{len(supported)}/{len(cited)} 处引证可核验", 90)
    return json.dumps(
        {
            "question": question,
            "answer": answer,
            "refused": is_refusal(answer),
            "citations": [{"paper": p, "page": pg} for p, pg in cited],
            "citations_supported": supported,
            "evidence": [
                {
                    "paper": h.chunk.paper,
                    "page": h.chunk.page,
                    "score": round(h.score, 2),
                }
                for h in hits
            ],
            **({"note": usage_note} if usage_note else {}),
        },
        ensure_ascii=False,
    )


# ---- 记忆场景：md 分层读写（issue #23） ----


async def run_memory_write(
    task: task_pb2.TaskRequest, hub: IntegrationHub, sink: EventSink
) -> str:
    """追加一条记忆：topics/<topic>.md 追加条目 + 确定性重建 MEMORY.md 索引。

    纯确定性场景，不过 LLM、不经 hub.invoke——没有外部调用就没有数据级出口，
    §14 门禁对它天然无事可管（记忆内容本身的读写权限是 authz 的事，W5+）。
    """
    topic = task.args["topic"]
    content = task.args["content"]
    title = task.args.get("title", "")

    path = memory_write_entry(topic, content, title, memory_dir=WORKSPACE_MEMORY)
    entry_count = len(
        re.findall(r"^## ", path.read_text(encoding="utf-8"), re.MULTILINE)
    )
    sink.progress(f"记忆已写入 {path.name}（第 {entry_count} 条）", 90)

    return json.dumps(
        {
            "topic": topic,
            "slug": memory_slugify(topic),
            "path": str(path),
            "entries": entry_count,
        },
        ensure_ascii=False,
    )


async def run_memory_recall(
    task: task_pb2.TaskRequest, hub: IntegrationHub, sink: EventSink
) -> str:
    """按 query 召回记忆条目。索引每次从磁盘现建——跨会话召回无进程态依赖。"""
    query = task.args["query"]
    k = int(task.args.get("k", "5"))

    hits = memory_recall(query, k=k, memory_dir=WORKSPACE_MEMORY)
    sink.progress(f"召回到 {len(hits)} 条记忆", 90)

    return json.dumps(
        {
            "query": query,
            "hits": [
                {
                    "topic": h.chunk.paper,
                    "score": round(h.score, 2),
                    "text": h.chunk.text,
                }
                for h in hits
            ],
        },
        ensure_ascii=False,
    )


# ---- F10 场景：记忆治理（issue #42，ADR-005，确定性检测 + HITL 受控变更） ----


async def run_memory_hygiene_scan(
    task: task_pb2.TaskRequest, hub: IntegrationHub, sink: EventSink
) -> str:
    """记忆卫生扫描：重复/过期/漂移三类确定性检测 → 提案报告落盘。

    纯确定性场景，零 token、不过 hub——同 run_memory_write，没有外部调用就没有
    §14 数据级出口。提案只是报告；执行走 memory/hygiene-apply（HITL）。
    """
    stale_days = int(
        task.args.get("stale_days", str(memory_hygiene.DEFAULT_STALE_DAYS))
    )
    result = memory_hygiene.run_scan(WORKSPACE_MEMORY, stale_days=stale_days)
    flags = result["review_flags"]
    sink.progress(
        f"扫描 {result['entries']} 条记忆：精确重复 {result['exact_duplicates']} 条，"
        f"近似重复 {flags['near_duplicate']} / 过期 {flags['stale']} / 漂移 {flags['drift']}",
        90,
    )
    return json.dumps(
        {k: v for k, v in result.items() if k not in ("flags",)}, ensure_ascii=False
    )


async def run_memory_hygiene_apply(
    task: task_pb2.TaskRequest, hub: IntegrationHub, sink: EventSink
) -> str:
    """执行一条 remove_entry 提案。approved=true 才动手（HITL），操作进审计日志。"""
    approved = task.args.get("approved", "false").lower() == "true"
    proposal = {
        "action": "remove_entry",
        "file": task.args["file"],
        "head": task.args["head"],
        "reason": task.args.get("reason", ""),
    }
    if task.args.get("id"):
        proposal["id"] = task.args["id"]

    record = memory_hygiene.apply_proposal(
        WORKSPACE_MEMORY, proposal, approved=approved
    )
    sink.progress(
        f"提案{'已执行' if record['applied'] else '未执行'}：{record.get('reason', 'ok')}",
        90,
    )
    return json.dumps(record, ensure_ascii=False)


# ---- F8 场景：自动同步闭环（issue #24） ----


async def run_sync_file_changed(
    task: task_pb2.TaskRequest, hub: IntegrationHub, sink: EventSink
) -> str:
    """watchdog 检测到文件变更 → 解析 → 索引 → 审计（验收：丢文件进目录即闭环）。

    - .pdf → 复用 F2 解析段（统一接入层 mineru 主/docling 备）→ md 落 papers/ → 索引
    - .md  → 直接索引（手工放进来的解析产物）
    - remove/rename 或文件已消失 → 如实记录；索引移除暂不支持（BM25Retriever
      无删除操作，诚实降级，趋势追踪）
    - 其余扩展名 → 跳过
    审计不另写：sink 事件流（工具调用+进度+生命周期）由控制面落库，这就是审计。
    """
    path = Path(task.args["path"])
    op = task.args.get("op", "write")
    data_level = task.args.get("data_level", "L1")  # 未定级默认 L1（§14）

    def out(action: str, **extra: Any) -> str:
        return json.dumps(
            {"path": str(path), "op": op, "action": action, **extra},
            ensure_ascii=False,
        )

    if "remove" in op or "rename" in op:
        sink.progress(f"{op}: {path.name}（索引移除暂不支持，已记录）", 90)
        return out("noted")
    if not path.exists():
        sink.progress(f"{op}: {path.name} 已消失（去抖窗口内短命文件）", 90)
        return out("noted", reason="file gone")

    suffix = path.suffix.lower()
    if suffix in (".tex", ".bib"):
        # ADR-007 停车场落地：参考文献变更触发增量核验。响应缓存让重复保存
        # 近零成本（只有变化条目发新请求）；无论文引用的普通 tex 安静跳过，
        # 不算失败——watchdog 看到的是全部文件，不是只有论文。
        sink.progress(f"检测到参考文献变更：{path.name}，增量核验", 10)
        try:
            result = await _cite_verify_core(path, hub, sink)
        except RuntimeError as e:
            sink.progress(f"跳过：{e}", 90)
            return out("skipped", reason=str(e))
        sink.progress(
            f"核验完成：{result['verified']} 实存 / {result['mismatch']} 错配"
            f" / {result['fabricated']} 疑似编造 / {result['unverified']} 未核验",
            95,
        )
        return out(
            "cite_verified",
            total=result["total"],
            verified=result["verified"],
            mismatch=result["mismatch"],
            fabricated=result["fabricated"],
            unverified=result["unverified"],
            unparseable=result["unparseable"],
            report=result["report"],
        )
    if suffix == ".pdf":
        sink.progress(f"检测到 PDF 变更：{path.name}，自动解析", 10)
        record = await _parse_pdf_to_md(str(path), data_level, hub, sink)
        md_path = Path(record["md_path"])
    elif suffix == ".md":
        md_path = path
    else:
        sink.progress(f"跳过非论文文件：{path.name}", 90)
        return out("skipped", reason="not a paper file")

    n = index_paper_md(md_path)
    sink.progress(f"已索引 {md_path.name}（新增 {n} 块）", 95)
    return out("indexed", md_path=str(md_path), chunks=n)


# ---- F4 场景：数字溯源扫描（issue #26，确定性，零 token） ----


async def run_trace_scan(
    task: task_pb2.TaskRequest, hub: IntegrationHub, sink: EventSink
) -> str:
    """扫描目录抽取全部数字条目 → result_json（eventsrv 落成 trace_entries 索引）。

    纯确定性场景：不经 hub、不调 LLM。归属判断（哪些数字是结果指标）是 #27 的事。
    """
    root = task.args["path"]
    run_id = task.args.get("run_id") or None

    sink.progress(f"扫描数字: {root}", 20)
    entries = tracelib.scan_dir(root, run_id=run_id)
    sink.progress(f"抽取 {len(entries)} 个数字条目", 90)

    return json.dumps(
        {"entries": [e.to_dict() for e in entries], "count": len(entries)},
        ensure_ascii=False,
    )


# ---- F5 场景：画图（issue #29，generate 文生图路线；plot 路线试用失败暂缓启用） ----


async def run_draw_diagram(
    task: task_pb2.TaskRequest, hub: IntegrationHub, sink: EventSink
) -> str:
    """从方法描述生成学术架构图（paperbanana generate，经统一接入层，L0 脱敏纪律）。

    args: input（方法描述文件路径）、caption（图注/意图）、output（输出路径）、
    iterations（默认 2）、data_level（默认 L0——外部图像 API，只收脱敏描述）。
    """
    input_path = task.args["input"]
    caption = task.args["caption"]
    output = task.args["output"]
    iterations = str(int(task.args.get("iterations", "2")))
    data_level = task.args.get("data_level", "L0")
    # worker cwd 是 agent-plane/，任务里的相对路径锚到仓库根——否则 CLI 找不到文件
    input_path = str(Path(input_path).resolve())
    output = str(Path(output).resolve())
    for field, value in (
        ("input", input_path),
        ("caption", caption),
        ("output", output),
    ):
        if '"' in value:
            raise RuntimeError(f"draw/diagram: {field} 含双引号，命令模板无法安全渲染")

    sink.progress(f"生成架构图（{iterations} 轮迭代）", 30)
    await hub.invoke(
        "paperbanana",
        "generate",
        {
            "input": input_path,
            "caption": caption,
            "output": output,
            "iterations": iterations,
        },
        sink,
        data_level=data_level,
    )
    # paperbanana 的 --output 实参实际落在 <output 父目录>/run_*/final_output.png（实测），
    # 取最新 run 目录的 final_output 复制到请求路径
    out_path = Path(output)
    if not out_path.exists():
        parent = out_path.parent
        runs = sorted(parent.glob("run_*"), key=lambda p: p.stat().st_mtime)
        final = next(
            (
                r / "final_output.png"
                for r in reversed(runs)
                if (r / "final_output.png").exists()
            ),
            None,
        )
        if final is None:
            raise RuntimeError(f"paperbanana 未产出文件：{output}")
        shutil.copy2(final, out_path)
    sink.progress("架构图生成完成", 90)
    return json.dumps(
        {"output": output, "size_bytes": Path(output).stat().st_size},
        ensure_ascii=False,
    )


# ---- F4 场景：溯源归属（issue #27，ADR-006：worker scene，LLM 只做归属判断） ----
TRACE_JUDGE_SYSTEM = """你是溯源归属裁判。给定一个目标数字和若干候选来源（实验日志行的定位与上下文），判断哪个候选最可能是该数字的真实出处。
候选有两种形态：直接命中（日志中存在该数值）；派生匹配（标注"派生匹配"，目标值等于所示算式的结果，需判断算式是否在语义上成立——如"总数 × 分割比例 = 子集数"）。
注意草稿数字常有舍入：整数的真值允许 ±0.5（如 459 可来自 458.8），百分数允许末位 ±0.5。但舍入容差只在同一量纲、同一语义角色内成立：Loss 值不是计数/内存/轮数/尺寸；目标原文不带 % 而候选带 %（或反之）是跨刻度匹配，仅当候选语义角色明显吻合时才可接受。
巧合警示：日志里的训练 epoch 数、时间戳、文件名编号、进度条数字无处不在，小整数与常见指标值极易巧合命中无关行。若候选的语义角色彼此矛盾或无法从上下文确认（分不清该数字是计数、指标还是标识符），拒判（index=-1）优于猜测——拒判是诚实信号，不是失败。
只输出 JSON：{"index": <0 起候选编号>, "confidence": <0-1>, "reason": "<≤50 字>"}。
若所有候选语义上都不可能是出处，输出 {"index": -1, "confidence": 0, "reason": "..."}。
只依据候选的上下文判断，不要编造候选中不存在的信息。"""

MAX_ATTRIBUTE_NUMBERS = 200  # 单草稿归属判断的数字上限（结果表的数字量级）
MAX_RESULT_SOURCES = 25  # issue #48 ①：结果有界——ambiguous 候选截断 top-N
# （rank_candidates 已排序，截断保留的是最相关的）


def bounded_attributions(attributions: list[tracelib.Attribution]) -> list[dict]:
    """attributions → 有界 result dicts：ambiguous 候选截断到 top-N。

    issue #48 ①：索引膨胀时 ambiguous 保留全部候选导致 result_json 184MB 撑爆
    gRPC 64MB 上限、杀死 worker。归属判断用全量候选（内部），结果输出有界。
    """
    out = []
    for a in attributions:
        d = a.to_dict()
        if len(d["sources"]) > MAX_RESULT_SOURCES:
            d["sources_truncated"] = len(d["sources"])
            d["sources"] = d["sources"][:MAX_RESULT_SOURCES]
        out.append(d)
    return out


def _match_to_dict(m: audit_pb2.TraceMatch) -> dict:
    return {
        "method": m.method,
        "sources": [
            {
                "task_id": s.task_id,
                "run_id": s.run_id,
                "file_path": s.source_file,
                "line_no": s.line,
                "value_text": s.value_text,
                "value_real": s.value_real,
                "context": s.context,
            }
            for s in m.sources
        ],
    }


def _parse_verdict(text: str) -> dict | None:
    """从 LLM 输出抠出第一个 JSON 对象并校验形态；失败返回 None（宁 ambiguous 勿假）。"""
    m = re.search(r"\{[^{}]*\}", text, re.DOTALL)
    if not m:
        return None
    try:
        v = json.loads(m.group(0))
    except json.JSONDecodeError:
        return None
    if not isinstance(v, dict) or "index" not in v:
        return None
    try:
        v["index"] = int(v["index"])
    except (TypeError, ValueError):
        return None
    return v


def _verdict_key(value_real: float, matches: list[dict]) -> tuple:
    """判断缓存键：值 + 候选来源指纹（同任务内复用，ADR-006 结果可缓存）。"""
    fp = tuple(
        (s["run_id"], s["file_path"], s["line_no"])
        for m in matches
        for s in m["sources"]
    )
    return (round(value_real, 12), fp)


async def run_trace_attribute(
    task: task_pb2.TaskRequest,
    hub: IntegrationHub,
    sink: EventSink,
    audit: audit_pb2_grpc.AuditServiceStub,
    token: str,
) -> str:
    """溯源归属：草稿数字 → 阶梯（紧容差→放宽→派生）→ 多候选才 LLM 判断。

    数据分级（ADR-006）：送 LLM 的只有数值与候选的日志上下文片段（脱敏片段），
    不含草稿正文——故 invoke 按 L0 过接入层校验；草稿本身可以是 L1。
    """
    if "path" in task.args:
        draft_path = Path(task.args["path"])
        text = draft_path.read_text(encoding="utf-8", errors="replace")
        name = str(draft_path)
    else:
        text = task.args["text"]
        name = "<inline>"
    entries = tracelib.extract_from_text(text, name, run_id="draft")
    if len(entries) > MAX_ATTRIBUTE_NUMBERS:
        sink.progress(
            f"草稿含 {len(entries)} 个数字，只处理前 {MAX_ATTRIBUTE_NUMBERS} 个", 5
        )
        entries = entries[:MAX_ATTRIBUTE_NUMBERS]
    sink.progress(f"草稿抽取 {len(entries)} 个数字，开始归属判断", 10)

    md = [("authorization", f"Bearer {token}")]

    async def query_fn(
        value: float, rel_tol: float, derived: bool, context_terms: list[str]
    ) -> list[dict]:
        res = await audit.QueryTrace(
            audit_pb2.TraceQuery(
                value=value,
                rel_tol=rel_tol,
                derived=derived,
                context_terms=context_terms,
            ),
            metadata=md,
        )
        return [_match_to_dict(m) for m in res.matches]

    verdict_cache: dict[tuple, dict | None] = {}

    async def judge_fn(vt: str, vr: float, matches: list[dict]) -> dict | None:
        key = _verdict_key(vr, matches)
        if key in verdict_cache:
            return verdict_cache[key]
        lines = [f'目标数字: {vr}（原文 "{vt}"）', "候选:"]
        for i, m in enumerate(matches):
            for s in m["sources"]:
                lines.append(
                    f"[{i}] method={m['method']} | {s['file_path']}:{s['line_no']}"
                    f' | run={s["run_id"]} | "{s["value_text"]}" | {s["context"]}'
                )
        res = await hub.invoke(
            "deepseek",
            "chat",
            {
                "messages": [
                    {"role": "system", "content": TRACE_JUDGE_SYSTEM},
                    {"role": "user", "content": "\n".join(lines)},
                ],
                "temperature": 0,
            },
            sink,
            data_level="L0",  # 只送脱敏片段（数值+日志上下文），见 docstring
        )
        verdict = _parse_verdict(res.text)
        verdict_cache[key] = verdict
        return verdict

    attributions: list[tracelib.Attribution] = []
    for i, e in enumerate(entries):
        attributions.append(
            await tracelib.attribute_value(
                e.value_text, e.value_real, e.line_no, e.context, query_fn, judge_fn
            )
        )
        if (i + 1) % 10 == 0:
            sink.progress(
                f"已判断 {i + 1}/{len(entries)}", 10 + 80 * (i + 1) // len(entries)
            )

    stats = {"attributed": 0, "ambiguous": 0, "untraceable": 0}
    for a in attributions:
        stats[a.status] += 1
    sink.progress(
        f"归属完成: 可溯源 {stats['attributed']} / 存疑 {stats['ambiguous']}"
        f" / 无法溯源 {stats['untraceable']}（LLM 判断 {len(verdict_cache)} 次）",
        95,
    )
    return json.dumps(
        {
            "attributions": bounded_attributions(attributions),
            "total": len(attributions),
            **stats,
            "llm_judgments": len(verdict_cache),
        },
        ensure_ascii=False,
    )


# ---- F6 场景：引用存在性核验（issue #32，ADR-007：数据源外挂、判定自持） ----

CITE_RATE_LIMIT_SEC = 0.3  # CrossRef 礼貌池：串行请求 + 间隔


def _cite_cache_dir() -> Path:
    """响应缓存：重跑零请求、结论可复现（worker cwd 是 agent-plane/，锚仓库根）。"""
    d = Path(__file__).parent.parent / "workspace" / ".cite-cache"
    d.mkdir(parents=True, exist_ok=True)
    return d


async def _cite_fetch(
    hub: IntegrationHub, sink: EventSink, *, use_scholar: bool = True
):
    """缓存有效响应，区分请求失败和检索成功但零命中。"""
    import citeverify

    cache = _cite_cache_dir()
    if use_scholar:
        try:
            scholar = hub.entry("google-scholar")
        except IntegrationError:  # 兼容旧注册表和手工停用
            use_scholar = False
        else:
            use_scholar = bool(os.environ.get(scholar["api_key_env"], "").strip())

    async def lookup(name, path, params, parser, *, direct=False):
        key = hashlib.sha1(
            f"{name}|{path}|{json.dumps(params, sort_keys=True)}".encode()
        ).hexdigest()[:16]
        hit = cache / f"{key}.txt"
        is_scholar = name == "google-scholar"

        if hit.exists():
            try:
                return citeverify.parse_candidates(
                    name, hit.read_text(encoding="utf-8"), parser, direct=direct
                )
            except (citeverify.LookupUnavailable, UnicodeDecodeError):
                sink.progress(f"{name} 缓存损坏，重新查询", 0)

        await asyncio.sleep(CITE_RATE_LIMIT_SEC)
        tool = "search" if is_scholar else "get"
        args = params if is_scholar else {"path": path, "params": params}
        try:
            res = await hub.invoke(name, tool, args, sink, data_level="L0")
        except IntegrationError as exc:
            raise citeverify.LookupUnavailable(f"{name} 请求失败：{exc}") from exc
        rows = citeverify.parse_candidates(name, res.text, parser, direct=direct)
        hit.write_text(res.text, encoding="utf-8")
        return rows

    async def fetch(kind: str, entry: citeverify.RefEntry):
        if kind == "doi":
            return entry.doi, await lookup(
                "crossref",
                f"/works/{entry.doi}",
                None,
                citeverify.parse_crossref_work,
                direct=True,
            )
        if kind == "arxiv":
            return entry.arxiv_id, await lookup(
                "arxiv-api",
                "/api/query",
                {"id_list": entry.arxiv_id},
                citeverify.parse_arxiv_feed,
                direct=True,
            )
        q = entry.title + (" " + entry.authors[0] if entry.authors else "")
        sources = [
            (
                "crossref",
                "/works",
                {"query.bibliographic": q, "rows": "5"},
                citeverify.parse_crossref_items,
            ),
            (
                "openalex",
                "/works",
                {"search": entry.title, "per-page": "5"},
                citeverify.parse_openalex_items,
            ),
        ]
        if use_scholar:
            sources.append(("google-scholar", "search", {"q": entry.title}, json.loads))
        candidates = []
        failures = []
        for name, path, params, parser in sources:
            if name == "google-scholar":
                match = citeverify.best_biblio(entry, candidates)
                if match and match.status == "verified":
                    break  # 常规源已印证，省去一次计费请求
            try:
                candidates.extend(await lookup(name, path, params, parser))
            except citeverify.LookupUnavailable as exc:
                failures.append(str(exc))
                sink.progress(f"引用检索告警：{exc}", 0)
        if failures:
            match = citeverify.best_biblio(entry, candidates)
            if not match or match.status == "fabricated":
                raise citeverify.LookupUnavailable("检索不完整，" + "、".join(failures))
        return "", candidates

    return fetch


async def _cite_verify_core(path: Path, hub: IntegrationHub, sink: EventSink) -> dict:
    """cite/verify 的核心段：解析参考文献 → 权威库核验 → 报告落盘 → 计数。

    与 run_cite_verify（任务入口）和 run_sync_file_changed（watchdog 增量核验，
    ADR-007 停车场落地）共用。L1 纪律：文件本身不出本地，出域的只有参考文献
    元数据（L0）——接入层强制。无参考文献可解析时抛 RuntimeError，调用方决定
    是任务失败（显式核验）还是安静跳过（watchdog 对无论文引用的普通文件）。
    """
    import citeverify

    sink.progress(f"解析参考文献: {path.name}", 10)
    if path.suffix == ".bib":
        entries = citeverify.parse_bib(path)
    else:
        entries = citeverify.parse_bibitems(path)
        if not entries:  # .tex 无 thebibliography → 找同目录 .bib
            bib = next(path.parent.glob("*.bib"), None)
            if bib is None:
                raise RuntimeError(f"cite/verify: {path.name} 无参考文献可解析")
            entries = citeverify.parse_bib(bib)
    if not entries:
        raise RuntimeError(f"cite/verify: {path.name} 解析出 0 条参考文献")
    sink.progress(f"解析出 {len(entries)} 条，逐条权威库核验", 30)

    fetch = await _cite_fetch(hub, sink)
    verdicts = await citeverify.verify_entries(entries, fetch)
    sink.progress("核验完成，渲染报告", 85)

    ts = time.strftime("%Y-%m-%d-%H%M%S")
    reports = Path(__file__).parent.parent / "workspace" / "reports"
    reports.mkdir(parents=True, exist_ok=True)
    report_path = reports / f"cite-report-{ts}.md"
    report_path.write_text(
        citeverify.render_report(verdicts, str(path.name), ts), encoding="utf-8"
    )
    return {
        "total": len(verdicts),
        **citeverify.count_verdicts(verdicts),
        "report": str(report_path),
        "verdicts": [
            {
                "key": v.entry.key,
                "title": v.entry.title[:80],
                "status": v.status,
                "source": v.source,
                "evidence_id": v.evidence_id,
                "title_sim": v.title_sim,
                "notes": v.notes,
            }
            for v in verdicts
        ],
    }


async def run_cite_verify(
    task: task_pb2.TaskRequest, hub: IntegrationHub, sink: EventSink
) -> str:
    """解析参考文献 → 逐条查库核验 → 报告落盘。零 LLM。

    args: path（.bib 文件，或含 thebibliography 的 .tex）。L1 纪律：草稿文件
    本身不出本地，出域的只有参考文献元数据（L0）——接入层强制。
    """
    raw = task.args["path"]
    path = Path(raw)
    if not path.is_absolute():
        path = Path(__file__).parent.parent / raw
    path = path.resolve()
    if not path.exists():
        raise RuntimeError(f"cite/verify: 文件不存在 {path}")
    return json.dumps(await _cite_verify_core(path, hub, sink), ensure_ascii=False)


async def run_cite_match(
    task: task_pb2.TaskRequest, hub: IntegrationHub, sink: EventSink
) -> str:
    """F6b claim-引用匹配（库内）：论断句 → 库内论文 → BM25 证据 → judge 支撑度。

    args: path（.tex 草稿）、k（每论断证据块数，默认 3）。
    judge 缓存：sha1(论断句+证据块文本) → 判定结果，重跑零 token。
    """
    import citeclaims
    import citeverify

    raw = task.args["path"]
    path = Path(raw)
    if not path.is_absolute():
        path = Path(__file__).parent.parent / raw
    path = path.resolve()
    if not path.exists():
        raise RuntimeError(f"cite/match: 文件不存在 {path}")
    k = int(task.args.get("k", "3"))

    sink.progress("抽取论断句", 10)
    claims = citeclaims.extract_claims(path)
    if not claims:
        raise RuntimeError(f"cite/match: {path.name} 未抽取到含 \\cite 的论断句")
    bib_path = next(path.parent.glob("*.bib"), None)
    bib = {e.key: e for e in citeverify.parse_bib(bib_path)} if bib_path else {}
    sink.progress(f"{len(claims)} 条论断 / {len(bib)} 条文献表", 25)

    repo = Path(__file__).parent.parent
    papers_dir = WORKSPACE_PAPERS
    headings = citeclaims.library_headings(papers_dir)
    cache = _cite_cache_dir()

    from retriever import BM25Retriever

    verdicts: list[citeclaims.ClaimVerdict] = []
    judges = 0
    for i, claim in enumerate(claims):
        entry = bib.get(claim.key)
        if entry is None:
            verdicts.append(
                citeclaims.ClaimVerdict(
                    claim, "key_unresolved", notes=["bib 中无此 key"]
                )
            )
            continue
        stem = citeclaims.match_library(entry, papers_dir, headings)
        if stem is None:
            verdicts.append(citeclaims.ClaimVerdict(claim, "not_in_library"))
            continue
        retriever = BM25Retriever()
        retriever.index_file(papers_dir / f"{stem}.md")
        chunks = retriever.search(claim.sentence, k=k)
        if not chunks:
            verdicts.append(
                citeclaims.ClaimVerdict(
                    claim, "unverified", paper=stem, notes=["未检索到证据片段"]
                )
            )
            continue
        messages = citeclaims.build_judge_messages(claim.sentence, chunks)
        ckey = hashlib.sha1(
            json.dumps(messages, ensure_ascii=False, sort_keys=True).encode()
        ).hexdigest()[:16]
        chit = cache / f"judge-{ckey}.txt"
        parsed = None
        if chit.exists():
            parsed = citeclaims.check_judge_evidence(
                chit.read_text(encoding="utf-8"), chunks
            )
        if parsed is None:
            res = await hub.invoke(
                "deepseek",
                "chat",
                {"messages": messages, "temperature": 0, "max_tokens": 512},
                sink,
                data_level="L0",  # 脱敏片段纪律见 citeclaims 模块 docstring
            )
            judges += 1
            parsed = citeclaims.check_judge_evidence(res.text, chunks)
            if parsed is not None:
                chit.write_text(res.text, encoding="utf-8")
        if parsed is None:
            verdicts.append(
                citeclaims.ClaimVerdict(
                    claim,
                    "unverified",
                    paper=stem,
                    notes=["模型输出无效或证据原句无法定位"],
                )
            )
            continue
        verdicts.append(
            citeclaims.ClaimVerdict(
                claim,
                parsed["verdict"],
                paper=stem,
                confidence=float(parsed.get("confidence", 0)),
                evidence=str(parsed.get("evidence", "")),
                pages=[parsed["page"]],
                notes=["judge 低置信降级"] if parsed.get("low_confidence") else [],
            )
        )
        if (i + 1) % 10 == 0:
            sink.progress(
                f"判定 {i + 1}/{len(claims)}", 25 + 60 * (i + 1) // len(claims)
            )

    sink.progress("渲染报告", 90)
    ts = time.strftime("%Y-%m-%d-%H%M%S")
    reports = repo / "workspace" / "reports"
    reports.mkdir(parents=True, exist_ok=True)
    report_path = reports / f"cite-match-{ts}.md"
    report_path.write_text(
        citeclaims.render_match_report(verdicts, path.name, ts), encoding="utf-8"
    )
    counts: dict[str, int] = {}
    for v in verdicts:
        counts[v.status] = counts.get(v.status, 0) + 1
    return json.dumps(
        {
            "total": len(verdicts),
            "judges": judges,
            **counts,
            "report": str(report_path),
        },
        ensure_ascii=False,
    )


async def run_cite_expand(
    task: task_pb2.TaskRequest, hub: IntegrationHub, sink: EventSink
) -> str:
    """F6b 扩库：把 .bib 里"实存且有 arXiv 开放获取源"的被引论文抓进库。

    链路：解析 bib → 逐条解析 arXiv 源（resolve_oa_arxiv，bib id 不盲信、
    书目检索兜底）→ arxiv-api download 落 PDF → 复用 F2 解析段（mineru 主/
    docling 备）→ BM25 索引。全程过统一接入层（L0 公开论文），审计免费获得。
    幂等：md 已在库则跳过；重跑安全。
    """
    import citeverify

    raw = task.args["path"]
    path = Path(raw)
    if not path.is_absolute():
        path = Path(__file__).parent.parent / raw
    path = path.resolve()
    if not path.exists():
        raise RuntimeError(f"cite/expand: 文件不存在 {path}")

    entries = citeverify.parse_bib(path)
    if not entries:
        raise RuntimeError(f"cite/expand: {path.name} 解析出 0 条参考文献")
    sink.progress(f"解析出 {len(entries)} 条，逐条解析 arXiv 源", 10)

    fetch = await _cite_fetch(hub, sink, use_scholar=False)
    WORKSPACE_PAPERS.mkdir(parents=True, exist_ok=True)
    expanded: list[dict[str, Any]] = []
    skipped: list[dict[str, str]] = []
    already = 0
    for i, entry in enumerate(entries):
        try:
            arxiv_id, why = await citeverify.resolve_oa_arxiv(entry, fetch)
        except (IntegrationError, citeverify.LookupUnavailable) as e:
            # 批处理语义：单条网络失败不该炸掉整批——记跳过继续，报告里可见
            skipped.append({"key": entry.key, "reason": f"解析源网络失败: {e}"})
            continue
        if arxiv_id is None:
            skipped.append({"key": entry.key, "reason": why})
            continue
        md_path = WORKSPACE_PAPERS / f"{arxiv_id}.md"
        if md_path.exists():
            already += 1
            continue
        pdf_path = WORKSPACE_PAPERS / f"{arxiv_id}.pdf"
        try:
            if not pdf_path.exists():
                await asyncio.sleep(CITE_RATE_LIMIT_SEC)
                res = await hub.invoke(
                    "arxiv-api",
                    "download",
                    {"path": f"/pdf/{arxiv_id}", "dest": str(pdf_path)},
                    sink,
                    data_level="L0",
                )
                if not res.text:  # 404：id 实存但 PDF 不可得（罕见）
                    skipped.append({"key": entry.key, "reason": f"{arxiv_id} PDF 404"})
                    continue
            record = await _parse_pdf_to_md(str(pdf_path), "L0", hub, sink)
            n = index_paper_md(Path(record["md_path"]))
        except (IntegrationError, RuntimeError) as e:
            skipped.append(
                {"key": entry.key, "reason": f"{arxiv_id} 下载/解析失败: {e}"}
            )
            continue
        expanded.append(
            {
                "key": entry.key,
                "arxiv_id": arxiv_id,
                "via": why,
                "engine": record["engine"],
                "chunks": n,
            }
        )
        sink.progress(
            f"入库 {arxiv_id}（{i + 1}/{len(entries)}）",
            10 + 85 * (i + 1) // len(entries),
        )

    ts = time.strftime("%Y-%m-%d-%H%M%S")
    reports = Path(__file__).parent.parent / "workspace" / "reports"
    reports.mkdir(parents=True, exist_ok=True)
    report_path = reports / f"cite-expand-{ts}.md"
    lines = [
        f"# 扩库报告 {ts}",
        "",
        f"- 文献表：{path.name}（{len(entries)} 条）",
        f"- 新入库：{len(expanded)} ｜ 已在库：{already} ｜ 跳过：{len(skipped)}",
        "",
        "## 新入库",
        *[
            f"- `{e['arxiv_id']}` ← {e['key']}（{e['via']}，{e['engine']}）"
            for e in expanded
        ],
        "",
        "## 跳过",
        *[f"- {s['key']}：{s['reason']}" for s in skipped],
    ]
    report_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return json.dumps(
        {
            "total": len(entries),
            "expanded": len(expanded),
            "already": already,
            "skipped": skipped,
            "report": str(report_path),
        },
        ensure_ascii=False,
    )


async def run_scene(
    task: task_pb2.TaskRequest,
    hub: IntegrationHub,
    sink: EventSink,
    audit: audit_pb2_grpc.AuditServiceStub,
    token: str,
) -> str:
    """场景路由。W3：lit-workflow/search + parse/pdf + qa/ask；W4：memory/* + sync/*；W5：trace/* + draw/diagram。"""
    if task.scene == "lit-workflow" and task.action == "search":
        return await run_lit_search(task, hub, sink)
    if task.scene == "parse" and task.action == "pdf":
        return await run_parse_pdf(task, hub, sink)
    if task.scene == "qa" and task.action == "ask":
        return await run_qa_ask(task, hub, sink)
    if task.scene == "memory" and task.action == "write":
        return await run_memory_write(task, hub, sink)
    if task.scene == "memory" and task.action == "recall":
        return await run_memory_recall(task, hub, sink)
    if task.scene == "memory" and task.action == "hygiene-scan":
        return await run_memory_hygiene_scan(task, hub, sink)
    if task.scene == "memory" and task.action == "hygiene-apply":
        return await run_memory_hygiene_apply(task, hub, sink)
    if task.scene == "sync" and task.action == "file-changed":
        return await run_sync_file_changed(task, hub, sink)
    if task.scene == "trace" and task.action == "scan":
        return await run_trace_scan(task, hub, sink)
    if task.scene == "trace" and task.action == "attribute":
        return await run_trace_attribute(task, hub, sink, audit, token)
    if task.scene == "draw" and task.action == "diagram":
        return await run_draw_diagram(task, hub, sink)
    if task.scene == "cite" and task.action == "verify":
        return await run_cite_verify(task, hub, sink)
    if task.scene == "cite" and task.action == "match":
        return await run_cite_match(task, hub, sink)
    if task.scene == "cite" and task.action == "expand":
        return await run_cite_expand(task, hub, sink)
    raise RuntimeError(f"unknown scene/action: {task.scene}/{task.action}")


async def main() -> None:
    logging.basicConfig(
        level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s"
    )
    # OTel：JSONL 导出（§9 初期形态）；span 与控制面同 trace
    init_tracer(os.environ.get("DESK_TRACE_PATH", "../data/traces-ap.jsonl"))

    redis_addr = os.environ.get("REDIS_ADDR", "127.0.0.1:6379")
    grpc_addr = os.environ.get("DESK_GRPC_ADDR", "127.0.0.1:50051")
    secret = os.environ["DESK_JWT_SECRET"]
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

    # 大结果消息（trace/scan 万级条目 result_json 实测 12MB）——双侧对齐 64MB
    channel = grpc.aio.insecure_channel(
        grpc_addr,
        options=[
            ("grpc.max_receive_message_length", 64 << 20),
            ("grpc.max_send_message_length", 64 << 20),
        ],
    )
    stub = event_pb2_grpc.EventServiceStub(channel)
    audit_stub = audit_pb2_grpc.AuditServiceStub(channel)  # #27 溯源只读查询通道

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
                            result = await run_scene(task, hub, sink, audit_stub, token)
                            sink.lifecycle(
                                "DONE", f"{len(result)} bytes result", result
                            )
                        except (
                            Exception
                        ) as e:  # issue #48 ③：兜底就是故意全捕，进程活着优先
                            logger.exception("task %s failed", task.task_id)
                            task_span.set_attribute("error", True)
                            sink.lifecycle("FAILED", str(e)[:200])
                    # issue #48 ③：flush 失败不得杀死 worker—— RESOURCE_EXHAUSTED
                    # 等异常曾经让进程整个死亡、任务卡非终态、消息重投形成崩溃循环。
                    # 记录错误后照常 ACK：该任务的事件记为丢失，进程活着服务下一个
                    try:
                        received = await sink.flush(stub, token)
                        logger.info(
                            "task %s: %d events acknowledged", task.task_id, received
                        )
                    except Exception as e:  # noqa: BLE001  # issue #48 ③：兜底就是故意全捕，进程活着优先
                        logger.error(
                            "task %s: event flush failed (%d events lost): %s",
                            task.task_id,
                            len(sink.events),
                            e,
                        )
                        sink.events.clear()
                    await r.xack(STREAM, GROUP, msg_id)  # ACK 在上报之后
    finally:
        await hub.close()
        await r.aclose()


if __name__ == "__main__":
    asyncio.run(main())
