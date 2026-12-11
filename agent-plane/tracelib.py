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

# 数字本体：[符号] (千分位整数|普通整数)(.小数)(e/E 指数)，可带 % 或 LaTeX \% 后缀
_NUM_RE = re.compile(
    r"[+-]?(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?(?:[eE][+-]?\d+)?(?:\\%|%)?"
)
# 上下文里数字两侧的引用符不算数字一部分
_TRIM_RE = re.compile(r"^[\s$€¥]+|[\s.,;:!?)}\]]+$")

SCAN_EXTS = {".log", ".txt", ".json", ".csv", ".md", ".out", ".tsv"}
MAX_ENTRIES_PER_SCAN = 50000  # 防单个巨型日志撑爆事件流（gRPC 消息上限）


# ---- 索引卫生（#33 抽检根因 3：碎片字面误配是假阳性第二大来源） ----
# 标识符前缀：数字紧跟在字母/@/_/小数点之后 → 是标识符碎片不是数据
# （R@1 的 1、Apple M3 的 3、embeddings_v3 的 3、_80.pth 的 80、qt3045 的 3045）
def _is_ident_prefix(proc: str, start: int) -> bool:
    return start > 0 and (proc[start - 1].isalpha() or proc[start - 1] in "@_.")


# 标识符后缀：数字紧跟字母 → 碎片（"5th percentile" 的 5th、"66.0M" 的 M、
# "耗时 1320s" 的 s、"P99" 若未被前缀规则拦住）
def _is_ident_suffix(proc: str, end: int) -> bool:
    return end < len(proc) and proc[end].isalpha()


# tqdm 下载进度条整行剔除：66.0M/108M [00:56<00:31, 1.40MB/s]——全部数字都是噪声
_TQDM_SIZE_RE = re.compile(r"\d+(?:\.\d+)?[KM]B/\d+(?:\.\d+)?[KM]B")


def _is_noise_line(line: str) -> bool:
    return "█" in line or _TQDM_SIZE_RE.search(line) is not None


# 训练日志 [Epoch 99] 的 epoch 编号不是数据（同行的 Loss/Tau 保留）
_EPOCH_RE = re.compile(r"\[Epoch\s*\d+\]")

# 日期/时间戳 span：ISO 日期（可带时间）与 HH:MM(:SS)——span 内数字一律剔除
# （"2026-10-20T20:35:42" 的年/月/日/时/分/秒都是碎片，永远不是语义出处）
_DATETIME_RE = re.compile(
    r"\d{4}-\d{2}-\d{2}(?:[T ]\d{1,2}:\d{2}(?::\d{2})?)?|\d{1,2}:\d{2}(?::\d{2})?"
)

# CAS 登记号 span：2–7 位-2 位-1 位（"459-72-3"、"2453-00-1"）——化学品数据文件
# （split/清单）里成片的标识符，拆出来的片段会被当成计数/指标误配出处
# （evo-bench L2 实证：回复信 459 被判到 CAS 片段、1840 被判到 2453×0.75 伪派生）。
# 置于 datetime 之后保护；CAS 形态与日期不重叠（日期首位段恒 4 位且后两段 2 位）。
_CAS_RE = re.compile(r"(?<![\d.-])\d{2,7}-\d{2}-\d(?![\d.-])")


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
    """原文数字串 → 归一化 float；解析不了返回 None（宁缺毋假）。

    百分号两种写法：裸 %（"92.4%"）与 LaTeX 转义 \\%（"82.5\\%"）——
    后者是 #33 抽检假阴性/幅度错配的根因，抽取丢掉 \\% 会让值放大百倍。
    """
    t = _TRIM_RE.sub("", text.strip())
    if not t:
        return None
    is_percent = False
    if t.endswith("\\%"):
        is_percent = True
        t = t[:-2]
    elif t.endswith("%"):
        is_percent = True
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
    """从文本抽取全部数字条目（带行号与上下文）。

    索引卫生（#33 抽检修复 A/C）：
    - tqdm 进度条整行剔除；[Epoch N] 的 epoch 编号剔除（同行数据保留）
    - 标识符内数字剔除（R@1 / M3 / v3 / _80.pth / qt3045 / 66.0M / 5th 等碎片）
    - LaTeX "{,}" 千分位（"1{,}452" → 1452）与 "\\%" 转义百分号支持
    - 共享百分号传播：A $\\pm$ B\\% → A 也是百分数（"84.77 $\\pm$ 0.82\\%"，
      LaTeX 习惯百分号只写一次）。不向 [CI 下界, 上界] 传播——日志侧 CI 惯用
      百分刻度无符号写法（"CI = [74.94, 77.96]"），传播反而打破尺度对齐（#33 复盘）。
    """
    out: list[NumEntry] = []
    for line_no, line in enumerate(text.splitlines(), 1):
        if _is_noise_line(line):
            continue
        ctx = line.strip()[:200]
        proc = _EPOCH_RE.sub("", line).replace("{,}", ",")
        # 日期/时间戳碎片剔除（#33 复检第二轮实证 [14][17]：seed 42 被判到
        # "20:35:42" 的秒、seed 2026 被判到 "2026-10-21" 的年）——
        # 时间戳数字永远不是语义出处，按 span 剔除（同行其他数字保留）。
        protected = [m.span() for m in _DATETIME_RE.finditer(proc)]
        protected += [m.span() for m in _CAS_RE.finditer(proc)]
        # 先收集跨度与百分号标记，再做 ± 传播，最后落 NumEntry
        found: list[dict] = []
        for m in _NUM_RE.finditer(proc):
            if any(m.start() < e and m.end() > s for s, e in protected):
                continue
            if _is_ident_prefix(proc, m.start()) or _is_ident_suffix(proc, m.end()):
                continue
            raw = _TRIM_RE.sub("", m.group(0))
            if not raw or raw in ("+", "-", "."):
                continue
            v = normalize(raw)
            if v is None:
                continue
            found.append(
                {
                    "raw": raw,
                    "value": v,
                    "start": m.start(),
                    "end": m.end(),
                    "percent": raw.endswith("%"),
                }
            )
        # 共享百分号传播：无标记条目若紧邻百分号条目且间隔是 $\pm$ 连接符 → 同属百分对
        for i in range(len(found) - 1):
            cur, nxt = found[i], found[i + 1]
            if cur["percent"] or not nxt["percent"]:
                continue
            gap = proc[cur["end"] : nxt["start"]]
            cleaned = (
                gap.replace("\\pm", "")
                .replace("±", "")
                .replace("$", "")
                .replace("\\", "")
            )
            # 连接符两种写法：LaTeX $\pm$ 与 Unicode ±（ctex/xelatex 文档常见——
            # evo-bench 实证：KGC-CLIP 原始 tex 用 "88.30 ± 0.90\%"，漏判导致
            # 百分数留在 88.3 尺度、与日志侧 0.883 永不匹配）
            if ("pm" in gap or "±" in gap) and not re.search(r"[A-Za-z&]", cleaned):
                cur["value"] /= 100
                cur["raw"] += "%"
                cur["percent"] = True
        for f in found:
            out.append(
                NumEntry(
                    file_path=file_path,
                    line_no=line_no,
                    value_text=f["raw"],
                    value_real=f["value"],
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

# ---- #33 复检第三轮：巧合命中的确定性前置过滤 ----
# 小整数上界：|v|<=99 的整数是巧合命中重灾区（epoch 数/配置参数无处不在），
# 多候选全零重叠时不再送裁判（j1 86.57/j3 2502 等大值/小数值不受影响）
SMALL_INT_MAX = 99

# 草稿整数形态（"17"、"2,151"，不含小数点/指数/百分号）→ 直接匹配只接受近整数源值：
# 草稿写裸整数说明真值就是整数（计数/参数）；Loss 17.0022 被引成 "17" 不是正常舍入
_INT_TEXT_RE = re.compile(r"^[+-]?\d[\d,]*$")


def _is_int_form(value_text: str) -> bool:
    return _INT_TEXT_RE.match(value_text.strip()) is not None


def _near_int(v: float) -> bool:
    return abs(v - round(v)) <= 1e-6


# 草稿单位提示（span 后紧邻单位词）：时间/存储单位与百分数候选语义互斥
# （"0.72 s" 不该归属到 "72.25%"；"16 GB" 不该归属到百分行）
_UNIT_RE = re.compile(r"^\s*\\?\s*(ms|s|gb|mb)\b", re.IGNORECASE)


def _draft_unit(draft_context: str, value_text: str) -> str | None:
    idx = draft_context.find(value_text)
    if idx < 0:
        return None
    m = _UNIT_RE.match(draft_context[idx + len(value_text) :])
    return m.group(1).lower() if m else None


def _unit_conflicts(unit: str | None, source_value_text: str) -> bool:
    if unit is None:
        return False
    return source_value_text.rstrip().endswith("%")


def _overlap_any(terms: list[str], srcs: list[dict]) -> bool:
    """草稿术语与候选上下文是否有重叠。

    术语不足两个时视为零重叠（安全默认，#33 复检第三轮：表格行常常提不出
    有效术语——"5 (Moderate) & 81.15\\% & ..."——旧逻辑此时跳过护栏直接
    conf 1.0，80.08→Swin PR-AUC 行就是从这个洞出去的）。
    """
    if len(terms) < 2:
        return False
    hay = " ".join(
        (s.get("context", "") + " " + s.get("file_path", "")).lower() for s in srcs
    )
    return any(t in hay for t in terms)


def _sources_overlap(terms: list[str], srcs: list[dict]) -> bool:
    return _overlap_any(terms, srcs)


def _any_overlap(terms: list[str], matches: list[dict]) -> bool:
    return any(_overlap_any(terms, m["sources"]) for m in matches)


def rounding_rel_tol(value_text: str, value_real: float) -> float:
    """草稿数字的舍入区间转相对容差（#28 真实数据驱动）。

    "87.5%" 是 1 位小数 → 真值 ∈ [87.45%, 87.55%)，相对容差 ≈5.7e-4；
    "2502" 是整数 → ±0.5，相对 ≈2e-4（round(2294×0.8)=1835 的真实事故模式）。
    比盲目的固定容差有原则：容差从文本精度推导。
    LaTeX 转义百分号（"95\\%"，#33 修复 A 后该形态会进 value_text）先去反斜杠。
    """
    t = value_text.strip().rstrip("%").replace("\\", "").replace(",", "")
    mantissa = t.lower().split("e")[0]
    decimals = len(mantissa.split(".")[1]) if "." in mantissa else 0
    try:
        mag = abs(float(t)) if t and t not in ("+", "-", ".") else abs(value_real)
    except ValueError:
        mag = abs(value_real)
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
    int_form = _is_int_form(value_text)
    unit = _draft_unit(draft_context, value_text)
    for stage, tol, derived in (
        ("tight", tight, False),
        ("widened", max(TOL_LOOSE, tight), False),
        ("derived", max(TOL_LOOSE, tight), True),
    ):
        matches = await query_fn(value_real, tol, derived, terms if derived else [])
        if not matches:
            continue
        if not derived:
            # 第三轮修复（#33 复检）直接阶段的确定性前置过滤：
            # ① 整数形态草稿值只接受近整数源值（修 17→"Loss: 17.0022" 类容差巧合）
            # ② 草稿带时间/存储单位时剔除百分数候选（修 "0.72 s"→"72.25%" 类跨量纲）
            if int_form:
                matches = [
                    m
                    for m in matches
                    if any(_near_int(s.get("value_real", 0.0)) for s in m["sources"])
                ]
            if unit is not None:
                matches = [
                    m
                    for m in matches
                    if not all(
                        _unit_conflicts(unit, s.get("value_text", ""))
                        for s in m["sources"]
                    )
                ]
            if not matches:
                continue
            # ③ 小整数多候选且全部零重叠 → 直接 ambiguous 交人审，不送裁判
            # （修 "~10ms"→"(10 Epochs)" 类：裁判看不到草稿语境，小整数巧合
            # 密度太高，确认偏置不可信——j1/j3 等大值/有重叠候选不受影响）
            if (
                len(matches) > 1
                and int_form
                and abs(value_real) <= SMALL_INT_MAX
                and not _any_overlap(terms, matches)
            ):
                return Attribution(
                    value_text,
                    value_real,
                    draft_line,
                    "ambiguous",
                    stage,
                    [s for m in matches for s in m["sources"]],
                    0.0,
                    "小整数多候选且上下文零重叠，巧合命中高发区，交人审（零 LLM）",
                )
        if len(matches) == 1:
            srcs = matches[0]["sources"]
            # 同值异义护栏（KGC-CLIP 实证：头部数字 77.37 的唯一命中是 PR-AUC 行）：
            # 唯一命中但草稿与来源上下文零关键词重叠 → 降置信 + 警示，仍零 LLM
            if not _sources_overlap(terms, srcs):
                if not derived:
                    # 修复B（#33 抽检根因 2）：直接命中按精确度分级——
                    # 精确命中（值逐字在源行）：保留警告归属（d6 设计，0.6 降置信）；
                    # 容差带内近似命中（舍入/放宽）：零重叠即 ambiguous 交人审——
                    # 0.466→46.65%、0.58→58.03% 这类纯数值接近不得自信归属。
                    exact = any(
                        numbers_equal(value_real, s.get("value_real", 0.0), TOL_TIGHT)
                        for s in srcs
                    )
                    if not exact:
                        return Attribution(
                            value_text,
                            value_real,
                            draft_line,
                            "ambiguous",
                            stage,
                            srcs,
                            0.0,
                            "唯一命中为容差带内近似值且上下文零重叠，"
                            "疑同值异义，交人审（零 LLM）",
                        )
                # 派生命中豁免降级：操作数与草稿零词汇重叠是合法模式
                # （trace-bench d3：真身 2294×0.2 的上下文是中文"实体数"）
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
        # 越界是结构错误，先于置信下限诊断（否则越界会被下限吞掉丢诊断信息）
        if idx >= 0 and not (0 <= idx < len(judged)):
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
        # 裁判置信下限（#33 复检第三轮）：低置信选择本质是"无法区分却硬选"
        # （实证：77.01 五候选同值，裁判 conf 0.4 自述"无法区分"仍指了一个）——
        # 按拒判处理：派生阶段 → untraceable，直接阶段 → ambiguous 交人审。
        # 下限钉在 0.5 而非更高：j1/j3（等价多行代表选）的合法确认落在 0.5-0.6 档，
        # 更高下限会把等价类出处整个砍掉（bench 实证）
        try:
            jconf = float(verdict.get("confidence", 0.5))
        except (TypeError, ValueError):
            jconf = 0.0
        if idx >= 0 and jconf < 0.5:
            idx = -1
        if idx == -1:
            if derived:
                # 修复E（#33 复检 d7）：派生阶段裁判拒判 = 前两级无直接命中 +
                # 全部派生候选被否决 → 该数字无任何有效痕迹。
                # 拒判语义是"候选中没有有效出处"，等价于没找到——untraceable；
                # 非派生阶段（直接命中被拒）仍 ambiguous：值确实存在于日志，
                # 语义冲突是真歧义，交人审。
                return Attribution(
                    value_text,
                    value_real,
                    draft_line,
                    "untraceable",
                    stage,
                    [],
                    0.0,
                    f"裁判否决全部派生候选（{len(matches)} 个）："
                    + str(verdict.get("reason", "候选均不可能是出处"))[:120],
                )
            # 等价类兜底（#33 复检第三轮 j1 实证）：裁判面对"同一数值的多行
            # 等价记录"（同一指标跨 checkpoint/跨 run 的重复表格行）会在
            # "无法唯一确定"与"选一个代表"之间摇摆，拒判理由与值无关。
            # 全部候选值精确相等时，任一行都是合法字面出处——取预排序首位
            # 作代表性出处，conf 0.6 进警示层（报告渲染为存疑，建议人工核）。
            # 值不全等（跨刻度/容差带混合候选）不适用，照常 ambiguous。
            judged_srcs = [s for m in judged for s in m["sources"]]
            if judged_srcs and all(
                numbers_equal(value_real, s.get("value_real", 0.0), TOL_TIGHT)
                for s in judged_srcs
            ):
                return Attribution(
                    value_text,
                    value_real,
                    draft_line,
                    "attributed",
                    f"{stage}-llm",
                    judged[0]["sources"],
                    0.6,
                    "候选为同值等价多行，裁判无法唯一区分，取预排序首位为代表"
                    "（警示层，建议人工核）：" + str(verdict.get("reason", ""))[:80],
                )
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
        # 修复D（#33 抽检根因 4）：attributed 出处自证——直接归属的
        # 展示出处必须含该值（容差带内），悬空即降级交人审。
        if not derived and not any(
            numbers_equal(value_real, s.get("value_real", 0.0), tol)
            for s in m["sources"]
        ):
            return Attribution(
                value_text,
                value_real,
                draft_line,
                "ambiguous",
                stage,
                [s for m2 in matches for s in m2["sources"]],
                0.0,
                "出处自证失败：裁判所选候选的来源值与目标不符，交人审",
            )
        # 同值等价类置信上限（#33 复检第三轮 seed37 [7] 实证）：候选值精确相等时
        # 裁判没有任何值层面的判别证据，选的只能是"代表行"而非"真出处"——
        # conf 压到 0.6 警示层，报告渲染为存疑。与拒判侧的等价兜底同一原则。
        judged_srcs = [s for m2 in judged for s in m2["sources"]]
        conf = float(verdict.get("confidence", 0.5))
        reason = str(verdict.get("reason", ""))[:200]
        if judged_srcs and all(
            numbers_equal(value_real, s.get("value_real", 0.0), TOL_TIGHT)
            for s in judged_srcs
        ):
            conf = min(conf, 0.6)
            reason = "同值等价多行，为代表性出处（警示层，建议人工核）：" + reason
        return Attribution(
            value_text,
            value_real,
            draft_line,
            "attributed",
            f"{stage}-llm",
            m["sources"],
            conf,
            reason,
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

    排序与候选数量无关（修复F，#33 复检 d3 翻转根因）：曾经候选 ≤top_k 时
    短路跳过打分，大操作数 bonus 不生效——旧索引候选多触发打分（真身 ratio
    排第一），新索引只剩 2 个候选时短路让 scale 噪声按推送顺序排第一。
    """
    terms = set(context_terms(draft_line, max_terms=10))
    if not terms:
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
