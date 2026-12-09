"""F6a 引用存在性核验测试（issue #32，ADR-007）。

网络层以注入的假 fetch 替代；解析与响应解析用真实样本字符串。
"""

import asyncio
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent.parent))

import citeverify
from citeverify import RefEntry

# ---- 样本 ----

BIB_SAMPLE = """
@inproceedings{vaswani2017attention,
  title     = {Attention is all you need},
  author    = {Vaswani, Ashish and Shazeer, Noam and Parmar, Niki},
  year      = {2017},
  booktitle = {Advances in Neural Information Processing Systems}
}
@article{fake2024,
  title   = {Quantum Entanglement Improves Gradient Descent},
  author  = {Smith, John and Doe, Jane},
  year    = {2024},
  journal = {Journal of Fictional ML}
}
@misc{clipeprint,
  title         = {Learning transferable visual models from natural language supervision},
  author        = {Radford, Alec and Kim, Jong Wook},
  year          = {2021},
  eprint        = {2103.00020},
  archiveprefix = {arXiv}
}
@article{withdoi,
  title   = {Deep residual learning for image recognition},
  author  = {He, Kaiming and Zhang, Xiangyu},
  year    = {2016},
  journal = {CVPR},
  doi     = {10.1109/CVPR.2016.90}
}
"""

BIBITEM_SAMPLE = r"""
\begin{thebibliography}{10}
\bibitem{vaswani2017}
Ashish Vaswani, Noam Shazeer, Niki Parmar.
\emph{Attention is all you need.}
In Advances in Neural Information Processing Systems, 2017.

\bibitem{radford2021}
Alec Radford, Jong Wook Kim, et al.
Learning transferable visual models from natural language supervision.
In ICML, 2021. arXiv:2103.00020.
\end{thebibliography}
"""

CROSSREF_ITEMS = {
    "message": {
        "items": [
            {
                "title": ["Attention Is All You Need"],
                "author": [
                    {"family": "Vaswani", "given": "Ashish"},
                    {"family": "Shazeer", "given": "Noam"},
                ],
                "issued": {"date-parts": [[2017]]},
                "DOI": "10.5555/3295222.3295349",
            },
            {
                "title": ["Totally unrelated survey on databases"],
                "author": [{"family": "Miller", "given": "X"}],
                "issued": {"date-parts": [[2001]]},
                "DOI": "10.0000/xyz",
            },
        ]
    }
}

ARXIV_FEED = """<?xml version="1.0" encoding="UTF-8"?>
<feed xmlns="http://www.w3.org/2005/Atom">
  <entry>
    <id>http://arxiv.org/abs/2103.00020v3</id>
    <title>Learning Transferable Visual Models From Natural Language Supervision</title>
    <published>2021-02-26T00:00:00Z</published>
    <author><name>Alec Radford</name></author>
    <author><name>Jong Wook Kim</name></author>
  </entry>
</feed>
"""

CROSSREF_WORK = {
    "message": {
        "title": ["Deep residual learning for image recognition"],
        "author": [{"family": "He", "given": "Kaiming"}],
        "issued": {"date-parts": [[2016]]},
        "DOI": "10.1109/CVPR.2016.90",
    }
}


# ---- 解析 ----


def test_parse_bib_fields(tmp_path):
    p = tmp_path / "refs.bib"
    p.write_text(BIB_SAMPLE)
    entries = {e.key: e for e in citeverify.parse_bib(p)}
    assert len(entries) == 4
    v = entries["vaswani2017attention"]
    assert v.title == "Attention is all you need"
    assert v.authors[0] == "Vaswani"
    assert v.year == 2017
    assert v.venue.startswith("Advances")
    c = entries["clipeprint"]
    assert c.arxiv_id == "2103.00020"
    d = entries["withdoi"]
    assert d.doi == "10.1109/CVPR.2016.90"


def test_parse_bibitems(tmp_path):
    p = tmp_path / "main.tex"
    p.write_text(BIBITEM_SAMPLE)
    entries = citeverify.parse_bibitems(p)
    assert len(entries) == 2
    e = entries[0]
    assert e.key == "vaswani2017"
    assert "Attention is all you need" in e.title
    assert e.year == 2017
    assert entries[1].arxiv_id == "2103.00020"


def test_parse_bibitems_no_bibliography(tmp_path):
    p = tmp_path / "main.tex"
    p.write_text("\\section{Intro} nothing here")
    assert citeverify.parse_bibitems(p) == []


# ---- 比对 ----


def test_title_similarity_normalization():
    assert citeverify.title_similarity(
        "Attention is All You Need!", "{attention} is all you need"
    ) == pytest.approx(1.0)
    assert citeverify.title_similarity("The cat", "cat") > 0.95
    assert citeverify.title_similarity("alpha beta", "gamma delta") < 0.4


def test_classify_verified():
    e = RefEntry("k", "Attention is all you need", ["Vaswani"], 2017, "NeurIPS")
    v = citeverify.classify(
        e, "crossref", "10.5555/x", "Attention Is All You Need", ["Vaswani"], 2017
    )
    assert v.status == "verified"
    assert v.evidence_id == "10.5555/x"


def test_classify_mismatch_year():
    """找得到文献但年份矛盾 → 信息错配，不是编造也不是实存。"""
    e = RefEntry("k", "Attention is all you need", ["Vaswani"], 2014, "")
    v = citeverify.classify(
        e, "crossref", "10.5555/x", "Attention Is All You Need", ["Vaswani"], 2017
    )
    assert v.status == "mismatch"
    assert any("2014→2017" in n for n in v.notes)


def test_classify_fabricated_low_sim():
    e = RefEntry(
        "k", "Quantum Entanglement Improves Gradient Descent", ["Smith"], 2024, ""
    )
    v = citeverify.classify(
        e, "crossref", "", "Totally unrelated survey on databases", ["Miller"], 2001
    )
    assert v.status == "fabricated"


# ---- 响应解析 ----


def test_parse_crossref_items():
    import json

    items = citeverify.parse_crossref_items(json.dumps(CROSSREF_ITEMS))
    assert len(items) == 2
    assert items[0]["families"][0] == "Vaswani"
    assert items[0]["year"] == 2017
    assert items[0]["doi"] == "10.5555/3295222.3295349"


def test_parse_crossref_work():
    import json

    items = citeverify.parse_crossref_work(json.dumps(CROSSREF_WORK))
    assert len(items) == 1
    assert items[0]["title"] == "Deep residual learning for image recognition"


def test_parse_arxiv_feed():
    items = citeverify.parse_arxiv_feed(ARXIV_FEED)
    assert len(items) == 1
    assert items[0]["arxiv_id"] == "2103.00020"
    assert items[0]["families"] == ["Radford", "Kim"]
    assert items[0]["year"] == 2021


# ---- 核验编排（假 fetch） ----


def _fake_fetch_factory(routes: dict):
    """routes: (kind, key) -> (evidence_id, candidates)。key=doi/arxiv_id/title。"""

    async def fetch(kind: str, entry: RefEntry):
        if kind == "doi":
            return routes.get(("doi", entry.doi), (entry.doi, []))
        if kind == "arxiv":
            return routes.get(("arxiv", entry.arxiv_id), (entry.arxiv_id, []))
        return routes.get(("crossref", entry.title), ("", []))

    return fetch


def test_verify_entry_prefers_doi():
    asyncio.run(_test_verify_entry_prefers_doi())


async def _test_verify_entry_prefers_doi():
    e = RefEntry(
        "k",
        "Deep residual learning for image recognition",
        ["He"],
        2016,
        "",
        doi="10.1109/CVPR.2016.90",
    )
    fetch = _fake_fetch_factory(
        {
            ("doi", "10.1109/CVPR.2016.90"): (
                "10.1109/CVPR.2016.90",
                citeverify.parse_crossref_work(__import__("json").dumps(CROSSREF_WORK)),
            )
        }
    )
    v = await citeverify.verify_entry(e, fetch)
    assert v.status == "verified"
    assert v.source == "doi"


def test_verify_entry_arxiv_route():
    asyncio.run(_test_verify_entry_arxiv_route())


async def _test_verify_entry_arxiv_route():
    e = RefEntry(
        "k",
        "Learning transferable visual models from natural language supervision",
        ["Radford"],
        2021,
        "",
        arxiv_id="2103.00020",
    )
    fetch = _fake_fetch_factory(
        {
            ("arxiv", "2103.00020"): (
                "2103.00020",
                citeverify.parse_arxiv_feed(ARXIV_FEED),
            )
        }
    )
    v = await citeverify.verify_entry(e, fetch)
    assert v.status == "verified"
    assert v.source == "arxiv"


def test_verify_entry_fabricated_no_candidate():
    asyncio.run(_test_verify_entry_fabricated_no_candidate())


async def _test_verify_entry_fabricated_no_candidate():
    e = RefEntry(
        "k", "Quantum Entanglement Improves Gradient Descent", ["Smith"], 2024, ""
    )
    fetch = _fake_fetch_factory(
        {
            ("crossref", e.title): (
                "",
                citeverify.parse_crossref_items(
                    __import__("json").dumps(CROSSREF_ITEMS)
                ),
            )
        }
    )
    v = await citeverify.verify_entry(e, fetch)
    assert v.status == "fabricated"
    assert v.title_sim < 0.70


def test_verify_entry_unparseable_no_fetch():
    asyncio.run(_test_verify_entry_unparseable_no_fetch())


async def _test_verify_entry_unparseable_no_fetch():
    e = RefEntry("k", "", ["X"], 2020, "", parse_note="缺 title 字段")

    async def boom(kind, entry):  # 不允许发起任何查询
        raise AssertionError("unparseable 条目不应触发网络")

    v = await citeverify.verify_entry(e, boom)
    assert v.status == "unparseable"


# ---- 报告 ----


def test_render_report_counts(tmp_path):
    p = tmp_path / "r.bib"
    p.write_text(BIB_SAMPLE)
    entries = citeverify.parse_bib(p)
    verdicts = [
        citeverify.Verdict(entries[0], "verified", "crossref", "10.5555/x"),
        citeverify.Verdict(entries[1], "fabricated", notes=["权威库查无此条"]),
        citeverify.Verdict(
            entries[2],
            "mismatch",
            matched_title="Some paper",
            title_sim=0.87,
            notes=["年份 2021→2019"],
        ),
        citeverify.Verdict(entries[3], "unparseable", notes=["缺 title 字段"]),
    ]
    md = citeverify.render_report(verdicts, "r.bib", "2026-12-09-120000")
    assert "实存：1 ｜ 信息错配：1 ｜ 疑似编造：1 ｜ 解析不全：1" in md
    assert "判定口径：零 LLM 纯确定性" in md
    assert "10.5555/x" in md


def test_candidate_score_prefers_original_over_reprint():
    """试用实测（2026-12-09）：CrossRef 对 Attention is all you need 的 top 命中
    是 2025 年衍生版本（标题逐字相同、年份错）——候选排序必须作者/年份印证，
    否则真文献误判信息错配。"""
    e = RefEntry("k", "Attention is all you need", ["Vaswani"], 2017, "NeurIPS")
    reprint = {
        "title": "Attention Is All You Need",
        "families": ["Ghost"],
        "year": 2025,
        "doi": "10.65215/r5bs2d54",
    }
    original = {
        "title": "Attention is All you Need",
        "families": ["Vaswani"],
        "year": 2017,
        "doi": "10.5555/3295222.3295349",
    }
    assert citeverify._candidate_score(e, original) > citeverify._candidate_score(
        e, reprint
    )


def test_surnames_match_dirty_family_data():
    """冒烟实测（2026-12-09）：CrossRef 存在家族名为 '-' 的脏数据，
    连字符展开后 split 为空列表 → IndexError。空安全。"""
    assert citeverify._surnames_match(["Vaswani"], ["-"]) is False
    assert citeverify._surnames_match(["Vaswani"], [""]) is False
    assert citeverify._surnames_match(["Vaswani"], ["vaswani"]) is True


def test_parse_openalex_items():
    import json

    payload = {
        "results": [
            {
                "display_name": "BLIP: Bootstrapping Language-Image Pre-training for "
                "Unified Vision-Language Understanding and Generation",
                "publication_year": 2022,
                "doi": None,
                "id": "https://openalex.org/W3993040440",
                "authorships": [
                    {"author": {"display_name": "Junnan Li"}},
                    {"author": {"display_name": "Dongxu Li"}},
                ],
            }
        ]
    }
    items = citeverify.parse_openalex_items(json.dumps(payload))
    assert len(items) == 1
    assert items[0]["families"] == ["Li", "Li"]
    assert items[0]["year"] == 2022
    assert items[0]["doi"] == "https://openalex.org/W3993040440"


def test_verify_arxiv_id_points_to_other_paper_falls_back():
    """冒烟实测（2026-12-09）：bib 的 arXiv id 抄错（KG-BERT 写成 1902.02571，
    实际指向泥炭地论文）——ID 路由标题不符 → 回退书目检索 → 信息错配而非编造。"""
    e = RefEntry(
        "k",
        "KG-BERT: BERT for Knowledge Graph Completion",
        ["Yao"],
        2019,
        "",
        arxiv_id="1902.02571",
    )
    peatland = {
        "title": "Quantitative analysis of self-organized patterns in "
        "ombrotrophic peatlands",
        "families": ["Baird"],
        "year": 2019,
        "arxiv_id": "1902.02571",
    }
    real = {
        "title": "KG-BERT: BERT for Knowledge Graph Completion",
        "families": ["Yao"],
        "year": 2019,
        "doi": "10.48550/arXiv.1909.03193",
    }

    async def fetch(kind, entry):
        if kind == "arxiv":
            return entry.arxiv_id, [peatland]
        return "", [real]

    v = asyncio.run(citeverify.verify_entry(e, fetch))
    assert v.status == "mismatch"
    assert "指向" in v.notes[0]


def test_verify_arxiv_id_wrong_and_title_absent_is_fabricated():
    """ID 指向他文 + 标题检索也查无 → 疑似编造（两路证据都空）。"""
    e = RefEntry(
        "k",
        "Totally Fake Paper on Quantum NLP",
        ["Zzz"],
        2024,
        "",
        arxiv_id="1902.02571",
    )
    peatland = {
        "title": "Quantitative analysis of self-organized patterns",
        "families": ["Baird"],
        "year": 2019,
        "arxiv_id": "1902.02571",
    }
    unrelated = {
        "title": "Some database survey",
        "families": ["Miller"],
        "year": 2001,
        "doi": "10.0000/x",
    }

    async def fetch(kind, entry):
        if kind == "arxiv":
            return entry.arxiv_id, [peatland]
        return "", [unrelated]

    v = asyncio.run(citeverify.verify_entry(e, fetch))
    assert v.status == "fabricated"
    assert "查无" in v.notes[0]


def test_classify_author_contradiction_blocks_verified():
    """标题+年份全对但作者错 → 信息错配，不能实存（bench 设计时补的口径）。"""
    e = RefEntry("k", "Attention is all you need", ["Smith"], 2017, "")
    v = citeverify.classify(
        e, "crossref", "10.5555/x", "Attention Is All You Need", ["Vaswani"], 2017
    )
    assert v.status == "mismatch"
    assert any("Smith" in n for n in v.notes)


# ---- 扩库解析（cite/expand）：resolve_oa_arxiv ----

OPENALEX_WITH_ARXIV = {
    "results": [
        {
            "display_name": "Attention Is All You Need",
            "publication_year": 2017,
            "doi": None,
            "id": "https://openalex.org/W2102860839",
            "authorships": [{"author": {"display_name": "Ashish Vaswani"}}],
            "locations": [{"landing_page_url": "https://arxiv.org/abs/1706.03762"}],
        }
    ]
}


def test_parse_openalex_items_extracts_arxiv_id():
    """OpenAlex locations 里的 arXiv 链接要解析出来（扩库找下载源的依据）。"""
    import json

    items = citeverify.parse_openalex_items(json.dumps(OPENALEX_WITH_ARXIV))
    assert items[0]["arxiv_id"] == "1706.03762"


def test_resolve_bib_eprint_verified():
    e = RefEntry(
        "k",
        "Learning transferable visual models from natural language supervision",
        ["Radford"],
        2021,
        "",
        arxiv_id="2103.00020",
    )
    fetch = _fake_fetch_factory(
        {
            ("arxiv", "2103.00020"): (
                "2103.00020",
                citeverify.parse_arxiv_feed(ARXIV_FEED),
            )
        }
    )
    arxiv_id, why = asyncio.run(citeverify.resolve_oa_arxiv(e, fetch))
    assert arxiv_id == "2103.00020"
    assert "直查印证" in why


def test_resolve_bib_eprint_wrong_falls_back_to_bibliographic():
    """bib 的 arXiv id 抄错（KG-BERT 实测场景）→ 不抓错论文，回退书目检索找正确版本。"""
    e = RefEntry(
        "k",
        "Attention is all you need",
        ["Vaswani"],
        2017,
        "",
        arxiv_id="1902.02571",  # 抄错的 id：直查返回泥炭地论文
    )
    import json

    peatland = {
        "title": "Greenhouse gas balance of forestry-drained peatlands",
        "families": ["Ojanen"],
        "year": 2019,
        "arxiv_id": "1902.02571",
    }

    async def fetch(kind, entry):
        if kind == "arxiv":
            return "1902.02571", [peatland]
        return "", citeverify.parse_openalex_items(json.dumps(OPENALEX_WITH_ARXIV))

    arxiv_id, why = asyncio.run(citeverify.resolve_oa_arxiv(e, fetch))
    assert arxiv_id == "1706.03762"
    assert "OpenAlex" in why


def test_resolve_no_oa_source_returns_none():
    """候选命中但无 arXiv 源（闭源期刊）→ None，如实报告，不硬抓。"""
    import json

    e = RefEntry("k", "Attention is all you need", ["Vaswani"], 2017, "")
    payload = {
        "results": [
            {
                "display_name": "Attention Is All You Need",
                "publication_year": 2017,
                "doi": "10.5555/3295222.3295349",
                "authorships": [{"author": {"display_name": "Ashish Vaswani"}}],
            }
        ]
    }

    async def fetch(kind, entry):
        return "", citeverify.parse_openalex_items(json.dumps(payload))

    arxiv_id, why = asyncio.run(citeverify.resolve_oa_arxiv(e, fetch))
    assert arxiv_id is None
    assert "无 arXiv" in why


def test_resolve_no_candidate_returns_none():
    e = RefEntry(
        "k", "Quantum Entanglement Improves Gradient Descent", ["Smith"], 2024, ""
    )

    async def fetch(kind, entry):
        return "", []

    arxiv_id, why = asyncio.run(citeverify.resolve_oa_arxiv(e, fetch))
    assert arxiv_id is None
    assert "无候选" in why


def test_resolve_prefers_arxiv_bearing_candidate_over_higher_score():
    """扩库实测（2026-12-09）：he2016deep 的 CrossRef 候选（无 arXiv 链接）总分
    赢过 OpenAlex 同文候选（有 arXiv 源）——旧逻辑取总分最高者然后误报
    "无开放获取源"。修复：达标候选中优先取带 arXiv 源的。"""
    e = RefEntry("k", "Deep residual learning for image recognition", ["He"], 2016, "")
    crossref_c = {  # 作者+年份双印证，总分高，但无 arXiv 源
        "title": "Deep Residual Learning for Image Recognition",
        "families": ["He"],
        "year": 2016,
        "doi": "10.1109/CVPR.2016.90",
    }
    openalex_c = {  # 无年份印证，总分略低，但带 arXiv 源
        "title": "Deep Residual Learning for Image Recognition",
        "families": ["He"],
        "year": None,
        "doi": "",
        "arxiv_id": "1512.03385",
    }

    async def fetch(kind, entry):
        return "", [crossref_c, openalex_c]

    arxiv_id, why = asyncio.run(citeverify.resolve_oa_arxiv(e, fetch))
    assert arxiv_id == "1512.03385"
    assert "OpenAlex" in why
