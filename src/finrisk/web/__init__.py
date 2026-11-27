"""T6 本地工作台入口：`python -m finrisk.web`。

只监听回环地址；样例与可读文件都必须在启动时登记，前端不能提交任意路径。
"""
from __future__ import annotations

from .server import Handler, Sample, Workbench, make_server, serve  # noqa: F401

__all__ = ["Handler", "Sample", "Workbench", "make_server", "serve"]
