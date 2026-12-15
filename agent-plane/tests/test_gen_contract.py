"""契约冒烟测试：生成的 gRPC 桩代码可导入、关键消息字段与冻结契约一致（技术设计 §4）。"""

from desk.v1 import audit_pb2, event_pb2, task_pb2


def test_task_request_frozen_fields():
    req = task_pb2.TaskRequest(
        task_id="01JXXX",
        scene="lit-workflow",
        action="search",
        args={"query": "graph rag"},
        token_budget=10000,
    )
    assert req.scene == "lit-workflow"
    assert req.token_budget == 10000


def test_event_oneof_payload():
    ev = event_pb2.Event(
        event_id="e1",
        task_id="t1",
        trace_id="tr1",
        at=1,
        token_usage=event_pb2.TokenUsageEvent(
            model="deepseek-chat", input_tokens=10, output_tokens=5
        ),
    )
    assert ev.WhichOneof("payload") == "token_usage"
    assert ev.token_usage.model == "deepseek-chat"


def test_trace_query_roundtrip():
    q = audit_pb2.TraceQuery(artifact="table2.tex", locator="row3,col2")
    assert q.locator == "row3,col2"


def test_task_state_enum_values():
    assert task_pb2.TaskStatus.PENDING == 0
    assert task_pb2.TaskStatus.CANCELLED == 4
