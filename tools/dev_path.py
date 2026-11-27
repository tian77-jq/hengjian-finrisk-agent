"""把本仓库的 `src/` 写进 venv 的 .pth，使 `python -m finrisk.cli` 可直接运行。

为什么不用 `pip install -e .`：本机 venv 是纯 3.13 环境，不含 setuptools，
editable 安装需要联网拉构建后端。本脚本只往 venv 的 site-packages 写一个
文本文件，不改变全局 Python，也不用任何第三方包。

用法（在 dev/finrisk 下）：
    .venv/Scripts/python.exe tools/dev_path.py

幂等：重复执行内容不变；打印写入的 .pth 路径与内容。
"""
from __future__ import annotations

import sys
import sysconfig
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src"


def main() -> int:
    if not SRC.is_dir():
        print(f"找不到源码目录：{SRC}", file=sys.stderr)
        return 2
    purelib = Path(sysconfig.get_paths()["purelib"])
    pth = purelib / "finrisk.pth"
    pth.write_text(str(SRC) + "\n", encoding="utf-8")
    print(f"python      = {sys.executable}")
    print(f"site-packages = {purelib}")
    print(f"wrote       = {pth}")
    print(f"content     = {SRC}")
    print("verify      = .venv/Scripts/python.exe -m finrisk.cli probe")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
