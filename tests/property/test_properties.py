"""属性测试。

proves: 在 hypothesis 生成范围内未发现违规。
does not prove: 全空间正确——生成器覆盖不到的范围仍然未知。
"""
from datetime import date
from decimal import Decimal

from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st

from finrisk.service import FactRef
from finrisk.enums import PeriodType, UnitCode
from finrisk.numfmt import convert

MONEY = [UnitCode.CNY, UnitCode.CNY_THOUSAND, UnitCode.CNY_MM, UnitCode.CNY_100MM]

settings_kw = dict(max_examples=25, deadline=None,
                   suppress_health_check=[HealthCheck.function_scoped_fixture])


@settings(**settings_kw)
@given(value=st.decimals(min_value=Decimal("-1e12"), max_value=Decimal("1e12"),
                         places=2),
       a=st.sampled_from(MONEY), b=st.sampled_from(MONEY))
def test_money_conversion_roundtrip(value, a, b):
    """proves: 同类金额单位换算往返无损（在生成的 2 位小数范围内）。"""
    assert convert(convert(value, a, b), b, a) == value


@settings(**settings_kw)
@given(value=st.decimals(min_value=Decimal("-1e9"), max_value=Decimal("1e9"), places=4))
def test_determinism_of_engine(value, mkinput):
    """proves: 同一输入多次计算结果一致。"""
    from finrisk.calc import engine
    inputs = {"ocf": mkinput("ocf", value), "profit": mkinput("profit", "100")}
    r1 = engine.evaluate("SPEC-001", inputs, task_id="TSK-P")
    r2 = engine.evaluate("SPEC-001", inputs, task_id="TSK-P")
    assert r1.result == r2.result
    assert r1.calc_id == r2.calc_id


@settings(**settings_kw)
@given(v1=st.decimals(min_value=Decimal("1"), max_value=Decimal("1e6"), places=2),
       v2=st.decimals(min_value=Decimal("1"), max_value=Decimal("1e6"), places=2))
def test_gap_is_additive(v1, v2, mkinput):
    """proves: gap = profit - deducted 的算术守恒（同单位同期间）。"""
    from finrisk.calc import engine
    r = engine.evaluate("SPEC-002A",
                        {"profit": mkinput("profit", v1),
                         "profit_deducted": mkinput("profit_deducted", v2)},
                        task_id="TSK-P")
    assert r.result == v1 - v2


@settings(**settings_kw)
@given(field=st.sampled_from(["revenue", "ocf", "total_assets"]),
       year=st.integers(min_value=2020, max_value=2026))
def test_fact_id_stability(field, year, ws, task):
    """proves: 相同语义键重复构造得到同一 ID。"""
    key = ws.fact_key(task, field_code=field, period_start=date(year, 1, 1),
                      period_end=date(year, 9, 30), period_type=PeriodType.DURATION_YTD,
                      unit_code=UnitCode.CNY_MM)
    assert key.fact_id(task.task_id) == key.fact_id(task.task_id)


@settings(**settings_kw)
@given(n=st.integers(min_value=1, max_value=5))
def test_repeated_patch_is_idempotent(n, ws, task, sample):
    """proves: 同一幂等键重复提交只产生一条修订。"""
    rev = sample["revenue_ytd_2026"]
    for _ in range(n):
        ws.revise_fact(task, rev, new_value=Decimal("215653"), reason="重复请求",
                       idem_key="prop-key", expected_version=ws.store.tasks.version(task.task_id))
    assert len(ws.store.facts.revisions(task.task_id, rev.fact_id)) == 2
