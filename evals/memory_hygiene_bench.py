"""memory-hygiene-bench（issue #42 验收）：演进记忆集上的无损整理断言。

构造一个模拟"演进中的记忆库"：N 条关键事实 + 精确重复 + 近似重复 + 过期
+ 漂移噪声。跑完整治理管线（scan → 批准全部 remove_entry 提案 → apply），断言：

1. 信息保留率 100%：N 条关键事实整理后一条不丢（整理前 N → 整理后仍 N）；
2. 重复被清除：精确重复只保留一份；
3. 受控边界：review 类标记（漂移/过期）未被自动执行，原文仍在。

纯确定性，不打 LLM。用法：python evals/memory_hygiene_bench.py
"""

import json
import sys
import tempfile
import time
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "agent-plane"))

import memory  # noqa: E402
import memory_hygiene as mh  # noqa: E402

# 十条关键事实（N=10）：整理后必须全部存活
KEY_FACTS = [
    "判据① watchdog 检出率 ≥95%，P95 延迟 <5s。",
    "判据② 门禁注入测试 20 条应拦全拦、误拦为 0。",
    "判据③ trace-bench 核心 7/7，judge 3/3。",
    "判据④ 对照实验 token 降 ≥30%，实测 -94.2%。",
    "judge 模型选型：qwen-max，与开发模型不同家。",
    "数据分级：L0 公开、L1 内部、L2 敏感，未定级默认 L1。",
    "扰动集共 40 条，句子级数字替换。",
    "MinerU 主力解析，Docling 备。",
    "Redis Stream 键 rw:stream:tasks，消费组 agents。",
    "审计落 SQLite，append-only，查询可统计。",
]


def build_evolving_memory(mem_dir: Path, now: float) -> None:
    """演进记忆库：关键事实 + 各类卫生噪声。"""
    for i, fact in enumerate(KEY_FACTS):
        memory.write_entry("评审与设计", fact, f"fact-{i}", memory_dir=mem_dir, now=now)
    # 噪声 1：两条精确重复（模拟 AI 重复写入）
    memory.write_entry("评审与设计", KEY_FACTS[0], "dup-1", memory_dir=mem_dir, now=now)
    memory.write_entry("评审与设计", KEY_FACTS[3], "dup-2", memory_dir=mem_dir, now=now)
    # 噪声 2：漂移——旧条目里的过时数字（与 fact-6 同签名不同值）
    memory.write_entry(
        "评审与设计",
        "扰动集共 38 条，句子级数字替换。",
        "drift-old",
        memory_dir=mem_dir,
        now=now - 45 * 86400,
    )
    # 噪声 3：过期——60 天前且无人引用的旧结论
    memory.write_entry(
        "旧存档",
        "早期方案曾考虑 MySQL，后改 SQLite。",
        "stale",
        memory_dir=mem_dir,
        now=now - 60 * 86400,
    )


def count_present_facts(mem_dir: Path, facts: list[str]) -> int:
    text = ""
    topics_dir = mem_dir / "topics"
    for p in topics_dir.glob("*.md"):
        text += p.read_text(encoding="utf-8") + "\n"
    return sum(1 for f in facts if f in text)


def main() -> int:
    now = time.time()
    with tempfile.TemporaryDirectory(prefix="hygiene-bench-") as td:
        mem_dir = Path(td)
        build_evolving_memory(mem_dir, now)

        before = count_present_facts(mem_dir, KEY_FACTS)
        scan = mh.run_scan(mem_dir, now=now)

        # 批准全部 remove_entry 提案（HITL 等价物：bench 里"人"就是断言脚本）
        applied = 0
        for p in scan["proposals"]:
            rec = mh.apply_proposal(mem_dir, p, approved=True, now=now)
            applied += int(rec["applied"])

        after = count_present_facts(mem_dir, KEY_FACTS)
        flags = scan["review_flags"]
        result = {
            "key_facts_before": before,
            "key_facts_after": after,
            "retention": after / len(KEY_FACTS),
            "exact_duplicates_found": scan["exact_duplicates"],
            "applied": applied,
            "drift_flags": flags["drift"],
            "stale_flags": flags["stale"],
        }
        print(json.dumps(result, ensure_ascii=False, indent=2))

        ok = True
        # 判据 1：信息保留率 100%
        if after != len(KEY_FACTS) or before != len(KEY_FACTS):
            print(f"FAIL: 保留率 {after}/{len(KEY_FACTS)}，要求 100%")
            ok = False
        # 判据 2：两条精确重复都被发现并执行
        if scan["exact_duplicates"] != 2 or applied != 2:
            print(f"FAIL: 精确重复 {scan['exact_duplicates']}/执行 {applied}，预期各 2")
            ok = False
        # 判据 3：漂移与过期都被标记（且未被自动执行）
        if flags["drift"] < 1:
            print("FAIL: 漂移未检出（旧扰动集数字 38 vs 40）")
            ok = False
        if flags["stale"] < 1:
            print("FAIL: 过期未检出（60 天无人引用条目）")
            ok = False
        if ok:
            print("PASS: memory-hygiene-bench 全部断言通过")
            return 0
        return 1


if __name__ == "__main__":
    sys.exit(main())
