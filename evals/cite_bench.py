"""F6a 引用核验自建 bench（issue #32；evals/ 下，非冻结目录 criteria/）。

设计（ADR-007 验收）：真实文献表（KGC-CLIP 录用版 64 条，L0 元数据）
+ 5 条注入条目（编造/错年份/错作者/假 DOI），验证检出率与召回率。
复用 workspace/.cite-cache 响应缓存——真实条目零网络，只有注入条目发新请求。

跑法（仓库根）：uv run --project agent-plane python evals/cite_bench.py
"""

import asyncio
import hashlib
import json
import sys
import time
from pathlib import Path

ROOT = Path(__file__).parent.parent
sys.path.insert(0, str(ROOT / "agent-plane"))

import citeverify  # noqa: E402

BIB = ROOT / "workspace" / "f6-trial" / "sn-bibliography.bib"
CACHE = ROOT / "workspace" / ".cite-cache"

INJECTIONS = [
    # (key后缀, bibtex 片段, 期望 status)
    (
        "inj-fake-title",
        """@article{injfaketitle,
  title={Neural Quantum Transformers for Multimodal Knowledge Graph Completion},
  author={Zhang, Wei and Liu, Yang},
  year={2023},
  journal={Nature Machine Intelligence}
}""",
        "fabricated",
    ),
    (
        "inj-wrong-year",
        # 真实文献（BLIP）但年份错 3 年
        """@inproceedings{injwrongyear,
  title={Blip: Bootstrapping language-image pre-training for unified vision-language understanding and generation},
  author={Li, Junnan and Li, Dongxu and Xiong, Caiming and Hoi, Steven},
  booktitle={International Conference on Machine Learning (ICML)},
  year={2019}
}""",
        "mismatch",
    ),
    (
        "inj-wrong-author",
        # 真实文献（Attention）但首作者错
        """@inproceedings{injwrongauthor,
  title={Attention is all you need},
  author={Smith, John and Shazeer, Noam},
  year={2017},
  booktitle={Advances in Neural Information Processing Systems}
}""",
        "mismatch",
    ),
    (
        "inj-fake-doi",
        # 假 DOI + 编造标题
        """@article{injfakedoi,
  title={Recursive Backpropagation for Quantum Entangled Features},
  author={Wang, Fang},
  year={2024},
  journal={Neural Networks},
  doi={10.9999/notreal.2024.88888}
}""",
        "fabricated",
    ),
    (
        "inj-real-title-fake-doi",
        # 真实标题 + 假 DOI → ID 无效但标题实存 → 错配
        """@article{injrealtitlefakedoi,
  title={Deep residual learning for image recognition},
  author={He, Kaiming and Zhang, Xiangyu},
  year={2016},
  journal={CVPR},
  doi={10.9999/notreal.2016.99999}
}""",
        "mismatch",
    ),
]


async def _get_with_retry(client, path, params):
    """间歇性连接失败是今天实测的常态——有限重试 + 退避。"""
    for attempt in range(3):
        try:
            return await client.get(path, params=params)
        except Exception:
            if attempt == 2:
                raise
            await asyncio.sleep(1.5 * (attempt + 1))


async def fetch(kind, entry):
    """独立 fetch：与 worker 同构（httpx + 缓存 + 限流），但不穿网关——
    这是组件级 bench（测 citeverify 判定逻辑），端到端冒烟归 worker 场景。"""
    import httpx

    if kind == "doi":
        base, path, params = "https://api.crossref.org", f"/works/{entry.doi}", None
        integration = "crossref"
    elif kind == "arxiv":
        base, path = "https://export.arxiv.org", "/api/query"
        params = {"id_list": entry.arxiv_id}
        integration = "arxiv-api"
    else:
        base, path = "https://api.crossref.org", "/works"
        q = entry.title + (" " + entry.authors[0] if entry.authors else "")
        params = {"query.bibliographic": q, "rows": "5"}
        integration = "crossref"

    # 缓存键与 worker 的 _cite_fetch 完全一致——真实条目命中 worker 冒烟的缓存，
    # 只有注入条目发新请求（bench 不该为已有证据重复消耗网络）
    key = hashlib.sha1(
        f"{integration}|{path}|{json.dumps(params, sort_keys=True)}".encode()
    ).hexdigest()[:16]
    CACHE.mkdir(parents=True, exist_ok=True)
    hit = CACHE / f"{key}.txt"
    if hit.exists():
        text = hit.read_text(encoding="utf-8")
    else:
        await asyncio.sleep(0.3)
        async with httpx.AsyncClient(
            base_url=base,
            timeout=30,
            follow_redirects=True,
            headers={"User-Agent": "scholardesk-bench/1.0"},
        ) as client:
            resp = await _get_with_retry(client, path, params)
            if resp.status_code not in (200, 404):
                resp.raise_for_status()
            text = "" if resp.status_code == 404 else resp.text
        hit.write_text(text, encoding="utf-8")
    if not text:
        return (entry.doi or entry.arxiv_id or ""), []
    if kind == "arxiv":
        return entry.arxiv_id or "", citeverify.parse_arxiv_feed(text)
    if kind == "doi":
        return entry.doi or "", citeverify.parse_crossref_work(text)
    # 与 worker 一致：书目检索双源合并
    candidates = citeverify.parse_crossref_items(text)
    oa_params = {"search": entry.title, "per-page": "5"}
    oa_key = hashlib.sha1(
        f"openalex|/works|{json.dumps(oa_params, sort_keys=True)}".encode()
    ).hexdigest()[:16]
    oa_hit = CACHE / f"{oa_key}.txt"
    if oa_hit.exists():
        oa = oa_hit.read_text(encoding="utf-8")
    else:
        await asyncio.sleep(0.3)
        import httpx

        async with httpx.AsyncClient(
            base_url="https://api.openalex.org", timeout=30
        ) as c:
            r = await _get_with_retry(
                c, "/works", {"search": entry.title, "per-page": "5"}
            )
            oa = r.text
        oa_hit.write_text(oa, encoding="utf-8")
    candidates.extend(citeverify.parse_openalex_items(oa))
    return "", candidates


async def main() -> int:
    entries = citeverify.parse_bib(BIB)
    # 注入条目写进临时 bib 一起解析（走真实解析路径，不构造内存对象）
    inj_text = "\n".join(bib for _, bib, _ in INJECTIONS)
    tmp = ROOT / "workspace" / "f6-trial" / ".bench-injected.bib"
    tmp.write_text(inj_text, encoding="utf-8")
    injected = citeverify.parse_bib(tmp)
    tmp.unlink()
    expect = {e.key: s for e, (_, _, s) in zip(injected, INJECTIONS, strict=True)}

    t0 = time.time()
    verdicts = await citeverify.verify_entries(entries + injected, fetch)
    real, inj = verdicts[: len(entries)], verdicts[len(entries) :]

    fails = []
    print(f"真实条目 {len(real)} 条：")
    by_status = {}
    for v in real:
        by_status[v.status] = by_status.get(v.status, 0) + 1
    print("  " + " | ".join(f"{k}={n}" for k, n in sorted(by_status.items())))
    if by_status.get("verified", 0) < 50:
        fails.append(f"召回失守：verified {by_status.get('verified', 0)}/64 < 50")
    # 已知真错配（人工核实：bib 的 arXiv id 抄错）必须判 mismatch
    for v in real:
        if v.entry.key in ("yao2019kg", "wang2024qwen2vl") and v.status != "mismatch":
            fails.append(f"已知错配 {v.entry.key} 判成 {v.status}")

    print("注入条目：")
    for v in inj:
        want = expect[v.entry.key]
        ok = v.status == want
        if not ok:
            fails.append(f"注入 {v.entry.key}: 期望 {want} 实得 {v.status}")
        print(f"  [{'✓' if ok else '✗'}] {v.entry.key}: {v.status}（期望 {want}）")

    print(f"耗时 {time.time() - t0:.1f}s（缓存命中时秒级）")
    if fails:
        print("\nFAIL:")
        for f in fails:
            print(" -", f)
        return 1
    print("\nPASS：注入全拦截 + 召回达标 + 已知错配正确归因")
    return 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
