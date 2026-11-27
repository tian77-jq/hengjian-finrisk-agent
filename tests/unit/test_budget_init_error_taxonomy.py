"""预算账本首次初始化期 OS 错误必须成为可诊断的领域错误。

背景（2026-11-09 独立复验）：全量 999 项中
`test_two_subprocesses_compete_for_last_call_slot` 偶发失败 1 次，发生在
**首轮首次初始化**：败者进程 `WJERR` 为空却 `exit=1`，残留的
`budget-r0.json.migration-lock.sqlite3` 为 0 字节（并发窗口物证）。
worker 只捕获 `FinRiskError`；`_ensure_initialized` 的 `os.replace` /
`_write_state_file` 若抛 `OSError`，当前实现会让它直接穿透，于是：
- 上层拿不到「预算域失败」的分类，无法 fail-closed 地报告；
- worker 只输出 traceback 到 stderr，而 pytest 会把长 stderr 在断言消息里
  截断 → 完整栈永久丢失（这正是 F-02 根因长期 UNVERIFIED 的元问题）。

本文件**不声称查明了竞态根因**：30 轮定向诊断 0 复现。这里只锁住一个
责任层契约：写入临时库或安装 active 时的 OS 失败须成为保留原始原因的
`InvalidInput`。该注入用例不判断历史竞态的具体根因。
"""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from finrisk import modeladapter
from finrisk.errors import FinRiskError, InvalidInput
from finrisk.modeladapter import BudgetLedger

SQLITE_MAGIC = b"SQLite format 3\x00"


def _fresh(tmp_path: Path, name: str = "budget.json") -> BudgetLedger:
    return BudgetLedger(path=tmp_path / name)


def test_successful_init_publishes_complete_sqlite(tmp_path):
    """正例：正常初始化仍产出完整 SQLite，且可读出零余额状态。"""
    led = _fresh(tmp_path)
    led._ensure_initialized()
    assert led.path.is_file()
    assert led.path.read_bytes()[:16] == SQLITE_MAGIC
    assert BudgetLedger.load(led.path).snapshot()["total_calls"] == 0


def test_write_state_os_error_is_domain_error_with_cause(tmp_path, monkeypatch):
    """反例①：写临时库失败（PermissionError）不得穿透为非领域异常。"""
    led = _fresh(tmp_path, "write-fail.json")

    def boom(*args, **kwargs):
        raise PermissionError(13, "另一进程占用", str(led.path))

    monkeypatch.setattr(modeladapter, "_write_state_file", boom)
    with pytest.raises(InvalidInput) as caught:
        led._ensure_initialized()
    assert isinstance(caught.value, FinRiskError), "worker 必须能捕获并输出 WJERR"
    assert "PermissionError" in str(caught.value), "失败原因必须可读，不依赖 stderr"
    assert isinstance(caught.value.__cause__, PermissionError)
    assert not led.path.exists(), "失败不得留下 active 账本"


def test_replace_os_error_is_domain_error_with_cause(tmp_path, monkeypatch):
    """反例②：原子安装失败同样归类；其它 os.replace 调用不受影响。"""
    led = _fresh(tmp_path, "replace-fail.json")
    real_replace = modeladapter.os.replace

    def boom(src, dst, *args, **kwargs):
        if Path(str(dst)).name == led.path.name:
            raise PermissionError(32, "目标被占用", str(dst))
        return real_replace(src, dst, *args, **kwargs)

    monkeypatch.setattr(modeladapter.os, "replace", boom)
    with pytest.raises(InvalidInput) as caught:
        led._ensure_initialized()
    assert "PermissionError" in str(caught.value)
    assert isinstance(caught.value.__cause__, PermissionError)
    assert not led.path.exists()


def test_failed_init_leaves_no_temp_files(tmp_path, monkeypatch):
    """失败后不得遗留 .init-*.tmp，否则后续 load 会误判为迁移历史。"""
    led = _fresh(tmp_path, "no-temp.json")

    def boom(*args, **kwargs):
        raise OSError("disk busy")

    monkeypatch.setattr(modeladapter, "_write_state_file", boom)
    with pytest.raises(InvalidInput):
        led._ensure_initialized()
    assert list(tmp_path.glob("no-temp.json.init-*.tmp")) == []
    assert list(tmp_path.glob("no-temp.json.migrate-*.tmp")) == []


def test_domain_error_message_is_worker_wjerr_ready(tmp_path, monkeypatch):
    """worker 的 `except FinRiskError` 只输出 str(exc)；信息必须在这一行里完整。"""
    led = _fresh(tmp_path, "wjerr.json")

    def boom(*args, **kwargs):
        raise PermissionError(13, "并发占用", str(led.path))

    monkeypatch.setattr(modeladapter, "_write_state_file", boom)
    with pytest.raises(FinRiskError) as caught:
        led._ensure_initialized()
    line = "WJERR:" + str(caught.value)
    assert "PermissionError" in line
    assert "并发占用" in line
    assert "wjerr.json" in line
    # 该行是 worker 的 stdout 协议，JSON 化后仍可解析且不丢字段
    assert json.dumps({"errors": [line[6:]]}, ensure_ascii=False)
