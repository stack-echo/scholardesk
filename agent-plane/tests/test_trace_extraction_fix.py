"""#33 抽检修复 A/C 的抽取层回归测试（修复记录见 evals/reports/trace-spotcheck-2026-12-07.md）。"""

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent.parent))

from tracelib import extract_from_text, normalize


def test_normalize_latex_percent():
    """修复A（#33 根因1）：LaTeX \\% 转义百分号 —— 抽取丢掉反斜杠会让值放大百倍。"""
    assert normalize("82.5\\%") == pytest.approx(0.825)
    assert normalize("0.82\\%") == pytest.approx(0.0082)
    # 裸 % 行为不变（回归）
    assert normalize("92.4%") == pytest.approx(0.924)


def test_extract_latex_thousands():
    """修复A：{,} 千分位（"1{,}452" → 1452，不再拆成 1 和 452）。"""
    entries = extract_from_text("P99 1{,}452 ms for MolScribe", "d.tex", "r")
    by_text = {e.value_text: e for e in entries}
    assert by_text["1,452"].value_real == pytest.approx(1452.0)
    assert "1" not in by_text and "452" not in by_text
    assert "99" not in by_text  # P99 指标名碎片剔除（修复C）


def test_extract_shared_percent_pm_propagation():
    """修复A：A $\\pm$ B\\% → A 传播为百分数（LaTeX 百分号只写一次的习惯）。"""
    entries = extract_from_text(
        "KGC-CLIP (text gallery) & 84.77 $\\pm$ 0.82\\% \\\\", "d.tex", "r"
    )
    by_text = {e.value_text: e for e in entries}
    assert by_text["84.77%"].value_real == pytest.approx(0.8477)
    assert by_text["0.82\\%"].value_real == pytest.approx(0.0082)


def test_extract_ci_bounds_not_propagated():
    """CI 边界不向百分号传播：日志侧惯用百分刻度无符号写法（"CI = [74.94, 77.96]"），
    传播会打破草稿-日志尺度对齐（#33 复盘决策，d1/d6 回归护栏）。"""
    entries = extract_from_text(
        "DECIMER & 76.45\\% [74.94, 77.96] & 96.32\\% \\\\", "d.tex", "r"
    )
    by_text = {e.value_text: e for e in entries}
    assert by_text["76.45\\%"].value_real == pytest.approx(0.7645)
    assert by_text["74.94"].value_real == pytest.approx(74.94)
    assert by_text["77.96"].value_real == pytest.approx(77.96)


def test_extract_identifier_fragments_removed():
    """修复C（#33 根因3）：标识符内数字剔除——R@1、M3、v3、_80.pth、qt3045、5th。"""
    log = (
        "Rank metrics R@1 and R@10_all assess precision\n"
        "Apple M3 CPU and multimodal_embeddings_v3.pt 2,294 实体\n"
        "resnet_wo_classification_80.pth loaded\n"
        "decimer_preds_qt3045_shard{0..7}.csv\n"
        "a 5th percentile of 0.377\n"
    )
    by_text = {e.value_text: e for e in extract_from_text(log, "d.txt", "r")}
    assert "1" not in by_text and "10" not in by_text  # R@1 / R@10_all
    assert "3" not in by_text  # M3 / v3
    assert "80" not in by_text  # _80.pth
    assert "3045" not in by_text  # qt3045（真值由 "=3045 行" 这类独立数字保留）
    assert "5" not in by_text  # 5th 序数
    # 真实数据保留
    assert by_text["2,294"].value_real == pytest.approx(2294.0)
    assert by_text["0.377"].value_real == pytest.approx(0.377)


def test_extract_tqdm_line_removed():
    """修复C：tqdm 进度条整行剔除——66.0M/108M [00:56<00:31, 1.40MB/s] 全是噪声。"""
    log = (
        "training start\n"
        " 76%|███████▋  | 82.5M/108M [01:14<00:29, 915kB/s]\n"
        "accuracy = 76.45%\n"
    )
    by_text = {e.value_text: e for e in extract_from_text(log, "t.log", "r")}
    assert list(by_text) == ["76.45%"]
    assert by_text["76.45%"].value_real == pytest.approx(0.7645)


def test_extract_epoch_number_removed_but_loss_kept():
    """修复C：[Epoch N] 的编号剔除（抽检 [18] P99→Epoch 99 误配模式），同行数据保留。"""
    entries = extract_from_text("[Epoch 99] Loss: 8.2752 | Tau: 0.0250", "t.log", "r")
    by_text = {e.value_text: e for e in entries}
    assert "99" not in by_text
    assert by_text["8.2752"].value_real == pytest.approx(8.2752)
    assert by_text["0.0250"].value_real == pytest.approx(0.025)


def test_extract_checkpoint_filename_fragments_removed():
    """修复C：checkpoint 文件名碎片剔除（抽检 [12] 80ms→_80.pth 误配模式）。"""
    entries = extract_from_text(
        "[checkpoints/ablation_arms/resnet_wo_classification_80.pth] strict 加载失败",
        "t.log",
        "r",
    )
    assert entries == []


def test_rounding_tol_latex_percent():
    """修复A 边缘回归：value_text 带 LaTeX \\% 时 rounding_rel_tol 不得崩溃
    （12-07 全量重归属实证：草稿 "95\\% paired bootstrap" 触发 float('95\\\\') 崩溃）。"""
    from tracelib import rounding_rel_tol

    # 整数百分数 ±0.5pp → rel = 0.5/95
    assert rounding_rel_tol("95\\%", 0.95) == pytest.approx(0.5 / 95.0, rel=1e-9)
    # 带小数百分数末位 ±0.5：84.77\% → 0.005/84.77
    assert rounding_rel_tol("84.77\\%", 0.8477) == pytest.approx(
        0.005 / 84.77, rel=1e-9
    )
    # 不可解析文本兜底不崩溃，退到 value_real 量级
    assert rounding_rel_tol("N/A", 42.0) > 0


def test_extract_datetime_fragments_removed():
    """复检第二轮修复（#33 [14][17] 实证）：日期/时间戳 span 内数字剔除——
    seed 42 不得被判到 "20:35:42" 的秒、seed 2026 不得被判到 ISO 日期的年。"""
    # 运行头行：2026/10/20/20/35/42 全部是时间戳碎片，同行其他数字保留
    entries = extract_from_text(
        "eval_matrix run @ 2026-10-20T20:35:42 acc=76.45%", "a.log", "r"
    )
    values = {e.value_real for e in entries}
    assert 42.0 not in values and 2026.0 not in values and 10.0 not in values
    assert 35.0 not in values and 20.0 not in values
    assert any(abs(v - 0.7645) < 1e-9 for v in values)  # 同行数据不受影响
    # 文件名里的 seed42 被标识符前缀规则剔除（d 紧跟 42）——
    # 设计意图：文件名标识符碎片不入索引（#33 复检 [14] 的正确去向）
    entries = extract_from_text(
        "checkpoints/ablation_v2/wo_graph_seed42.pth Q417clean 0.96%", "b.log", "r"
    )
    values = {e.value_real for e in entries}
    assert 42.0 not in values
    assert any(abs(v - 0.0096) < 1e-9 for v in values)
    # 独立成词的 seed 参数是合法数据，必须保留
    entries = extract_from_text("seed 42 run, seed 1234 rerun", "b2.log", "r")
    values = {e.value_real for e in entries}
    assert 42.0 in values and 1234.0 in values
    # 仅时间无日期（进度条 ETA "01:20"）同样剔除
    entries = extract_from_text("[00:02<01:20, 1.39MB/s] done 5", "c.log", "r")
    values = {e.value_real for e in entries}
    assert 20.0 not in values and 2.0 not in values
    assert 1.39 not in values  # "1.39MB/s" 下载速度被标识符后缀规则剔除（噪声）
    assert 5.0 in values


def test_extract_shared_percent_unicode_pm_propagation():
    """Unicode ± 同样触发共享百分号传播（evo-bench 实证：KGC-CLIP 原始 tex 用
    "88.30 ± 0.90\\%"，ctex/xelatex 文档无 $\\pm$——漏判会让 88.30 留在 88.3
    尺度，与日志侧 0.883 永不匹配）。"""
    entries = extract_from_text(
        "0 (Pristine)  & 83.22 ± 1.05\\% & 90.11 ± 0.85\\% & 88.30 ± 0.90\\% \\\\",
        "d.tex",
        "r",
    )
    by_text = {e.value_text: e for e in entries}
    assert by_text["88.30%"].value_real == pytest.approx(0.883)
    assert by_text["83.22%"].value_real == pytest.approx(0.8322)
    assert by_text["0.90\\%"].value_real == pytest.approx(0.009)


def test_extract_cas_numbers_protected():
    """CAS 登记号整段剔除（evo-bench L2 实证）：split/清单文件里的 CAS 号是标识符，
    片段（"459-72-3" 的 459、"2453-00-1" 的 2453）会被误当计数/指标配出处。"""
    entries = extract_from_text(
        '"8002-09-3",\n"459-72-3",\n"2453-00-1",\ncount = 1840', "s.json", "r"
    )
    values = {e.value_real for e in entries}
    assert 459.0 not in values and 72.0 not in values
    assert 2453.0 not in values and 8002.0 not in values
    assert 1840.0 in values  # 同行普通数字不受影响
    # 非 CAS 形态的连字符数字链本就被标识符规则整体剔除（既有设计），CAS 保护不回归它
    entries = extract_from_text("range 1234-56-78 ok", "b.log", "r")
    assert entries == []
