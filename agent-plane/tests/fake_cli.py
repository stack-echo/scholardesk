"""假 CLI 工具：扮演 mineru/docling 这类命令行集成。
用法：fake_cli.py ok [args...] | fail | sleep
"""

import sys
import time

mode = sys.argv[1] if len(sys.argv) > 1 else "ok"

if mode == "ok":
    print("OK " + " ".join(sys.argv[2:]))
elif mode == "fail":
    print("boom: simulated parse failure", file=sys.stderr)
    sys.exit(3)
elif mode == "sleep":
    time.sleep(30)
else:
    print(f"unknown mode {mode}", file=sys.stderr)
    sys.exit(2)
