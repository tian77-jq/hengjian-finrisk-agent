"""Bounded replacement for files on the same volume."""
from __future__ import annotations

import os
import time
from pathlib import Path


def replace_with_retry(tmp: str, path: Path, *, attempts: int = 4) -> None:
    """os.replace 的 Windows 加固：目标文件偶发被 AV/索引器短暂占用
    （WinError 5）时按递增间隔重试；全部失败才抛出。"""
    for i in range(attempts):
        try:
            os.replace(tmp, path)
            return
        except PermissionError:
            if i == attempts - 1:
                raise
            time.sleep(0.05 * (i + 1))
