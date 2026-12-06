#!/usr/bin/env python3
"""判据③溯源测量脚本——占位（issue #43 只立框架，F4 产物 W5 就位后填实）。

计划口径（评测设计 §6）：
- 扰动集自动断言：trace-bench 数字扰动样本 → 溯源结论正确率
- 跨会话脚本：session A 建索引、session B 查，正确率 100%
"""


def main() -> None:
    raise SystemExit(
        "trace-bench 未就位：扰动集是 F4 产物（W5，#26-#28）。"
        "本脚本先冻结接口位置，W5 填实，不许 W6 现写。"
    )


if __name__ == "__main__":
    main()
