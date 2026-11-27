"""Phase 1.1 回归测试的夹具（工厂函数在 _helpers.py）。"""
from __future__ import annotations

import pytest

from finrisk.service import Workspace


@pytest.fixture()
def ws2(tmp_path):
    """同一个数据库里的第二个工作区（用于"关闭后重开"）。"""
    return Workspace(tmp_path / "finrisk.db")
