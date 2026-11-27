"""feature23 A1：业务规则表 TaskProfile 契约（ResearchTaskContract.md §业务规则表）。

覆盖：未知类型拒绝；risk 默认兼容；invest_research 可创建；wealth_edu 入口未开放；
能力（implemented / entry_open）与运行状态（model_available / real_task_accepted）分开，
不允许一个布尔值掩盖差异。
"""
from __future__ import annotations

import pytest

from finrisk.errors import InvalidInput
from finrisk.task_profiles import TASK_PROFILES, get_profile, require_open_entry


def test_unknown_task_type_is_rejected_not_defaulted_to_risk():
    with pytest.raises(InvalidInput, match="未知任务类型"):
        get_profile("market_making")
    with pytest.raises(InvalidInput, match="未知任务类型"):
        get_profile("")
    with pytest.raises(InvalidInput, match="未知任务类型"):
        get_profile("risk_review ")  # 尾随空格也不放行


def test_risk_review_default_compatible():
    p = get_profile("risk_review")
    assert p.entry_open and p.implemented
    # 能力与运行状态分开：risk_review 接口已实现，但真实任务验收未通过
    #（EVAL-037 真实小样停在检查点，真人逐断言 0 条）。
    assert p.real_task_accepted is False


def test_invest_research_open_with_scoped_metrics():
    p = get_profile("invest_research")
    assert p.entry_open and p.implemented
    assert p.supported_metrics == ("revenue_ytd", "net_profit_parent_ytd", "ocf_ytd")
    # 模型可用性与接口实现是两个状态：研究链路真实模型任务尚未验收
    assert p.model_available is False
    assert p.real_task_accepted is False


def test_wealth_edu_has_standalone_entry_but_no_task_entry():
    """第三类业务：接口已实现、有独立成品入口，但**不走统一任务接口**。

    这条区分是刻意的：统一 `new_task` 建出来的任务必然带发行人/证券/期间，
    让第三类业务走那条路，等于用假身份冒充财报核验（任务书 C 段）。
    """
    p = get_profile("wealth_edu")
    assert p.implemented is True
    assert p.entry_open is False
    assert p.entry_mode == "standalone"
    assert "wealth-review" in p.status_note
    assert p.real_task_accepted is False       # 真人验收 0 条，不许写成已验收
    with pytest.raises(InvalidInput, match="入口未开放"):
        require_open_entry("wealth_edu")


def test_standalone_entry_cannot_claim_task_entry():
    """`standalone` 与 `entry_open=True` 同时出现必须当场失败。"""
    from finrisk.task_profiles import TaskProfile

    with pytest.raises(ValueError, match="standalone"):
        TaskProfile(task_type="x", display_name="x", entry_open=True,
                    implemented=True, supported_metrics=(), calc_specs=(),
                    document_roles=(), model_available=False,
                    real_task_accepted=False, status_note="x",
                    entry_mode="standalone")
    with pytest.raises(ValueError, match="entry_mode"):
        TaskProfile(task_type="x", display_name="x", entry_open=False,
                    implemented=True, supported_metrics=(), calc_specs=(),
                    document_roles=(), model_available=False,
                    real_task_accepted=False, status_note="x",
                    entry_mode="whatever")


def test_profiles_registry_is_closed_set():
    assert set(TASK_PROFILES) == {"risk_review", "invest_research", "wealth_edu"}
    # 每个登记项都必须写明状态注记，不允许空注记掩盖未实现项
    for name, p in TASK_PROFILES.items():
        assert p.status_note.strip(), name
        assert p.task_type == name


def test_service_new_task_routes_by_profile(tmp_path):
    from datetime import date
    from finrisk.service import Workspace

    with Workspace(tmp_path / "ws.db") as w:
        t = w.new_task(seed="profiles-default")
        assert t.task_type == "risk_review"

        t2 = w.new_task(seed="profiles-invest", task_type="invest_research")
        assert t2.task_type == "invest_research"

        with pytest.raises(InvalidInput, match="未知任务类型"):
            w.new_task(seed="profiles-unknown", task_type="scoreboard")

        with pytest.raises(InvalidInput, match="入口未开放"):
            w.new_task(seed="profiles-wealth", task_type="wealth_edu")
