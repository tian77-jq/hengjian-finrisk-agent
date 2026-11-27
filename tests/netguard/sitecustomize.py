"""让 Python 子进程也装上离线外发守卫。

Python 启动时若在 sys.path 找到本模块会自动 import。测试把本目录加入
PYTHONPATH 并设置 FINRISK_NETGUARD=1 后，任何继承该环境的子进程（含真实
CLI 子进程）都会在建立连接前被同一守卫约束。

按路径直接加载 guard.py，避免依赖 sys.path 顺序或包名冲突。
"""
from __future__ import annotations

import importlib.util
import os
import pathlib

if os.environ.get("FINRISK_NETGUARD") == "1":
    _guard_path = pathlib.Path(__file__).with_name("guard.py")
    _spec = importlib.util.spec_from_file_location("finrisk_netguard", _guard_path)
    if _spec and _spec.loader:
        _mod = importlib.util.module_from_spec(_spec)
        _spec.loader.exec_module(_mod)
        _mod.install()
