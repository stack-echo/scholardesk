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
    query_fn,
    judge_fn,
) -> Attribution:
    """预注册阶梯（ADR-006）：紧容差直查 → 放宽容差 → 派生匹配 → 无法溯源。

    query_fn(value, rel_tol, derived) -> list[match]，match = {"method": str, "sources": [dict]}
    judge_fn(value_text, value_real, matches) -> {"index","confidence","reason"} | None
    唯一命中零 LLM；多候选才调 judge_fn。
    """
    for stage, tol, derived in (
        ("tight", TOL_TIGHT, False),
        ("widened", TOL_LOOSE, False),
        ("derived", TOL_LOOSE, True),
    ):
        matches = await query_fn(value_real, tol, derived)
        if not matches:
            continue
        if len(matches) == 1:
            return Attribution(
                value_text,
                value_real,
                draft_line,
                "attributed",
                stage,
                matches[0]["sources"],
                1.0,
                "唯一命中（零 LLM）",
            )
        verdict = await judge_fn(value_text, value_real, matches)
        idx = verdict.get("index", -1) if verdict else -1
        if not (0 <= idx < len(matches)):
            return Attribution(
                value_text,
                value_real,
                draft_line,
                "ambiguous",
                stage,
                [s for m in matches for s in m["sources"]],
                0.0,
                "LLM 归属判断失败或越界，候选全保留交人审",
            )
        m = matches[idx]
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
