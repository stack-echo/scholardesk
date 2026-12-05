"""agent 面 OTel 埋点（与控制面 telemetry 包镜像）。

形态：JSONL 文件导出（技术设计 §9 允许的初期形态；OTel collector 后续可选）。
穿通纪律：task.trace_id（32-hex，gateway 产生）作为远端父上下文的 trace 根，
worker 的 task/tool span 都是它的下游——同一条 trace 跨进程。
"""

from __future__ import annotations

import json
import os
import random

from opentelemetry import trace
from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SpanExporter, SpanExportResult
from opentelemetry.trace import SpanContext, TraceFlags

TRACE_ID_HEX_LEN = 32


class JsonlSpanExporter(SpanExporter):
    """span 以 JSONL 追加写文件（每行一个 span）。"""

    def __init__(self, path: str) -> None:
        # 长驻 exporter 持有句柄至 shutdown()，不能用 with
        self._f = open(path, "a", encoding="utf-8")  # noqa: SIM115

    def export(self, spans) -> SpanExportResult:
        for s in spans:
            self._f.write(
                json.dumps(
                    {
                        "name": s.name,
                        "trace_id": format(s.context.trace_id, "032x"),
                        "span_id": format(s.context.span_id, "016x"),
                        "parent_span_id": (
                            format(s.parent.span_id, "016x") if s.parent else None
                        ),
                        "start": s.start_time,
                        "end": s.end_time,
                        "attrs": dict(s.attributes or {}),
                    }
                )
                + "\n"
            )
        self._f.flush()
        return SpanExportResult.SUCCESS

    def shutdown(self) -> None:
        self._f.close()


def init_tracer(path: str, service: str = "agent-plane") -> TracerProvider:
    """初始化全局 TracerProvider（SimpleSpanProcessor 同步导出，量小够用）。"""
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    provider = TracerProvider(resource=Resource({"service.name": service}))
    from opentelemetry.sdk.trace.export import SimpleSpanProcessor

    provider.add_span_processor(SimpleSpanProcessor(JsonlSpanExporter(path)))
    trace.set_tracer_provider(provider)
    return provider


def new_trace_id() -> str:
    """OTel 兼容 32-hex trace_id。"""
    return f"{random.getrandbits(128):032x}"


def is_valid_trace_id(s: str) -> bool:
    if len(s) != TRACE_ID_HEX_LEN:
        return False
    try:
        int(s, 16)
        return True
    except ValueError:
        return False


def remote_parent_ctx(trace_id_hex: str):
    """以 gateway 产生的 trace_id 构造远端父上下文（跨进程穿通的关键）。
    非法输入返回 None（降级为无父 span，不阻断业务）。
    """
    if not is_valid_trace_id(trace_id_hex):
        return None
    sc = SpanContext(
        trace_id=int(trace_id_hex, 16),
        span_id=random.getrandbits(64),
        is_remote=True,
        trace_flags=TraceFlags(TraceFlags.SAMPLED),
    )
    return trace.set_span_in_context(trace.NonRecordingSpan(sc))
