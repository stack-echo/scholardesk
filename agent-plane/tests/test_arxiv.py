"""quickstart_arxiv 的确定性单测：罐装 Atom XML，零网络零 LLM（L0 级，CI 常跑）。"""

from quickstart_arxiv import parse_arxiv_feed

CANNED_FEED = b"""<?xml version="1.0" encoding="UTF-8"?>
<feed xmlns="http://www.w3.org/2005/Atom">
  <entry>
    <id>http://arxiv.org/abs/2501.13958v3</id>
    <title> A Survey of Graph   Retrieval-Augmented Generation </title>
    <published>2025-01-21T00:00:00Z</published>
    <summary> Graph RAG survey\n  with newline. </summary>
  </entry>
  <entry>
    <id>http://arxiv.org/abs/2501.00309v2</id>
    <title>Retrieval-Augmented Generation with Graphs</title>
    <published>2024-12-31T00:00:00Z</published>
    <summary>Framework survey.</summary>
  </entry>
</feed>
"""

EMPTY_FEED = b"""<?xml version="1.0" encoding="UTF-8"?>
<feed xmlns="http://www.w3.org/2005/Atom"></feed>
"""


def test_parse_basic_fields():
    out = parse_arxiv_feed(CANNED_FEED)
    assert "A Survey of Graph Retrieval-Augmented Generation" in out  # 空白已归一化
    assert "http://arxiv.org/abs/2501.13958v3" in out
    assert "(2025-01-21)" in out


def test_parse_max_results():
    out = parse_arxiv_feed(CANNED_FEED, max_results=1)
    assert out.count("http://arxiv.org") == 1


def test_parse_empty():
    assert parse_arxiv_feed(EMPTY_FEED) == "no results"
