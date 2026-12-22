"""F6b claim-引用匹配（库内）（issue #32，ADR-007：判定自持）。

正文论断句（含 \\cite{key}）→ key 解析（.bib）→ 被引论文在库匹配
（workspace/papers/*.md，arXiv id 直配 / 标题相似度兜底）→ 库内 BM25 检索
证据块 → judge 判支撑度。judge 是唯一 LLM 调用点（经 hub，带缓存）。

数据分级说明（§14 脱敏片段条款）：引文上下文句的内容是"他人工作的公开断言"
（如 "CLIP [21] learns visual models from..."），不含草稿自身的未公开结果；
证据块全部来自库内公开论文（L0）。故本场景按 L0 过接入层，判定与证据
全部落审计。若草稿语句含未公开信息，调用方应走 cite/verify（零 LLM）-only。
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from pathlib import Path

_CITE_RE = re.compile(r"\\cite\w*(?:\[[^\]]*\])*\{([^}]*)\}")
_LATEX_CMD_RE = re.compile(r"\\[a-zA-Z]+\*?(?:\[[^\]]*\])?(?:\{([^}]*)\})?")

VERDICTS = ("supported", "weak", "unrelated", "contradicted")
EVIDENCE_CHARS = 800

VERDICT_LABEL = {
    "supported": "支撑",
    "weak": "弱支撑",
    "unrelated": "无关",
    "contradicted": "相反",
    "not_in_library": "未核验（不在库）",
    "key_unresolved": "未核验（key 未解析）",
    "unverified": "未核验（证据不足）",
}


@dataclass
class Claim:
    key: str
    sentence: str
    line_no: int


@dataclass
class ClaimVerdict:
    claim: Claim
    status: str  # VERDICTS + not_in_library + key_unresolved + unverified
    paper: str = ""  # 库内匹配到的论文（文件名 stem）
    confidence: float = 0.0
    evidence: str = ""  # judge 引用的证据句（可核验锚点）
    pages: list[int | None] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)


# ---- 论断句抽取（确定性） ----


def _strip_latex(text: str) -> str:
    # \\cite/\\ref/\\label 类引用命令整体移除（保留键名会污染论断句）
    text = re.sub(
        r"\\(?:cite\w*|ref|eqref|label)(?:\[[^\]]*\])*\{[^}]*\}", " [ref] ", text
    )

    def _sub(m: re.Match) -> str:
        return m.group(1) if m.group(1) is not None else " "

    text = _LATEX_CMD_RE.sub(_sub, text)
    text = re.sub(r"[{}$~]", "", text)
    return re.sub(r"\s+", " ", text).strip()


def _sentence_around(line: str, span: tuple[int, int]) -> str:
    """取引用点所在的句子（句号/问号/感叹号边界，英文论文按 '. ' 切）。"""
    start = max(line.rfind(". ", 0, span[0]), line.rfind("。 ", 0, span[0]))
    start = start + 2 if start >= 0 else 0
    nxt = len(line)
    for m in re.finditer(r"[.。!?]\s", line[span[1] :]):
        nxt = span[1] + m.end()
        break
    return line[start:nxt].strip()


def extract_claims(tex_path: Path) -> list[Claim]:
    """逐行扫 \\cite{...}：一个 cite 组里每个 key 各成一条 Claim，共享论断句。"""
    claims: list[Claim] = []
    in_bib = False
    for line_no, line in enumerate(
        tex_path.read_text(encoding="utf-8", errors="replace").splitlines(), 1
    ):
        if "\\begin{thebibliography}" in line:
            in_bib = True
        if in_bib:  # 参考文献表里的 \cite 不是论断
            continue
        for m in _CITE_RE.finditer(line):
            sentence = _strip_latex(_sentence_around(line, m.span()))
            if len(sentence) < 20:  # 过短无判定价值（纯罗列引用除外——见 notes）
                continue
            for key in m.group(1).split(","):
                key = key.strip()
                if key:
                    claims.append(Claim(key=key, sentence=sentence, line_no=line_no))
    return claims


# ---- 库内匹配（确定性） ----


def library_headings(papers_dir: Path) -> dict[str, str]:
    """papers/*.md → {stem: 首个标题}。文件名是 arXiv id，标题在正文里。

    标题层级不限（#/##/###——不同解析器产出不同层级），且必须跳过
    伪代码块里以 # 开头的行（实测：docling 把 CLIP 论文的 numpy 伪代码
    注释行压成单行 "# image_encoder - ..."，抢在真标题前面）。
    """
    out = {}
    for md in sorted(papers_dir.glob("*.md")):
        out[md.stem] = ""
        in_code = False
        for line in md.read_text(encoding="utf-8", errors="replace").splitlines():
            if line.strip().startswith("```"):
                in_code = not in_code
                continue
            if in_code:
                continue
            m = re.match(r"^(#{1,6})\s+(.+)", line)
            if m:
                title = m.group(2).strip()
                # 伪代码特征：含 " - " 键值对链或赋值符号的"标题"不是标题
                if " = " in title or title.count(" # ") >= 1:
                    continue
                out[md.stem] = title
                break
    return out


def match_library(
    entry, papers_dir: Path, headings: dict[str, str] | None = None
) -> str | None:
    """条目 → 库内论文 stem。arXiv id 直配优先，标题相似度（≥0.80）兜底。"""
    import citeverify

    if entry is None:
        return None
    if entry.arxiv_id:
        # arXiv id 文件名直配（v 后缀兼容）
        for md in papers_dir.glob("*.md"):
            if md.stem == entry.arxiv_id or md.stem.startswith(entry.arxiv_id + "v"):
                return md.stem
    if headings is None:
        headings = library_headings(papers_dir)
    best, best_sim = None, 0.0
    for stem, title in headings.items():
        if not title:
            continue
        sim = citeverify.title_similarity(entry.title, title)
        if sim > best_sim:
            best, best_sim = stem, sim
    return best if best_sim >= 0.80 else None


# ---- 判定（judge 是唯一 LLM 调用点） ----

CITE_JUDGE_SYSTEM = """你是引用匹配裁判。给定一句论文草稿中的论断（其中引用了某篇文献）和从该被引文献中检索到的证据片段，判断被引文献是否支撑该论断。
verdict 四档：supported（证据直接支撑论断）/ weak（相关但不直接支撑，或只支撑弱化版本）/ unrelated（证据与论断无关）/ contradicted（证据与论断相反）。
只依据给定证据判断，不要编造证据中不存在的内容。证据不足或检索片段明显跑偏时给 weak 或 unrelated，不要强行 supported。
只输出 JSON：{"verdict": "...", "confidence": <0-1>, "evidence": "<逐字摘录一个证据片段中的连续原文，保留原语言，禁止改写或拼接>"}。"""


def build_judge_messages(sentence: str, chunks: list) -> list[dict]:
    ev = "\n\n".join(
        f"--- 证据{i + 1}"
        + (f" [p.{c.chunk.page}]" if c.chunk.page else "")
        + f" ---\n{c.chunk.text[:EVIDENCE_CHARS]}"
        for i, c in enumerate(chunks)
    )
    return [
        {"role": "system", "content": CITE_JUDGE_SYSTEM},
        {"role": "user", "content": f"论断句：{sentence}\n\n{ev}"},
    ]


def parse_judge_verdict(text: str) -> dict | None:
    """judge 输出解析：JSON 提取 + verdict 白名单 + 置信下限 0.5（#33 修复L 同款纪律）。"""
    start = text.find("{")
    if start < 0:
        return None
    try:
        # 兼容 Markdown 代码块和含 LaTeX 花括号的原文。
        d, _ = json.JSONDecoder().raw_decode(text, start)
    except json.JSONDecodeError:
        return None
    if d.get("verdict") not in VERDICTS:
        return None
    try:
        conf = float(d.get("confidence"))
    except (TypeError, ValueError, OverflowError):
        return None
    if not 0 <= conf <= 1 or isinstance(d["confidence"], bool):
        return None
    if conf < 0.5:
        return {**d, "verdict": "weak", "low_confidence": True}
    return d


def check_judge_evidence(text: str, chunks: list) -> dict | None:
    """仅接受能在发给模型的单个片段内定位的原文。新响应与缓存共用此检查。"""
    parsed = parse_judge_verdict(text)
    if not parsed or not isinstance(parsed.get("evidence"), str):
        return None
    quote = " ".join(parsed["evidence"].split())
    if not quote:
        return None
    for hit in chunks:
        if quote in " ".join(hit.chunk.text[:EVIDENCE_CHARS].split()):
            return {**parsed, "evidence": quote, "page": hit.chunk.page}
    return None


# ---- 报告渲染（确定性） ----


def render_match_report(verdicts: list[ClaimVerdict], draft: str, ts: str) -> str:
    counts: dict[str, int] = {}
    for v in verdicts:
        counts[v.status] = counts.get(v.status, 0) + 1
    summary = " ｜ ".join(
        f"{VERDICT_LABEL.get(s, s)}：{n}" for s, n in sorted(counts.items())
    )
    lines = [
        f"# 引用匹配核验报告 {ts}",
        "",
        f"- 草稿：{draft}",
        f"- 论断句总数：{len(verdicts)}",
        f"- {summary}",
        (
            "- 按 arXiv ID 或标题匹配库内论文。模型判断支撑度，程序核对引文原句。"
            "证据缺失或无法在检索片段中定位时标未核验。"
        ),
        "",
        "| 行 | 论断句 | 引用 | 判定 | 证据 |",
        "|---|---|---|---|---|",
    ]
    for v in verdicts:
        label = VERDICT_LABEL.get(v.status, v.status)
        sent = v.claim.sentence[:45].replace("|", "\\|")
        ev = (v.evidence or "、".join(v.notes) or "—").replace("|", "\\|")
        if v.pages and v.pages[0] is not None:
            ev = f"p.{v.pages[0]} {ev}"
        paper = f"`{v.paper}`" if v.paper else "—"
        lines.append(f"| {v.claim.line_no} | {sent}… | {paper} | {label} | {ev} |")
    return "\n".join(lines) + "\n"
