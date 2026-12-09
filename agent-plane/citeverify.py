"""F6a 引用存在性核验（issue #32，ADR-007：数据源外挂、判定自持）。

纯确定性、零 LLM：解析参考文献条目 → 对 CrossRef / arXiv 权威库逐条核验 →
三档判定：verified（实存）｜ mismatch（信息错配）｜ fabricated（疑似编造）。
每个判定携带机器可验的证据（DOI / arXiv id / 比对得分与字段差异）——
人核验的是证据，不是意见（ADR-007 理由 2）。

网络层不在这里：verify_entries 的 fetch_* 参数是注入点，worker 场景接
hub.invoke（统一接入层，审计/数据分级），测试注入假数据。本模块无 I/O。
"""

from __future__ import annotations

import json
import re
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from difflib import SequenceMatcher
from pathlib import Path

# ---- 条目模型 ----


@dataclass
class RefEntry:
    key: str
    title: str
    authors: list[str]  # 姓（surname）列表
    year: int | None
    venue: str
    doi: str | None = None
    arxiv_id: str | None = None
    parse_note: str = ""  # 解析不全的说明（空 = 解析完整）


@dataclass
class Verdict:
    entry: RefEntry
    status: str  # verified / mismatch / fabricated / unparseable
    source: str = ""  # crossref / arxiv / doi / ""（未查询）
    evidence_id: str = ""  # DOI 或 arXiv id（可点击核验的锚点）
    matched_title: str = ""
    title_sim: float = 0.0
    notes: list[str] = field(default_factory=list)


# ---- 解析（.bib 主力，\\bibitem 尽力而为） ----

_ARXIV_RE = re.compile(
    r"(?:arXiv[:/]?\s*|arxiv\.org/abs/)(\d{4}\.\d{4,5})(?:v\d+)?", re.IGNORECASE
)
_YEAR_RE = re.compile(r"\b(19|20)\d{2}\b")


def parse_bib(path: Path) -> list[RefEntry]:
    import bibtexparser

    bib = bibtexparser.parse_string(path.read_text(encoding="utf-8", errors="replace"))
    entries: list[RefEntry] = []
    for entry in bib.entries:
        e = {k: f.value for k, f in entry.fields_dict.items()}
        title = re.sub(r"[{}]", "", e.get("title", "")).strip()
        authors = [
            a.split(",")[0].strip()
            for a in e.get("author", "").split(" and ")
            if a.strip()
        ]
        year_m = _YEAR_RE.search(e.get("year", ""))
        venue = (e.get("booktitle") or e.get("journal") or "").strip()
        doi = (e.get("doi") or "").strip() or None
        arxiv_id = None
        if e.get("archiveprefix", "").lower() == "arxiv" and e.get("eprint"):
            arxiv_id = e["eprint"].strip()
        if arxiv_id is None:
            m = _ARXIV_RE.search(" ".join(str(v) for v in e.values()))
            if m:
                arxiv_id = m.group(1)
        note = ""
        if not title:
            note = "缺 title 字段"
        elif not authors and not arxiv_id and not doi:
            note = "缺 author 字段"
        entries.append(
            RefEntry(
                key=entry.key,
                title=title,
                authors=authors,
                year=int(year_m.group(0)) if year_m else None,
                venue=venue,
                doi=doi,
                arxiv_id=arxiv_id,
                parse_note=note,
            )
        )
    return entries


def parse_bibitems(path: Path) -> list[RefEntry]:
    """thebibliography 环境的 \\bibitem 解析（自由文本，尽力而为）。

    与 .bib 的结构化字段不同，\\bibitem 正文是排版文本：作者、标题、年份的
    边界靠启发式。提不出可信标题的条目标 parse_note，核验层按 unparseable
    处理——解析不全不是"编造"，两档必须分开（诚实信号）。
    """
    text = path.read_text(encoding="utf-8", errors="replace")
    m = re.search(
        r"\\begin\{thebibliography\}(.+?)\\end\{thebibliography\}", text, re.DOTALL
    )
    if not m:
        return []
    body = m.group(1)
    entries: list[RefEntry] = []
    chunks = re.split(r"\\bibitem(?:\[[^\]]*\])?\{([^}]*)\}", body)[1:]
    for key, chunk in zip(chunks[::2], chunks[1::2], strict=False):
        clean = re.sub(r"\\(?:emph|textit|textbf|etal)\{([^}]*)\}", r"\1", chunk)
        clean = re.sub(r"\\[a-zA-Z]+\s*", " ", clean)
        clean = re.sub(r"[{}~\\]", " ", clean)
        clean = re.sub(r"\s+", " ", clean).strip()
        year_m = _YEAR_RE.search(clean)
        year = int(year_m.group(0)) if year_m else None
        # 标题启发式：引号包围段 > 年份前的最长名词段
        title = ""
        q = re.search(r"[“\"`](.+?)[”\"']", clean)
        if q:
            title = q.group(1).strip()
        if not title:
            title = _bibitem_title_fallback(clean, year)
        # 作者：首段逗号分隔的姓名序列，取每个的末词为姓
        authors = _bibitem_authors(clean)
        arxiv_m = _ARXIV_RE.search(chunk)
        note = "" if len(title) >= 15 else "bibitem 标题提取不可靠"
        entries.append(
            RefEntry(
                key=key.strip(),
                title=title,
                authors=authors,
                year=year,
                venue="",
                arxiv_id=arxiv_m.group(1) if arxiv_m else None,
                parse_note=note,
            )
        )
    return entries


def _bibitem_title_fallback(clean: str, year: int | None) -> str:
    """无引号时的标题兜底：作者段之后、年份/载体之前的文本段。"""
    # 去掉开头作者段（"A. B. Surname, C. D. Surname," 形态）
    m = re.match(r"^((?:[A-Z]\.\s*)+(?:[\w-]+,?\s*(?:and\s*)?)+)+", clean)
    rest = clean[m.end() :] if m else clean
    if year:
        rest = rest.split(str(year))[0]
    # 截到第一个句点后（排除缩写句点已在作者段消化）
    return rest.strip(" .,")[:200]


def _bibitem_authors(clean: str) -> list[str]:
    m = re.match(r"^((?:[A-Z]\.\s*)+(?:[\w-]+,?\s*(?:and\s*)?)+)+", clean)
    if not m:
        return []
    seg = m.group(0)
    names = re.split(r",\s*(?=[A-Z]\.)|,\s*and\s+|\s+and\s+", seg)
    out = []
    for n in names:
        words = [
            w for w in re.split(r"\s+", n.strip(" ,")) if w and not w.endswith(".")
        ]
        if words:
            out.append(words[-1])
    return out


# ---- 比对与判定 ----


def normalize_title(t: str) -> str:
    t = re.sub(r"[{}]", "", t).lower()
    t = re.sub(r"[^a-z0-9 ]+", " ", t)
    t = re.sub(r"\s+", " ", t).strip()
    return re.sub(r"^(the|a|an) ", "", t)


def _title_tokens(t: str) -> set[str]:
    """词级 token：朴素单数化（去尾部 s）——networks/network 这类变体不该拆散匹配。"""
    return {w[:-1] if len(w) > 3 and w.endswith("s") else w for w in t.split()}


def title_similarity(a: str, b: str) -> float:
    """字符级 SequenceMatcher 与词级 Jaccard 各半，再与词包含度取大。

    纯字符比对对短串过于宽容（"alpha beta"/"gamma delta" 字符比 0.57 但零词
    重叠）；纯词级对拼写变体过苛。试用实测第三坑：真实标题变体（副标题增删、
    单复数、词序）会落在混合分 0.81-0.84——词包含度（小集合被大集合包含的
    比例）能捞回这类同文异写，×0.95 保证它单独到不了 verified 的 1.0。
    """
    na, nb = normalize_title(a), normalize_title(b)
    if not na or not nb:
        return 0.0
    char = SequenceMatcher(None, na, nb).ratio()
    ta, tb = _title_tokens(na), _title_tokens(nb)
    union = ta | tb
    jaccard = len(ta & tb) / len(union) if union else 0.0
    containment = len(ta & tb) / min(len(ta), len(tb)) if ta and tb else 0.0
    return max((char + jaccard) / 2, containment * 0.95)


def _surname_key(name: str) -> str:
    """姓归一化：连字符展开取末词；空串安全（CrossRef 有家族名为 '-' 的脏数据）。"""
    words = name.lower().replace("-", " ").split()
    return words[-1] if words else ""


def _surnames_match(bib_authors: list[str], found_families: list[str]) -> bool:
    """首作者姓一致即视为作者吻合（bib 常只录前三位，宽容处理）。"""
    if not bib_authors or not found_families:
        return False
    first = _surname_key(bib_authors[0])
    return bool(first) and any(
        first == _surname_key(f) and first for f in found_families[:3]
    )


def classify(
    entry: RefEntry,
    source: str,
    evidence_id: str,
    found_title: str,
    found_families: list[str],
    found_year: int | None,
) -> Verdict:
    """单候选判定：相似度 + 字段一致性 → 三档。阈值预注册，不调 LLM。

    verified   sim≥0.90 且（作者吻合 或 |Δyear|≤1）；或 sim≥0.80 且作者、年份双印证
    mismatch   sim≥0.80 但字段矛盾（找得到文献，条目信息错了）
    fabricated sim<0.80（权威库里没有这篇东西）
    """
    sim = title_similarity(entry.title, found_title)
    notes: list[str] = []
    v = Verdict(
        entry=entry,
        status="",
        source=source,
        evidence_id=evidence_id,
        matched_title=found_title,
        title_sim=round(sim, 4),
    )
    if entry.year is not None and found_year is not None and entry.year != found_year:
        notes.append(f"年份 {entry.year}→{found_year}")
    if (
        entry.authors
        and found_families
        and not _surnames_match(entry.authors, found_families)
    ):
        notes.append(f"首作者 {entry.authors[0]}→{found_families[0]}")
    v.notes = notes
    author_ok = _surnames_match(entry.authors, found_families)
    year_ok = (
        entry.year is None or found_year is None or abs(entry.year - found_year) <= 1
    )
    year_contradicts = (
        entry.year is not None
        and found_year is not None
        and abs(entry.year - found_year) > 1
    )
    author_contradicts = bool(
        entry.authors
        and found_families
        and not _surnames_match(entry.authors, found_families)
    )
    if (
        (
            sim >= 0.90
            and (author_ok or year_ok)
            or sim >= 0.80
            and author_ok
            and year_ok
        )
        and not year_contradicts
        and not author_contradicts
    ):
        v.status = "verified"
    elif sim >= 0.80:
        v.status = "mismatch"
        if not notes:
            v.notes = ["标题近似但作者/年份均无法印证"]
    else:
        v.status = "fabricated"
        v.notes = [f"最相近候选相似度仅 {sim:.2f}"]
    return v


def parse_crossref_work(text: str) -> list[dict]:
    """CrossRef /works/{doi} 单条响应 → 单元素候选列表（与 items 同构）。"""
    item = json.loads(text).get("message", {})
    title = (item.get("title") or [""])[0]
    families = [a.get("family", "") for a in item.get("author", [])]
    year = None
    parts = item.get("issued", {}).get("date-parts") or []
    if parts and parts[0]:
        year = parts[0][0]
    return [
        {"title": title, "families": families, "year": year, "doi": item.get("DOI", "")}
    ]


def parse_openalex_items(text: str) -> list[dict]:
    """OpenAlex /works 响应 → 与 CrossRef 同构候选列表。

    OpenAlex 覆盖 NeurIPS/ICML/PMLR/arXiv（CrossRef 只收 DOI 世界）——
    试用实测：22 条"疑似编造"几乎全是 CrossRef 覆盖死角的真文献。
    authorships 是全名，姓取末词。
    """
    data = json.loads(text)
    out = []
    for item in data.get("results", [])[:5]:
        families = []
        for a in item.get("authorships", []):
            name = (a.get("author") or {}).get("display_name", "")
            words = name.strip().split()
            if words:
                families.append(words[-1])
        doi = (item.get("doi") or "").replace("https://doi.org/", "")
        # 开放获取源：OpenAlex 的 locations/ids 里常带 arXiv 链接（扩库用，
        # cite/expand 据此找到可下载的 PDF）。json 全文正则，取首个命中。
        arxiv_m = _ARXIV_RE.search(json.dumps(item))
        out.append(
            {
                "title": item.get("display_name") or "",
                "families": families,
                "year": item.get("publication_year"),
                "doi": doi or (item.get("id") or ""),
                "arxiv_id": arxiv_m.group(1) if arxiv_m else None,
            }
        )
    return out


# ---- 权威库响应解析（纯函数，输入原始文本） ----


def parse_crossref_items(text: str) -> list[dict]:
    """CrossRef /works 响应 → [{title, families, year, doi}]，至多 5 条。"""
    data = json.loads(text)
    out = []
    for item in data.get("message", {}).get("items", [])[:5]:
        title = (item.get("title") or [""])[0]
        families = [a.get("family", "") for a in item.get("author", [])]
        year = None
        parts = item.get("issued", {}).get("date-parts") or []
        if parts and parts[0]:
            year = parts[0][0]
        out.append(
            {
                "title": title,
                "families": families,
                "year": year,
                "doi": item.get("DOI", ""),
            }
        )
    return out


def parse_arxiv_feed(text: str) -> list[dict]:
    """arXiv Atom feed → [{title, families, year, arxiv_id}]。"""
    ns = {"a": "http://www.w3.org/2005/Atom"}
    root = ET.fromstring(text)
    out = []
    for e in root.findall("a:entry", ns):
        title = (e.findtext("a:title", default="", namespaces=ns) or "").strip()
        title = re.sub(r"\s+", " ", title)
        families = []
        for a in e.findall("a:author", ns):
            name = a.findtext("a:name", default="", namespaces=ns) or ""
            words = name.strip().split()
            if words:
                families.append(words[-1])
        published = e.findtext("a:published", default="", namespaces=ns) or ""
        year = int(published[:4]) if published[:4].isdigit() else None
        id_url = e.findtext("a:id", default="", namespaces=ns) or ""
        m = _ARXIV_RE.search(id_url)
        out.append(
            {
                "title": title,
                "families": families,
                "year": year,
                "arxiv_id": m.group(1) if m else id_url,
            }
        )
    return out


# ---- 核验编排（fetch 注入，本层零 I/O） ----

SIM_QUERY_THRESHOLD = 0.70  # 低于此的最相近候选不进入 classify，直接 fabricated


def _candidate_score(entry: RefEntry, c: dict) -> float:
    """候选排序分：标题相似为主，作者/年份印证微调——
    试用实测：CrossRef 书目检索对名篇会返回高 sim 的衍生版本（如 2025 年
    重印版），纯按标题分会选错候选，让真文献误判错配。"""
    score = title_similarity(entry.title, c["title"])
    if _surnames_match(entry.authors, c.get("families", [])):
        score += 0.05
    if (
        entry.year is not None
        and c.get("year") is not None
        and abs(entry.year - c["year"]) <= 1
    ):
        score += 0.05
    return score


async def verify_entry(entry: RefEntry, fetch) -> Verdict:
    """单条核验。fetch(kind, entry) -> (evidence_id, candidates: list[dict])。

    kind: "doi" / "arxiv" / "crossref"；candidates 为空 = 权威库查无。
    ID 直查标题不符/查无时回退书目检索：标题实存 → 信息错配（ID 指错），
    查无 → 疑似编造。冒烟实测：真实文献表的 arXiv id 抄错（KG-BERT、
    Qwen2-VL 两条）只有这条回退路径能正确归因。
    """
    if entry.parse_note == "缺 title 字段" or not entry.title:
        return Verdict(
            entry=entry, status="unparseable", notes=[entry.parse_note or "无标题"]
        )
    if entry.doi:
        kind = "doi"
    elif entry.arxiv_id:
        kind = "arxiv"
    else:
        kind = "crossref"

    async def biblio_fallback(id_hit_title: str | None) -> Verdict | None:
        """ID 路由失败后的书目检索回退：标题实存 → mismatch（ID 错配）。"""
        _, biblio = await fetch("crossref", entry)
        if not biblio:
            return None
        bbest = max(biblio, key=lambda c: _candidate_score(entry, c))
        bsim = title_similarity(entry.title, bbest["title"])
        if bsim < 0.80:
            return None
        beid = bbest.get("doi") or bbest.get("arxiv_id") or ""
        note = (
            f"{entry.doi or entry.arxiv_id} 指向《{id_hit_title[:40]}》，标题实存"
            if id_hit_title
            else f"{entry.doi or entry.arxiv_id} 无效，标题实存"
        )
        return Verdict(
            entry=entry,
            status="mismatch",
            source=kind,
            evidence_id=beid,
            matched_title=bbest["title"],
            title_sim=round(bsim, 4),
            notes=[note],
        )

    evidence_id, candidates = await fetch(kind, entry)
    if not candidates:
        if kind in ("doi", "arxiv"):
            v = await biblio_fallback(None)
            if v is not None:
                return v
        return Verdict(
            entry=entry,
            status="fabricated",
            source=kind,
            evidence_id=evidence_id,
            notes=["权威库查无此条（ID 无效且按标题检索无候选）"],
        )
    best = max(candidates, key=lambda c: _candidate_score(entry, c))
    eid = best.get("doi") or best.get("arxiv_id") or evidence_id
    sim = title_similarity(entry.title, best["title"])
    if kind in ("doi", "arxiv") and sim < 0.80:
        if sim >= 0.50:
            # ID 是精确标识符：解析出的文献标题中度相似 → 同文异写（条目引错标题），
            # 无需回退检索——冒烟实测：C-Pack 条目"Packaged…to advance" vs 实际
            # "Packed…For"（sim 0.65）正是这类
            return Verdict(
                entry=entry,
                status="mismatch",
                source=kind,
                evidence_id=eid,
                matched_title=best["title"],
                title_sim=round(sim, 4),
                notes=[f"标题与 {entry.doi or entry.arxiv_id} 记录不符（同文异写）"],
            )
        # ID 指向完全无关的文献：回退书目检索，区分"id 错配"与"编造"
        v = await biblio_fallback(best["title"])
        if v is not None:
            return v
        return Verdict(
            entry=entry,
            status="fabricated",
            source=kind,
            evidence_id=evidence_id,
            matched_title=best["title"],
            title_sim=round(sim, 4),
            notes=[f"ID 指向《{best['title'][:40]}》，且按标题检索权威库查无"],
        )
    if kind == "crossref" and sim < SIM_QUERY_THRESHOLD:
        return Verdict(
            entry=entry,
            status="fabricated",
            source=kind,
            evidence_id=eid,
            matched_title=best["title"],
            title_sim=round(sim, 4),
            notes=[f"最相近候选相似度仅 {sim:.2f}"],
        )
    return classify(
        entry, kind, eid, best["title"], best.get("families", []), best.get("year")
    )


async def verify_entries(entries: list[RefEntry], fetch) -> list[Verdict]:
    return [await verify_entry(e, fetch) for e in entries]


# ---- 扩库解析：为条目找可开放获取的 arXiv 源（cite/expand 用） ----

RESOLVE_SIM_THRESHOLD = 0.80  # 与 classify 的 mismatch 线一致：确认是同一篇才抓


async def resolve_oa_arxiv(entry: RefEntry, fetch) -> tuple[str | None, str]:
    """解析条目对应的 arXiv id（用于下载全文入库）。返回 (arxiv_id|None, 诊断)。

    纪律与 verify_entry 同源：bib 自带的 arXiv id 不盲信（真实文献表实测有
    抄错的 id），直查印证标题（sim≥0.80）才采信；id 失效则回退书目检索，
    从 OpenAlex 候选里取带 arXiv 源者。两处阈值相同，证据可复核。
    """
    if not entry.title:
        return None, "无标题，无法解析"
    if entry.arxiv_id:
        _, candidates = await fetch("arxiv", entry)
        if candidates:
            best = max(candidates, key=lambda c: _candidate_score(entry, c))
            sim = title_similarity(entry.title, best["title"])
            if sim >= RESOLVE_SIM_THRESHOLD:
                return entry.arxiv_id, f"bib eprint 直查印证（sim {sim:.2f}）"
        # id 抄错或失效：不抓错论文，回退书目检索找正确版本
    _, biblio = await fetch("crossref", entry)
    if not biblio:
        return None, "书目检索无候选"
    # 达标候选里优先取带 arXiv 源的：同一篇论文 CrossRef（无 arXiv 链接）和
    # OpenAlex（有）各出一条候选，总分最高的未必是可抓的（实测：he2016deep
    # CrossRef 候选赢分但无源，OpenAlex 同文候选有源，差点误报"无开放获取"）
    ok = [
        c
        for c in biblio
        if title_similarity(entry.title, c["title"]) >= RESOLVE_SIM_THRESHOLD
    ]
    if not ok:
        best = max(biblio, key=lambda c: _candidate_score(entry, c))
        sim = title_similarity(entry.title, best["title"])
        return None, f"最相近候选 sim {sim:.2f} 不达标"
    with_arxiv = [c for c in ok if c.get("arxiv_id")]
    if not with_arxiv:
        best = max(ok, key=lambda c: _candidate_score(entry, c))
        return None, f"《{best['title'][:40]}》无 arXiv 开放获取源"
    best = max(with_arxiv, key=lambda c: _candidate_score(entry, c))
    sim = title_similarity(entry.title, best["title"])
    return best["arxiv_id"], f"书目检索命中 OpenAlex arXiv 源（sim {sim:.2f}）"


# ---- 报告渲染（确定性，零 token；口径同 F4 报告） ----

_STATUS_LABEL = {
    "verified": "实存",
    "mismatch": "信息错配",
    "fabricated": "疑似编造",
    "unparseable": "解析不全",
}


def render_report(verdicts: list[Verdict], draft: str, ts: str) -> str:
    counts = {s: 0 for s in _STATUS_LABEL}
    for v in verdicts:
        counts[v.status] += 1
    lines = [
        f"# 引用存在性核验报告 {ts}",
        "",
        f"- 草稿：{draft}",
        f"- 参考文献总数：{len(verdicts)}",
        "- 实存：{v} ｜ 信息错配：{m} ｜ 疑似编造：{f} ｜ 解析不全：{u}".format(
            v=counts["verified"],
            m=counts["mismatch"],
            f=counts["fabricated"],
            u=counts["unparseable"],
        ),
        (
            "- 判定口径：零 LLM 纯确定性——DOI/arXiv 直查优先，否则 CrossRef 检索"
            "（标题相似度≥0.90 且作者/年份可印证 → 实存；≥0.80 但字段矛盾 → 错配；"
            "否则 → 疑似编造）"
        ),
        "",
        "| 条目 | 判定 | 证据 |",
        "|---|---|---|",
    ]
    for v in verdicts:
        e = v.entry
        label = _STATUS_LABEL[v.status]
        if v.status == "verified":
            ev = f"`{v.evidence_id}`"
        elif v.matched_title:
            ev = f"最相近：`{v.matched_title[:60]}`（sim {v.title_sim:.2f}）"
            if v.notes:
                ev += "；" + "；".join(v.notes)
        else:
            ev = "；".join(v.notes) if v.notes else "—"
        title = (e.title or e.key)[:50]
        lines.append(f"| {title} | {label} | {ev} |")
    return "\n".join(lines) + "\n"
