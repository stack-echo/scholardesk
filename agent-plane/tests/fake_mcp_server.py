"""测试用假 MCP server：最小 stdio JSON-RPC 实现（MCP stdio = 换行分隔 JSON）。

工具集：
- echo：返回入参
- crash：立即自杀（模拟子进程崩溃）
- sleep：睡 10s（配合客户端短超时测试超时路径）
"""

import json
import os
import sys
import time


def reply(req_id, result):
    sys.stdout.write(
        json.dumps({"jsonrpc": "2.0", "id": req_id, "result": result}) + "\n"
    )
    sys.stdout.flush()


def main():
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        msg = json.loads(line)
        method = msg.get("method")
        req_id = msg.get("id")

        if method == "initialize":
            reply(
                req_id,
                {
                    "protocolVersion": msg["params"]["protocolVersion"],
                    "capabilities": {"tools": {}},
                    "serverInfo": {"name": "fake-mcp", "version": "0.1.0"},
                },
            )
        elif method == "notifications/initialized":
            pass  # 通知无响应
        elif method == "tools/list":
            reply(
                req_id,
                {
                    "tools": [
                        {
                            "name": "echo",
                            "description": "回显",
                            "inputSchema": {"type": "object"},
                        },
                        {
                            "name": "crash",
                            "description": "自杀",
                            "inputSchema": {"type": "object"},
                        },
                        {
                            "name": "sleep",
                            "description": "睡眠",
                            "inputSchema": {"type": "object"},
                        },
                    ]
                },
            )
        elif method == "tools/call":
            name = msg["params"]["name"]
            if name == "echo":
                text = json.dumps(msg["params"].get("arguments", {}))
                reply(
                    req_id,
                    {"content": [{"type": "text", "text": text}], "isError": False},
                )
            elif name == "crash":
                os._exit(1)  # 模拟崩溃：进程直接死
            elif name == "sleep":
                time.sleep(10)
                reply(
                    req_id,
                    {"content": [{"type": "text", "text": "slept"}], "isError": False},
                )
            elif name == "search_papers":
                # F1 夹具：镜像 arxiv-mcp 真实格式 {"papers": [...]}，authors 为列表
                reply(
                    req_id,
                    {
                        "content": [
                            {
                                "type": "text",
                                "text": json.dumps(
                                    {
                                        "papers": [
                                            {
                                                "id": "2401.00001",
                                                "title": "Graph RAG Survey",
                                                "authors": ["A", "B"],
                                            },
                                            {
                                                "id": "2402.00002",
                                                "title": "RAG Bench",
                                                "authors": ["C"],
                                            },
                                            {
                                                "id": "2403.00003",
                                                "title": "Trace Everything",
                                                "authors": ["D", "E"],
                                            },
                                        ]
                                    }
                                ),
                            }
                        ],
                        "isError": False,
                    },
                )
            elif name in ("download_paper", "read_paper"):
                reply(
                    req_id,
                    {
                        "content": [{"type": "text", "text": f"{name} ok"}],
                        "isError": False,
                    },
                )
            elif name == "fail":
                # 结果级错误：MCP 调用成功但 isError=True（arxiv-mcp 的 HTTP 403 就是这种形态）
                reply(
                    req_id,
                    {
                        "content": [{"type": "text", "text": "Tool error: HTTP 403"}],
                        "isError": True,
                    },
                )
            else:
                # 未知工具：按协议返回 JSON-RPC 错误（客户端应抛 MCPError 而非重连）
                sys.stdout.write(
                    json.dumps(
                        {
                            "jsonrpc": "2.0",
                            "id": req_id,
                            "error": {
                                "code": -32602,
                                "message": f"unknown tool: {name}",
                            },
                        }
                    )
                    + "\n"
                )
                sys.stdout.flush()
        elif req_id is not None:
            reply(req_id, {})


if __name__ == "__main__":
    main()
