"""F6a 引用存在性核验（issue #32，ADR-007：数据源外挂、判定自持）。

纯确定性、零 LLM：先查 DOI / arXiv，再按题名检索 CrossRef、OpenAlex，
可选 Google Scholar 补查。检索不完整且证据不足时保留未核验状态。
每个判定携带机器可验的证据（DOI / arXiv id / 比对得分与字段差异）——
人核验的是证据，不是意见（ADR-007 理由 2）。

网络层不在这里：verify_entries 的 fetch_* 参数是注入点，worker 场景接
hub.invoke（统一接入层，审计/数据分级），测试注入假数据。本模块无 I/O。
"""

from __future__ import annotations

import json
import re
import unicodedata
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from difflib import SequenceMatcher
from pathlib import Path
from urllib.parse import urlencode, urlsplit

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
    status: str  # verified / mismatch / fabricated / unparseable / unverified
    source: str = ""  # 实际命中来源
    evidence_id: str = ""  # DOI、arXiv id 或论文链接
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
    t = unicodedata.normalize("NFKC", re.sub(r"[{}]", "", t)).casefold()
    t = re.sub(r"[\W_]+", " ", t)  # 保留中文等非 ASCII 文字，避免题名被清空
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
    """单候选判定。作者或年份缺失时，既不构成冲突也不算印证。

    verified   sim≥0.90 且（作者吻合 或 |Δyear|≤1）；或 sim≥0.80 且作者、年份双印证
    mismatch   sim≥0.80 但字段矛盾（找得到文献，条目信息错了）
    unverified sim≥0.80 但缺少必要的印证
    fabricated sim<0.80（检索完整但未匹配到题名）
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
    found_families = [f for f in found_families if _surname_key(f)]
    author_ok = _surnames_match(entry.authors, found_families)
    author_contradicts = bool(entry.authors and found_families and not author_ok)
    if author_contradicts:
        notes.append(f"首作者 {entry.authors[0]}→{found_families[0]}")
    v.notes = notes
    years_known = entry.year is not None and found_year is not None
    year_ok = years_known and abs(entry.year - found_year) <= 1
    if sim < 0.80:
        v.status = "fabricated"
        v.notes = [f"最相近候选相似度仅 {sim:.2f}"]
    elif author_contradicts or (years_known and not year_ok):
        v.status = "mismatch"
    elif (sim >= 0.90 and (author_ok or year_ok)) or (author_ok and year_ok):
        v.status = "verified"
    else:
        v.status = "unverified"
        notes.append("标题近似，缺少足够的作者或年份印证")
    return v


def parse_crossref_work(text: str) -> list[dict]:
    """CrossRef /works/{doi} 单条响应 → 单元素候选列表（与 items 同构）。"""
    item = json.loads(text)["message"]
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
    for item in data["results"][:5]:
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


def parse_google_scholar_items(text: str) -> list[dict]:
    """SerpApi 的 Google Scholar 结果。只取有原文链接的记录，不使用摘要作论断证据。"""
    data = json.loads(text)
    status = data.get("search_metadata", {}).get("status")
    if status != "Success":
        raise ValueError("Google Scholar 检索未成功")
    items = data.get("organic_results")
    if items is None:
        # SerpApi 成功但零命中时也可能带 error 字段。
        info = data.get("search_information", {})
        if (
            info.get("total_results") == 0
            or "empty" in str(info.get("organic_results_state", "")).lower()
        ):
            return []
        raise ValueError("Google Scholar 缺少检索结果")
    if not isinstance(items, list):
        raise TypeError("Google Scholar 结果格式异常")
    out = []
    for item in items[:5]:
        title = (item.get("title") or "").strip()
        link = (item.get("link") or "").strip()
        url = urlsplit(link)
        if (
            not title
            or url.scheme not in ("http", "https")
            or not url.hostname
            or re.search(r"[\s<>]", link)
        ):
            continue
        info = item.get("publication_info") or {}
        authors, sep, venue = (info.get("summary") or "").partition(" - ")
        # authors 数组可能只列有 Scholar 主页的作者，优先保留摘要中的署名顺序。
        names = (
            authors.split(",")
            if sep and authors
            else [a.get("name") or "" for a in info.get("authors") or []]
        )
        families = [words[-1] for n in names if (words := n.strip(" ….,").split())]
        year = _YEAR_RE.search(venue if sep else authors)
        out.append(
            {
                "title": title,
                "families": families,
                "year": int(year.group()) if year else None,
                "link": link,
            }
        )
    if items and not out:
        raise ValueError("Google Scholar 结果缺少可核验的标题或链接")
    return out


# ---- 权威库响应解析（纯函数，输入原始文本） ----


def parse_crossref_items(text: str) -> list[dict]:
    """CrossRef /works 响应 → [{title, families, year, doi}]，至多 5 条。"""
    data = json.loads(text)
    out = []
    for item in data["message"]["items"][:5]:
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
    if root.tag != "{http://www.w3.org/2005/Atom}feed":
        raise ValueError("无效的 arXiv Atom 响应")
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
        if "/api/errors" in id_url:
            raise ValueError("arXiv 返回查询错误")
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


class LookupUnavailable(Exception):
    """网络或数据源异常，无法依据一次不完整的检索判断文献不存在。"""


def parse_candidates(
    source: str, text: str, parser, *, direct: bool = False
) -> list[dict]:
    """校验新响应和旧缓存，防止错误页或不完整的元数据参与排序。"""
    if direct and not text:  # HTTP 适配器把 ID 直查的 404 归一为空串
        return []
    try:
        rows = parser(text)
        if not isinstance(rows, list):
            raise TypeError
        usable = []
        for c in rows:
            if not c["title"].strip():
                continue
            if c.get("year") is not None and not isinstance(c["year"], int):
                raise TypeError
            if not isinstance(c.get("families"), list) or not all(
                isinstance(f, str) for f in c["families"]
            ):
                raise TypeError
            usable.append(dict(c, source=source))
        if rows and not usable:
            raise ValueError
        return usable
    except (ValueError, TypeError, KeyError, IndexError, AttributeError, ET.ParseError):
        raise LookupUnavailable(f"{source} 响应格式异常") from None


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


def best_biblio(entry: RefEntry, candidates: list[dict]) -> Verdict | None:
    """书目检索和补查共用判据。先过题名门槛，再用作者和年份区分不同版本。"""
    if not candidates:
        return None
    best = max(
        candidates,
        key=lambda c: (
            title_similarity(entry.title, c["title"]) >= 0.80,
            _candidate_score(entry, c),
        ),
    )
    return classify(
        entry,
        best.get("source", "crossref"),
        best.get("doi") or best.get("arxiv_id") or best.get("link") or "",
        best["title"],
        best.get("families", []),
        best.get("year"),
    )


async def verify_entry(entry: RefEntry, fetch) -> Verdict:
    """ID 查无或指向他文时按题名补查。请求失败不能证明 ID 错误或条目编造。"""
    if not entry.title:
        return Verdict(
            entry=entry, status="unparseable", notes=[entry.parse_note or "无标题"]
        )
    identifier = entry.doi or entry.arxiv_id
    id_hit = None
    try:
        if identifier:
            kind = "doi" if entry.doi else "arxiv"
            evidence_id, candidates = await fetch(kind, entry)
            if candidates:
                best = max(candidates, key=lambda c: _candidate_score(entry, c))
                id_hit = classify(
                    entry,
                    kind,
                    best.get("doi") or best.get("arxiv_id") or evidence_id,
                    best["title"],
                    best.get("families", []),
                    best.get("year"),
                )
                if id_hit.status != "fabricated":
                    return id_hit
                # 精确 ID 对应中度相似的标题，单独标出同文异写。
                if title_similarity(entry.title, best["title"]) >= 0.50:
                    id_hit.status = "mismatch"
                    id_hit.notes = [f"标题与 {identifier} 记录不符（同文异写）"]
                    return id_hit
        _, candidates = await fetch("crossref", entry)
    except LookupUnavailable as exc:
        return Verdict(entry, "unverified", notes=[str(exc)])

    match = best_biblio(entry, candidates)
    if identifier:
        reason = (
            f"{identifier} 指向《{id_hit.matched_title}》"
            if id_hit
            else f"{identifier} 无效"
        )
        if match and match.status != "fabricated":
            match.status = "mismatch"
            match.notes = [f"{reason}，按标题找到候选文献"]
            return match
        return Verdict(
            entry,
            "fabricated",
            source=kind,
            evidence_id=identifier,
            matched_title=id_hit.matched_title if id_hit else "",
            title_sim=id_hit.title_sim if id_hit else 0.0,
            notes=[f"{reason}，且按标题检索查无匹配"],
        )
    return match or Verdict(entry, "fabricated", notes=["按标题检索查无候选"])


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

STATUS_LABEL = {
    "verified": "实存",
    "mismatch": "信息错配",
    "fabricated": "疑似编造",
    "unparseable": "解析不全",
    "unverified": "未核验",
}

SOURCE_LABEL = {
    "doi": "CrossRef（DOI）",
    "arxiv": "arXiv",
    "crossref": "CrossRef",
    "openalex": "OpenAlex",
    "google-scholar": "Google Scholar",
}


def count_verdicts(verdicts: list[Verdict]) -> dict[str, int]:
    counts = dict.fromkeys(STATUS_LABEL, 0)
    for v in verdicts:
        counts[v.status] += 1
    return counts


def render_report(verdicts: list[Verdict], draft: str, ts: str) -> str:
    counts = count_verdicts(verdicts)
    lines = [
        f"# 引用存在性核验报告 {ts}",
        "",
        f"- 草稿：{draft}",
        f"- 参考文献总数：{len(verdicts)}",
        "- " + " ｜ ".join(f"{STATUS_LABEL[s]}：{n}" for s, n in counts.items()),
        (
            "- 判定口径：零 LLM 纯确定性。优先直查 DOI/arXiv，按需检索 CrossRef、"
            "OpenAlex，可选 Google Scholar 补查。检索不完整且无匹配时标为未核验。"
        ),
        "",
        "| 条目 | 判定 | 来源 | 证据 |",
        "|---|---|---|---|",
    ]
    for v in verdicts:
        e = v.entry
        label = STATUS_LABEL[v.status]
        parts = []
        if v.evidence_id:
            if v.source == "google-scholar":
                parts.append(f"<{v.evidence_id}>")
            else:
                parts.append(f"`{v.evidence_id}`")
        if v.matched_title and normalize_title(v.matched_title) != normalize_title(
            e.title
        ):
            parts.append(f"候选题名《{v.matched_title}》")
        if v.matched_title and v.status in ("mismatch", "unverified"):
            parts.append(f"题名相似度 {v.title_sim:.2f}")
        parts.extend(v.notes)
        if v.status != "verified" and e.title:
            query = urlencode({"q": e.title})
            parts.append(
                f"[手动查 Google Scholar](https://scholar.google.com/scholar?{query})"
            )
        ev = "；".join(parts) or "—"
        title = (e.title or e.key).replace("|", "\\|").replace("\n", " ")
        ev = ev.replace("|", "\\|").replace("\n", " ")
        source = SOURCE_LABEL.get(v.source, v.source)
        lines.append(f"| {title} | {label} | {source or '—'} | {ev} |")
    return "\n".join(lines) + "\n"
