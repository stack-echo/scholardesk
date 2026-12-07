"""统一接入层测试（设计文档 §10.3）：invoke 四件事 + 降级链 + CLI 适配器。

不依赖真实集成：MCP 用 fake_mcp_server，CLI 用 fake_cli.py（python 脚本扮演）。
"""

import asyncio
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent.parent))

from integrations import (
    CallResult,
    CLIIntegration,
    DataLevelViolation,
    IntegrationError,
    IntegrationHub,
)
from worker import EventSink

FAKE_SERVER = Path(__file__).parent / "fake_mcp_server.py"
FAKE_CLI = Path(__file__).parent / "fake_cli.py"

MCP_ENTRY = f"""  - name: arxiv-mcp
    kind: mcp
    status: enabled
    data_level_max: L0
    command: "{sys.executable} {FAKE_SERVER}"
"""


def make_hub(tmp_path: Path, entries: str) -> IntegrationHub:
    registry = tmp_path / "integrations.yaml"
    registry.write_text("integrations:\n" + entries)
    return IntegrationHub(registry)


def run(coro):
    return asyncio.run(coro)


def tool_events(sink):
    return [e for e in sink.events if e.WhichOneof("payload") == "tool_call"]


# ---- invoke 四件事 ----


def test_invoke_data_level_denied_is_audited(tmp_path):
    """越级拒绝：不调用工具，且拒绝本身落审计事件（§14，判据②流量）。"""

    async def main():
        hub = make_hub(tmp_path, MCP_ENTRY)
        sink = EventSink("t", "tr")
        with pytest.raises(DataLevelViolation):
            await hub.invoke("arxiv-mcp", "search_papers", {}, sink, data_level="L1")
        events = tool_events(sink)
        assert len(events) == 1
        assert events[0].tool_call.success is False
        assert "data_level denied" in events[0].tool_call.error

    run(main())


def test_invoke_success_audit_and_result(tmp_path):
    """成功路径：调用出活 + 审计事件成功 + 时长记录。"""

    async def main():
        hub = make_hub(tmp_path, MCP_ENTRY)
        try:
            sink = EventSink("t", "tr")
            res = await hub.invoke(
                "arxiv-mcp", "search_papers", {"query": "q"}, sink, data_level="L0"
            )
            assert res.integration == "arxiv-mcp"
            assert res.degraded_from is None
            assert res.duration_ms >= 0
            events = tool_events(sink)
            assert len(events) == 1 and events[0].tool_call.success
        finally:
            await hub.close()

    run(main())


def test_result_level_error_raises(tmp_path):
    """结果级错误（isError=True）必须被识别：真实场景里 arxiv-mcp 的 403 就是这种形态。"""

    async def main():
        hub = make_hub(tmp_path, MCP_ENTRY)
        try:
            sink = EventSink("t", "tr")
            with pytest.raises(IntegrationError, match="HTTP 403"):
                await hub.invoke("arxiv-mcp", "fail", {}, sink)
            events = tool_events(sink)
            assert events[0].tool_call.success is False
            assert "403" in events[0].tool_call.error
        finally:
            await hub.close()

    run(main())


def test_invoke_status_not_enabled_rejected(tmp_path):
    hub = make_hub(
        tmp_path,
        "  - name: x\n    kind: cli\n    status: trial\n    command: true\n",
    )
    with pytest.raises(IntegrationError, match="status=trial"):
        hub.entry("x")


# ---- 降级链 ----


def test_fallback_on_failure(tmp_path):
    """主工具失败 → 自动转 fallback，审计记 degraded: a→b，结果标 degraded_from。"""
    entries = (
        "  - name: mineru\n"
        "    kind: cli\n"
        "    status: enabled\n"
        "    fallback: docling\n"
        f'    command: "{sys.executable} {FAKE_CLI} fail"\n'
        "  - name: docling\n"
        "    kind: cli\n"
        "    status: enabled\n"
        f'    command: "{sys.executable} {FAKE_CLI} ok"\n'
    )

    async def main():
        hub = make_hub(tmp_path, entries)
        sink = EventSink("t", "tr")
        res = await hub.invoke("mineru", "parse", {"input": "a.pdf"}, sink)
        assert res.integration == "docling"
        assert res.degraded_from == "mineru"
        assert res.text.startswith("OK")
        events = tool_events(sink)
        assert len(events) == 2  # 失败一条 + 降级成功一条
        assert events[0].tool_call.success is False
        assert "degrading to docling" in events[0].tool_call.error
        assert events[1].tool_call.success is True
        assert "degraded: mineru->docling" in events[1].tool_call.input_summary

    run(main())


def test_no_fallback_raises(tmp_path):
    entries = (
        "  - name: mineru\n"
        "    kind: cli\n"
        "    status: enabled\n"
        f'    command: "{sys.executable} {FAKE_CLI} fail"\n'
    )

    async def main():
        hub = make_hub(tmp_path, entries)
        sink = EventSink("t", "tr")
        with pytest.raises(IntegrationError, match="exited 3"):
            await hub.invoke("mineru", "parse", {"input": "a.pdf"}, sink)
        assert tool_events(sink)[0].tool_call.success is False

    run(main())


# ---- CLI 适配器 ----


def test_cli_template_render_and_output(tmp_path):
    """命令模板渲染 + 返回码检查 + stdout 回收。"""
    entries = (
        "  - name: fake-cli\n"
        "    kind: cli\n"
        "    status: enabled\n"
        f'    command: "{sys.executable} {FAKE_CLI} ok {{input}} {{output}}"\n'
    )

    async def main():
        hub = make_hub(tmp_path, entries)
        sink = EventSink("t", "tr")
        res = await hub.invoke(
            "fake-cli", "parse", {"input": "in.pdf", "output": "outdir"}, sink
        )
        assert "in.pdf" in res.text and "outdir" in res.text

    run(main())


def test_cli_forbidden_args_blocked_before_spawn(tmp_path):
    """forbid_args 在渲染后逐 token 拦截——mineru --remote 出口封死机制。"""
    entry = {
        "name": "mineru",
        "kind": "cli",
        "status": "enabled",
        "command": "mineru parse {input} -p all -o {output}",
        "forbid_args": ["--remote"],
    }
    cli = CLIIntegration(entry)
    with pytest.raises(IntegrationError, match="forbidden args"):
        cli.render({"input": "a.pdf --remote", "output": "out"})


def test_cli_timeout(tmp_path):
    entries = (
        "  - name: slow\n"
        "    kind: cli\n"
        "    status: enabled\n"
        "    timeout_sec: 1\n"
        f'    command: "{sys.executable} {FAKE_CLI} sleep"\n'
    )

    async def main():
        hub = make_hub(tmp_path, entries)
        sink = EventSink("t", "tr")
        with pytest.raises(IntegrationError, match="timed out"):
            await hub.invoke("slow", "run", {}, sink)

    run(main())


def test_cli_health_check_binary_lookup():
    ok = CLIIntegration({"name": "x", "command": f"{sys.executable} --version"})
    bad = CLIIntegration({"name": "y", "command": "definitely-not-a-binary-xyz parse"})
    assert run(ok.health_check()) is True
    assert run(bad.health_check()) is False


def test_cli_env_injection_with_var_expansion(tmp_path, monkeypatch):
    """注册表 env 注入子进程环境，${VAR} 从 worker 环境展开——密钥不落 yaml。"""
    monkeypatch.setenv("PB_TEST_KEY", "secret-value-123")
    entries = (
        "  - name: env-cli\n"
        "    kind: cli\n"
        "    status: enabled\n"
        f'    command: "{sys.executable} {FAKE_CLI} env PB_TEST_KEY PB_STATIC"\n'
        "    env:\n"
        '      PB_TEST_KEY: "${PB_TEST_KEY}"\n'
        '      PB_STATIC: "static-value"\n'
    )

    async def main():
        hub = make_hub(tmp_path, entries)
        sink = EventSink("t", "tr")
        res = await hub.invoke("env-cli", "gen", {}, sink)
        assert "secret-value-123" in res.text and "static-value" in res.text

    run(main())


def test_token_usage_reports_registry_model_id(tmp_path, monkeypatch):
    """token_usage 事件的模型名必须是注册表 model id（deepseek-chat），
    而非集成名（deepseek）——控制面定价表按 model id 匹配，错位则静默 0 价。"""
    import integrations as integ

    entries = (
        "  - name: deepseek\n"
        "    kind: api\n"
        "    status: enabled\n"
        "    data_level_max: L0\n"
        '    base_url: "https://fake.local"\n'
        "    model: deepseek-chat\n"
        "    api_key_env: FAKE_KEY\n"
    )
    monkeypatch.setenv("FAKE_KEY", "sk-fake")

    async def fake_call(self, tool, args):
        return CallResult("ok", (100, 20))

    monkeypatch.setattr(integ.APIIntegration, "call", fake_call)

    async def main():
        hub = make_hub(tmp_path, entries)
        sink = EventSink("t", "tr")
        await hub.invoke(
            "deepseek",
            "chat",
            {"messages": [{"role": "user", "content": "hi"}]},
            sink,
        )
        usage_events = [
            e for e in sink.events if e.WhichOneof("payload") == "token_usage"
        ]
        assert len(usage_events) == 1
        assert usage_events[0].token_usage.model == "deepseek-chat"

    run(main())
