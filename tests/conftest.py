"""测试夹具。

样例数值来自 `fixtures/sample_601328_2026q3.json`——**人工只读核对**的冻结夹具，
不是自动抽取结果。Phase 1 不验证抽取，只验证"给定事实后"的领域/计算/事务行为。
"""
from __future__ import annotations

import json
import sys
from datetime import date
from decimal import Decimal
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from finrisk.domain import ClaimRef  # noqa: E402
from finrisk.enums import (Adjustment, Basis, ClaimType, Confirmation, PeriodType,  # noqa: E402
                           RefKind, SupportStatus, UnitCode)
from finrisk.service import Workspace  # noqa: E402

FIXTURE = ROOT / "tests" / "fixtures" / "sample_601328_2026q3.json"


@pytest.fixture()
def ws(tmp_path: Path) -> Workspace:
    w = Workspace(tmp_path / "finrisk.db")
    yield w
    w.close()


@pytest.fixture()
def task(ws: Workspace):
    return ws.new_task(seed="t1")


@pytest.fixture()
def doc(ws: Workspace, task):
    data = json.loads(FIXTURE.read_text(encoding="utf-8"))
    return ws.add_document(task, file_sha256=data["source"]["file_sha256"],
                          page_count=data["source"]["page_count"],
                          source_url=data["source"]["url"],
                          announcement_id=data["source"]["announcement_id"])


@pytest.fixture()
def sample(ws: Workspace, task, doc) -> dict:
    """返回 {id: FactRevision}，全部按人工核对值建为 confirmed_human。"""
    data = json.loads(FIXTURE.read_text(encoding="utf-8"))
    out = {}
    for f in data["facts"]:
        ev = ws.add_evidence(task, doc, page=f["page"], quote=f["quote"],
                             section_title=f["label"], locator_hint=f["column_label"])
        key = ws.fact_key(
            task, field_code=f["field_code"],
            period_start=date.fromisoformat(f["period_start"]),
            period_end=date.fromisoformat(f["period_end"]),
            period_type=PeriodType(f["period_type"]),
            unit_code=UnitCode(f["unit_code"]),
            basis=Basis(f["basis"]),
            adjustment=Adjustment.NOT_APPLICABLE,
        )
        out[f["id"]] = ws.put_fact(
            task, key, value=Decimal(f["value"]), doc=doc, evidence=ev,
            column_label=f["column_label"], raw_value_str=f["raw_value_str"],
            raw_text=f["quote"], confirmation=Confirmation.CONFIRMED_HUMAN)
    return out


@pytest.fixture()
def entity(ws: Workspace, task) -> str:
    return ws.entity(task, Basis.CONSOLIDATED)


def fact_ref(rev) -> ClaimRef:
    return ClaimRef(kind=RefKind.FACT, ref_id=rev.fact_id, revision_no=rev.revision_no)


def make_claim(ws, task, *, text="营业收入 215,653 百万元", refs, seq=1,
               support=SupportStatus.SUPPORTED, claim_type=ClaimType.NUMERIC):
    return ws.add_claim(task, text=text, claim_type=claim_type, refs=refs,
                        support=support, seq=seq)


@pytest.fixture()
def mkinput():
    """构造 CalcInput；默认期间为 2026 年 1-9 月、合并主体、人民币百万元。"""
    from finrisk.domain import CalcInput

    def _mk(role: str, value, *, unit=UnitCode.CNY_MM, currency: str = "CNY",
            entity_id: str = "ENT-X", ptype=PeriodType.DURATION_YTD,
            start: date = date(2026, 1, 1), end: date = date(2026, 9, 30),
            kind=RefKind.FACT, ref: str = "F-REF", rev: int | None = 1):
        return CalcInput(role=role, kind=kind, ref_id=ref, revision_no=rev,
                         value=Decimal(str(value)), unit_code=unit, currency=currency,
                         entity_id=entity_id, period_start=start, period_end=end,
                         period_type=ptype)

    return _mk


# --------------------------------------------------------------------------- #
# 离线外发守卫（Phase 4J J1）
# --------------------------------------------------------------------------- #
NETGUARD_DIR = ROOT / "tests" / "netguard"


def load_netguard():
    """按路径加载守卫模块，避免污染 sys.path 或与产品包重名。

    用 sys.modules 缓存同一实例：守卫是「已安装的全局 patch」，多个模块实例会
    让 `pytest.raises(guard.NetGuardBlocked)` 抓不到实际抛出的那个类。
    """
    import importlib.util
    import sys as _sys

    cached = _sys.modules.get("finrisk_netguard")
    if cached is not None:
        return cached
    spec = importlib.util.spec_from_file_location(
        "finrisk_netguard", NETGUARD_DIR / "guard.py")
    module = importlib.util.module_from_spec(spec)
    _sys.modules["finrisk_netguard"] = module
    spec.loader.exec_module(module)
    return module


@pytest.fixture(scope="session", autouse=True)
def netguard_log(tmp_path_factory):
    """整个离线套件默认阻断非回环外发，并留下可断言的阻断记录。

    这一步不是「把 real_network_calls 写死为 0」：守卫真的替换了
    getaddrinfo/connect，真的阻断并真的写日志；测试读回日志断言它触发过。
    """
    import os as _os

    log_path = tmp_path_factory.mktemp("netguard") / "blocked.jsonl"
    _os.environ["FINRISK_NETGUARD"] = "1"
    _os.environ["FINRISK_NETGUARD_LOG"] = str(log_path)
    # 让**所有**继承环境的 Python 子进程也装上守卫（sitecustomize 走 PYTHONPATH）。
    # 只在 pytest 会话内改写环境，不影响产品运行与真实联调（后者不设该开关）。
    existing = _os.environ.get("PYTHONPATH", "")
    parts = [p for p in existing.split(_os.pathsep) if p]
    if str(NETGUARD_DIR) not in parts:
        _os.environ["PYTHONPATH"] = _os.pathsep.join([str(NETGUARD_DIR)] + parts)
    module = load_netguard()
    module.install()
    try:
        yield log_path
    finally:
        module.uninstall()
        _os.environ.pop("FINRISK_NETGUARD", None)
        _os.environ.pop("FINRISK_NETGUARD_LOG", None)


@pytest.fixture()
def netguard(netguard_log):
    """给需要验证守卫本身的测试用：模块 + 日志路径。"""
    return {"module": load_netguard(), "log": netguard_log,
            "dir": NETGUARD_DIR, "src": ROOT / "src"}
