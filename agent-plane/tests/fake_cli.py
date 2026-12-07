"""假 CLI 工具：扮演 mineru/docling 这类命令行集成。
用法：fake_cli.py ok [args...] | fail | sleep | parse <input> <output>
"""

import sys
import time
from pathlib import Path

mode = sys.argv[1] if len(sys.argv) > 1 else "ok"

if mode == "ok":
    print("OK " + " ".join(sys.argv[2:]))
elif mode == "fail":
    print("boom: simulated parse failure", file=sys.stderr)
    sys.exit(3)
elif mode == "env":
    # 回显指定环境变量（测试注册表 env 注入）
    import os

    print(" ".join(f"{k}={os.environ.get(k, '<missing>')}" for k in sys.argv[2:]))
elif mode == "sleep":
    time.sleep(30)
elif mode == "parse":
    # 扮演解析器：读 input 的 stem，在 output 目录取向写 <stem>.md，
    # 内容含孤立成行的行号（CVPR 在审格式特征），供 strip_line_numbers 验证
    src, out_dir = Path(sys.argv[2]), Path(sys.argv[3])
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / f"{src.stem}.md").write_text(
        "# Fake Paper\n\n101\nAbstract text here.\n102\n\n## Introduction\n\n"
        "103\nBody with 3.14 inline number kept.\n104\n",
        encoding="utf-8",
    )
    print(f"parsed {src} -> {out_dir}")
else:
    print(f"unknown mode {mode}", file=sys.stderr)
    sys.exit(2)
