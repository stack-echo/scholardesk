"""W1 验收（技术设计 §12 W1-5）：能调用 arXiv 工具的最小 agent。

- 底座：deepagents 0.7.x（版本锁在 uv.lock，ADR-003）
- 模型：deepseek-chat（被测系统默认便宜模型，评测设计 v1.3）
- 数据分级：arXiv 检索词视为 L0 公开信息（设计文档 §14，arxiv-mcp 的 data_level_max=L0）
- 确定性下沉示例：检索本身是纯 API 调用（零 token），LLM 只做筛选与表述
"""

import os
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from pathlib import Path

from deepagents import create_deep_agent


def load_env() -> None:
    """加载仓库根目录 .env（密钥只走环境变量，技术设计 §8）。"""
    env_file = Path(__file__).resolve().parent.parent / ".env"
    if not env_file.exists():
        return
    for line in env_file.read_text().splitlines():
        if "=" in line and not line.startswith("#"):
            k, v = line.split("=", 1)
            os.environ.setdefault(k.strip(), v.strip())
    os.environ.setdefault("OPENAI_BASE_URL", "https://api.deepseek.com")
    os.environ.setdefault("OPENAI_API_KEY", os.environ.get("DEEPSEEK_API_KEY", ""))


ATOM = "{http://www.w3.org/2005/Atom}"


def parse_arxiv_feed(xml_bytes: bytes, max_results: int = 5) -> str:
    """解析 arXiv Atom 响应为可读列表。纯函数，零网络零 LLM，可单测。"""
    root = ET.fromstring(xml_bytes)
    items = []
    for e in root.findall(f"{ATOM}entry")[:max_results]:
        title = " ".join(e.findtext(f"{ATOM}title", "").split())
        link = e.findtext(f"{ATOM}id", "")
        published = e.findtext(f"{ATOM}published", "")[:10]
        summary = " ".join(e.findtext(f"{ATOM}summary", "").split())[:300]
        items.append(f"- {title} ({published})\n  {link}\n  {summary}...")
    return "\n".join(items) or "no results"


def arxiv_search(query: str, max_results: int = 5) -> str:
    """Search arXiv for papers matching the query. Returns title, date, link and summary for each result."""
    url = "https://export.arxiv.org/api/query?" + urllib.parse.urlencode(
        {
            "search_query": f"all:{query}",
            "start": 0,
            "max_results": max_results,
            "sortBy": "relevance",
        }
    )
    with urllib.request.urlopen(url, timeout=30) as r:
        return parse_arxiv_feed(r.read(), max_results)


def build_agent():
    """构建最小 agent（先 load_env 再调用；import 本模块不触发任何外部依赖）。"""
    load_env()
    return create_deep_agent(
        model="openai:deepseek-chat",
        tools=[arxiv_search],
        system_prompt=(
            "你是科研工作台的文献助手。需要找论文时调用 arxiv_search 工具，"
            "用中文回答，给出论文标题、日期与 arXiv 链接。"
        ),
    )


if __name__ == "__main__":
    agent = build_agent()
    result = agent.invoke(
        {
            "messages": [
                {
                    "role": "user",
                    "content": "帮我找关于 graph RAG 综述的论文，列出 3 篇候选，附上日期和链接",
                }
            ]
        }
    )
    print(result["messages"][-1].content)
