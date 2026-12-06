"""F4 数字溯源的确定性核心（issue #26）：数字抽取与比对，零 token。

纪律（设计文档 §11）：抽取与比对是确定性代码，LLM 只做语义归属判断（#27 的事）。
本模块不 import 任何 LLM 相关东西——"零 token"由构造保证，不靠自觉。

抽取口径：
- 识别整数/小数/科学计数法/千分位/百分数/正负号
- 归一化：去千分位逗号、百分数除以 100（"92.4%" → 0.924）
- 每个数字带 file:line 与行内上下文（≤200 字符）——溯源 locator
- run_id 默认=文件 mtime（哪次运行产生的批次标识），调用方可显式覆盖
"""

from __future__ import annotations

import math
import re
from dataclasses import asdict, dataclass
from pathlib import Path

# 数字本体：[符号] (千分位整数|普通整数)(.小数)(e/E 指数)，可带 % 后缀
_NUM_RE = re.compile(r"[+-]?(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?(?:[eE][+-]?\d+)?%?")
# 上下文里数字两侧的引用符不算数字一部分
_TRIM_RE = re.compile(r"^[\s$€¥]+|[\s.,;:!?)}\]]+$")

SCAN_EXTS = {".log", ".txt", ".json", ".csv", ".md", ".out", ".tsv"}
MAX_ENTRIES_PER_SCAN = 50000  # 防单个巨型日志撑爆事件流（gRPC 消息上限）


@dataclass
class NumEntry:
    file_path: str
    line_no: int
    value_text: str  # 原文数字串
    value_real: float  # 归一化值
    context: str  # 行内上下文（≤200 字符）
    run_id: str

    def to_dict(self) -> dict:
        return asdict(self)


def normalize(text: str) -> float | None:
    """原文数字串 → 归一化 float；解析不了返回 None（宁缺毋假）。"""
    t = _TRIM_RE.sub("", text.strip())
    if not t:
        return None
    is_percent = t.endswith("%")
    if is_percent:
        t = t[:-1]
    t = t.replace(",", "")
    try:
        v = float(t)
    except ValueError:
        return None
    return v / 100 if is_percent else v


def numbers_equal(a: float, b: float, rel_tol: float = 1e-6) -> bool:
    """比对口径：相对容差 + 绝对地板（0 附近的值相对容差失效）。"""
    return abs(a - b) <= max(1e-12, abs(b) * rel_tol)


def extract_from_text(text: str, file_path: str, run_id: str) -> list[NumEntry]:
    """从文本抽取全部数字条目（带行号与上下文）。"""
    out: list[NumEntry] = []
    for line_no, line in enumerate(text.splitlines(), 1):
        ctx = line.strip()[:200]
        for m in _NUM_RE.finditer(line):
            raw = _TRIM_RE.sub("", m.group(0))
            if not raw or raw in ("+", "-", "."):
                continue
            v = normalize(raw)
            if v is None:
                continue
            out.append(
                NumEntry(
                    file_path=file_path,
                    line_no=line_no,
                    value_text=raw,
                    value_real=v,
                    context=ctx,
                    run_id=run_id,
                )
            )
    return out


def scan_dir(root: str | Path, run_id: str | None = None) -> list[NumEntry]:
    """扫目录下全部文本类文件，抽取数字条目。

    run_id 缺省用文件 mtime（同一批实验产物 mtime 相近，天然是"哪次运行"的指纹）；
    显式传 run_id 则全批统一（比如实验名）。
    """
    root = Path(root)
    out: list[NumEntry] = []
    for path in sorted(root.rglob("*")):
        if not path.is_file() or path.suffix.lower() not in SCAN_EXTS:
            continue
        try:
            text = path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        rid = run_id or f"mtime-{int(path.stat().st_mtime)}"
        out.extend(extract_from_text(text, str(path), rid))
        if len(out) >= MAX_ENTRIES_PER_SCAN:
            return out[:MAX_ENTRIES_PER_SCAN]
    return out


# ---- #27 归属判断阶梯（ADR-006：LLM 只在多候选时出现） ----

TOL_TIGHT = 1e-6  # 阶梯第一级：精确值查
TOL_LOOSE = 1e-4  # 阶梯第二级：放宽容差 / 派生匹配


def rounding_rel_tol(value_text: str, value_real: float) -> float:
    """草稿数字的舍入区间转相对容差（#28 真实数据驱动）。

    "87.5%" 是 1 位小数 → 真值 ∈ [87.45%, 87.55%)，相对容差 ≈5.7e-4；
    "2502" 是整数 → ±0.5，相对 ≈2e-4（round(2294×0.8)=1835 的真实事故模式）。
    比盲目的固定容差有原则：容差从文本精度推导。
    """
    t = value_text.strip().rstrip("%").replace(",", "")
    mantissa = t.lower().split("e")[0]
    decimals = len(mantissa.split(".")[1]) if "." in mantissa else 0
    mag = abs(float(t)) if t and t not in ("+", "-", ".") else abs(value_real)
    if mag < 1e-12:
        return TOL_TIGHT
    return max(TOL_TIGHT, 0.5 * 10**-decimals / mag)


@dataclass
class Attribution:
    """一个草稿数字的溯源结论。"""

    value_text: str
    value_real: float
    draft_line: int
    status: str  # attributed | ambiguous | untraceable
    method: (
        str  # tight | tight-llm | widened | widened-llm | derived | derived-llm | none
    )
    sources: list[dict]  # 命中的候选（attributed=唯一来源；ambiguous=全部候选保留）
    confidence: float
    reason: str

    def to_dict(self) -> dict:
        return asdict(self)


async def attribute_value(
    value_text: str,
    value_real: float,
    draft_line: int,
    draft_context: str,
    query_fn,
    judge_fn,
) -> Attribution:
    """预注册阶梯（ADR-006，#28 修订）：紧容差直查 → 放宽容差 → 派生匹配 → 无法溯源。

    query_fn(value, rel_tol, derived, context_terms) -> list[match]
        match = {"method": str, "sources": [dict]}；派生查询带草稿关键词做语义门控。
    judge_fn(value_text, value_real, matches) -> {"index","confidence","reason"} | None
    唯一命中零 LLM；多候选先做本地预排序截断（rank_candidates），再调 judge_fn。
    拒判三态拆分：index=-1 是裁判诚实拒判；None 是输出不可解析；越界是裁判幻觉——
    三者都 ambiguous 交人审，但 reason 必须区分（#28 走通发现三者混记丢诊断信息）。
    """
    terms = context_terms(draft_context)
    tight = max(TOL_TIGHT, rounding_rel_tol(value_text, value_real))
    for stage, tol, derived in (
        ("tight", tight, False),
        ("widened", max(TOL_LOOSE, tight), False),
        ("derived", max(TOL_LOOSE, tight), True),
    ):
        matches = await query_fn(value_real, tol, derived, terms if derived else [])
        if not matches:
            continue
        if len(matches) == 1:
            srcs = matches[0]["sources"]
            # 同值异义护栏（KGC-CLIP 实证：头部数字 77.37 的唯一命中是 PR-AUC 行）：
            # 唯一命中但草稿与来源上下文零关键词重叠 → 降置信 + 警示，仍零 LLM
            if len(terms) >= 2:
                hay = " ".join(
                    (s.get("context", "") + " " + s.get("file_path", "")).lower()
                    for s in srcs
                )
                if not any(t in hay for t in terms):
                    return Attribution(
                        value_text,
                        value_real,
                        draft_line,
                        "attributed",
                        stage,
                        srcs,
                        0.6,
                        "唯一命中但上下文零重叠，疑同值异义（零 LLM，建议人工核）",
                    )
            return Attribution(
                value_text,
                value_real,
                draft_line,
                "attributed",
                stage,
                srcs,
                1.0,
                "唯一命中（零 LLM）",
            )
        judged = rank_candidates(draft_context, matches)
        verdict = await judge_fn(value_text, value_real, judged)
        if verdict is None:
            return Attribution(
                value_text,
                value_real,
                draft_line,
                "ambiguous",
                stage,
                [s for m in matches for s in m["sources"]],
                0.0,
                "裁判输出不可解析，候选全保留交人审",
            )
        try:
            idx = int(verdict.get("index", -1))
        except (TypeError, ValueError):
            idx = -2
        if idx == -1:
            return Attribution(
                value_text,
                value_real,
                draft_line,
                "ambiguous",
                stage,
                [s for m in matches for s in m["sources"]],
                0.0,
                "裁判拒判：" + str(verdict.get("reason", "候选均不可能是出处"))[:150],
            )
        if not (0 <= idx < len(judged)):
            return Attribution(
                value_text,
                value_real,
                draft_line,
                "ambiguous",
                stage,
                [s for m in matches for s in m["sources"]],
                0.0,
                f"裁判选择越界（index={idx}，候选 {len(judged)} 个），交人审",
            )
        m = judged[idx]
        return Attribution(
            value_text,
            value_real,
            draft_line,
            "attributed",
            f"{stage}-llm",
            m["sources"],
            float(verdict.get("confidence", 0.5)),
            str(verdict.get("reason", ""))[:200],
        )
    return Attribution(
        value_text,
        value_real,
        draft_line,
        "untraceable",
        "none",
        [],
        0.0,
        "阶梯三级均无命中——该数字无法溯源，必须人工核",
    )


# ---- #28 候选预排序与语义门控（真实数据走通的修正） ----

_STOPWORDS = frozenset(
    [
        "the",
        "a",
        "an",
        "and",
        "or",
        "of",
        "to",
        "in",
        "on",
        "for",
        "with",
        "by",
        "is",
        "are",
        "was",
        "were",
        "be",
        "been",
        "we",
        "our",
        "this",
        "that",
        "these",
        "those",
        "it",
        "its",
        "as",
        "at",
        "from",
        "into",
        "over",
        "under",
        "per",
        "vs",
        "et",
        "al",
        "table",
        "fig",
        "figure",
        "section",
        "ref",
        "cite",
        "textbf",
        "textsubscript",
        "caption",
        "begin",
        "end",
        "toprule",
        "midrule",
        "bottomrule",
    ]
)

MAX_JUDGE_CANDIDATES = 10  # 送裁判的候选上限（防候选爆炸）


def context_terms(line: str, max_terms: int = 6) -> list[str]:
    """从草稿行提取语义关键词：字母数字 token、≥3 字符、去停用词/纯数字/LaTeX 命令。

    纯本地确定性处理——草稿内容不出域，只把提取出的词用于候选过滤/门控。
    """
    out: list[str] = []
    for tok in re.findall(r"[A-Za-z][A-Za-z0-9_-]{2,}", line):
        t = tok.lower()
        if t in _STOPWORDS or t in out:
            continue
        out.append(t)
        if len(out) >= max_terms:
            break
    return out


def rank_candidates(
    draft_line: str, matches: list[dict], top_k: int = MAX_JUDGE_CANDIDATES
) -> list[dict]:
    """按草稿行与候选上下文的关键词重叠数排序截断（零 token）。

    候选爆炸（如数字 "1" 命中数千条）时，裁判面对全量列表只能拒判；
    先把语义上最相关的 top_k 送进去，其余保留在 ambiguous 的 sources 里交人审。
    """
    terms = set(context_terms(draft_line, max_terms=10))
    if not terms or len(matches) <= top_k:
        return matches[:top_k]

    def score(m: dict) -> float:
        hay = " ".join(
            (s.get("context", "") + " " + s.get("file_path", "")).lower()
            for s in m["sources"]
        )
        hits = sum(1 for t in terms if t in hay)
        # 派生匹配的措辞断层修正（d3 实证：真身 2294×0.2 的上下文是中文"实体数"，
        # 与英文草稿零词汇重叠）——同分时让大操作数（数据集基数）压过进度数字噪声
        bonus = 0.0
        if m.get("method", "").startswith("derived"):
            biggest = max(
                (abs(s.get("value_real", 0)) for s in m["sources"]), default=0.0
            )
            bonus = min(math.log10(biggest + 1), 5) / 10
        return hits + bonus

    ranked = sorted(
        enumerate(matches),
        key=lambda p: (-score(p[1]), p[0]),  # 同分保持原序
    )
    return [m for _, m in ranked[:top_k]]
