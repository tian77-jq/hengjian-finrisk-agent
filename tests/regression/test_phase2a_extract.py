"""Phase 2A 回归：本地 PDF 抽取闭环（全部从服务入口触发，不测辅助函数）。

样本是比赛材料里的真实季报（只读）。测试**不读** `tests/fixtures`：
字段值与期间全部来自 PDF 的文本层与表格结构。
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
from datetime import date
from decimal import Decimal
from pathlib import Path

import pytest

from finrisk.enums import Confirmation
from finrisk.extract import WANTS, Want, extract_report
from finrisk.extract.persist import persist_report
from finrisk.extract.verify import (CALC_PLAN, build_claims, disclosure_checks, run_plan)
from finrisk.service import FactRef, Workspace

PDF = Path(r"D:\Financial Agent\ECV2026-财报核验风险线索Agent\data\601328_2026Q3.pdf")
START, END = date(2026, 1, 1), date(2026, 9, 30)
ROOT = Path(__file__).resolve().parents[2]

# 故意指向"披露成一句话"的单元格：这类格子无法唯一还原成数字
ROE_YOY = Want("roe_yoy", "roe_yoy", "加权平均净资产收益率同比",
               "加权平均净资产收益率", "current_ytd", kind="yoy")


@pytest.fixture(scope="session")
def pdf_bytes() -> bytes:
    assert PDF.exists(), f"样本 PDF 不存在：{PDF}"
    return PDF.read_bytes()


@pytest.fixture(scope="session")
def report(pdf_bytes):
    return extract_report(pdf_bytes, file_name=PDF.name, start=START, end=END)


@pytest.fixture()
def ws3(tmp_path):
    w = Workspace(tmp_path / "finrisk.db")
    yield w
    w.close()


@pytest.fixture()
def task3(ws3):
    return ws3.new_task(seed="phase2a")


# --------------------------------------------------------------------------- #
# 1. 九项核心输入 + 每股收益
# --------------------------------------------------------------------------- #
EXPECT = {
    "revenue_ytd_2026": ("215653", "CNY_MM", 12),
    "revenue_ytd_2025": ("199645", "CNY_MM", 12),
    "revenue_q3_2026": ("73310", "CNY_MM", 12),
    "revenue_yoy_disclosed": ("8.02", "PCT", 2),
    "profit_ytd_2026": ("74262", "CNY_MM", 2),
    "profit_deducted_ytd_2026": ("73966", "CNY_MM", 2),
    "ocf_ytd_2026": ("212631", "CNY_MM", 2),
    "assets_end_2026": ("16476080", "CNY_MM", 2),
    "assets_begin_2026": ("15548388", "CNY_MM", 2),
    "assets_yoy_disclosed": ("5.97", "PCT", 2),
    "eps_ytd_2026": ("0.79", "CNY_PER_SHARE", 2),
}


def test_extracts_nine_core_inputs_plus_eps(report):
    # Phase 2B 增加"资产总额增减(%)"披露值，用来把"重算成功"和"与披露一致"分开
    assert len(report.fields) == 11
    for field in report.fields:
        want_value, want_unit, want_page = EXPECT[field.want.code]
        assert field.ok, f"{field.want.code} 未抽到：{field.status} {field.gaps}"
        assert field.value == Decimal(want_value), field.want.code
        assert field.unit.value == want_unit, field.want.code
        assert field.page == want_page, field.want.code


def test_every_field_has_traceable_provenance(report):
    for field in report.fields:
        assert field.row_label, field.want.code
        assert field.column_label, field.want.code
        assert field.raw_value_str, field.want.code
        assert "|" in field.quote, field.want.code
        assert field.period is not None, field.want.code


def test_periods_come_from_table_headers_not_from_guess(report):
    ytd = report.by_code("revenue_ytd_2026")
    prior = report.by_code("revenue_ytd_2025")
    q3 = report.by_code("revenue_q3_2026")
    assert (ytd.period.start, ytd.period.end) == (date(2026, 1, 1), date(2026, 9, 30))
    assert (prior.period.start, prior.period.end) == (date(2025, 1, 1), date(2025, 9, 30))
    assert (q3.period.start, q3.period.end) == (date(2026, 7, 1), date(2026, 9, 30))


# --------------------------------------------------------------------------- #
# 2. 单季与累计不能混
# --------------------------------------------------------------------------- #
def test_quarter_and_ytd_are_not_mixed(report):
    """未混列必须由**期间、列、位置**证明，不能靠"数值恰好不同"。
    两者恰好相等是合法情形（Phase 2B 已删掉该错误约束）。"""
    q3 = report.by_code("revenue_q3_2026")
    ytd = report.by_code("revenue_ytd_2026")
    assert q3.page == ytd.page == 12
    assert q3.row_label == ytd.row_label
    assert q3.period.key != ytd.period.key
    assert q3.column_label != ytd.column_label
    names = {c.name for c in report.cross_checks if c.ok}
    assert "单季/累计同表同行" in names
    assert "单季/累计期间不同" in names
    assert "单季/累计取自不同列" in names
    assert not any("单季值不等于累计值" in c.name for c in report.cross_checks)


def test_disclosed_yoy_uses_direct_prior_year_figure(ws3, task3, report):
    """上年同期营业收入必须来自原文披露值，反算只作精度检查。

    Phase 2B：这条判定从抽取层搬到 `verify.disclosure_checks`，
    复用 CalcSpec SPEC-004 的容差对象，抽取层不再自带公式与阈值。
    """
    prior = report.by_code("revenue_ytd_2025")
    assert prior.ok and prior.page == 12
    assert prior.column_label.startswith("1月1日至9月30日止9个月期间")
    assert "2025年" in prior.column_label

    persist_report(ws3, task3, report)
    outcomes = run_plan(ws3, task3)
    assert outcomes["SPEC-004"].applied, outcomes["SPEC-004"].detail
    checks = {c.name: c for c in disclosure_checks(ws3, task3, outcomes)}
    assert checks["同比重算与披露值一致"].ok, checks["同比重算与披露值一致"].detail
    assert "half_unit" in checks["同比重算与披露值一致"].detail


# --------------------------------------------------------------------------- #
# 3. 括号负数 / 千分位 / 脚注 / 合法单位差
# --------------------------------------------------------------------------- #
def test_parentheses_negative_on_real_cell(report):
    probe = report.probes[0]
    assert probe["found"] and probe["ok"]
    assert probe["raw"] == "(55,795)"
    assert probe["value"] == "-55795"


def test_thousands_separator_is_parsed(report):
    assets = report.by_code("assets_end_2026")
    assert assets.raw_value_str == "16,476,080"
    assert assets.value == Decimal("16476080")


def test_footnote_markers_do_not_leak_into_values(report):
    deducted = report.by_code("profit_deducted_ytd_2026")
    eps = report.by_code("eps_ytd_2026")
    assert deducted.footnotes == ("1",)
    assert eps.footnotes == ("2",)
    assert deducted.value == Decimal("73966")
    assert eps.value == Decimal("0.79")


def test_per_share_unit_is_a_declared_difference_not_a_conflict(report):
    eps = report.by_code("eps_ytd_2026")
    assert eps.status == "ok"
    assert eps.unit.value == "CNY_PER_SHARE"
    unit_check = next(c for c in eps.checks if c.name == "单位一致性")
    assert unit_check.ok
    assert "独立声明" in unit_check.detail
    assert "CNY_MM" in unit_check.detail       # 表级单位是百万元

    yoy = report.by_code("revenue_yoy_disclosed")
    assert yoy.status == "ok" and yoy.unit.value == "PCT"


# --------------------------------------------------------------------------- #
# 4. 结果稳定 + 重复处理幂等
# --------------------------------------------------------------------------- #
def test_results_are_stable_across_runs(pdf_bytes, report):
    again = extract_report(pdf_bytes, file_name=PDF.name, start=START, end=END)
    assert again.as_dict()["fields"] == report.as_dict()["fields"]
    assert again.as_dict()["cross_checks"] == report.as_dict()["cross_checks"]


def test_reprocessing_same_pdf_is_idempotent(ws3, task3, report):
    first = persist_report(ws3, task3, report)
    second = persist_report(ws3, task3, report)

    assert first.document.doc_id == second.document.doc_id
    assert second.document_reused is True
    assert [f.reused for f in second.facts] == [True] * len(second.facts)
    assert [f.revision_no for f in first.facts] == [f.revision_no for f in second.facts]

    n_rev = ws3.store.conn.execute("SELECT COUNT(*) FROM fact_revision").fetchone()[0]
    assert n_rev == len(report.fields)
    n_ev = ws3.store.conn.execute("SELECT COUNT(*) FROM evidence").fetchone()[0]
    assert n_ev < len(report.fields)            # 同一原文行被多条事实共用


def test_two_tasks_with_same_pdf_do_not_collide(ws3, report):
    t1 = ws3.new_task(seed="phase2a-a")
    t2 = ws3.new_task(seed="phase2a-b")
    a = persist_report(ws3, t1, report)
    b = persist_report(ws3, t2, report)

    assert a.document.doc_id != b.document.doc_id
    assert b.document_reused is False
    assert {f.fact_id for f in a.facts}.isdisjoint({f.fact_id for f in b.facts})
    for field in a.facts:
        assert field.revision_no == 1


# --------------------------------------------------------------------------- #
# 5. 未确认 / 存疑 → 保留缺口并阻止计算
# --------------------------------------------------------------------------- #
def test_unconfirmed_facts_block_calculation(ws3, task3, report):
    persisted = persist_report(ws3, task3, report, rule_confirm=False)
    assert set(persisted.unconfirmed) == {f.want.code for f in report.fields}

    outcomes = run_plan(ws3, task3)
    assert set(outcomes) == set(CALC_PLAN)
    for code, outcome in outcomes.items():
        assert outcome.status == "blocked", f"{code} 不该算出结果：{outcome.result}"
        assert "confirmation" in outcome.detail, outcome.detail

    n_calc = ws3.store.conn.execute("SELECT COUNT(*) FROM calculation").fetchone()[0]
    assert n_calc == 0


def test_rule_confirmed_facts_pass_the_gate(ws3, task3, report):
    persisted = persist_report(ws3, task3, report)
    assert persisted.unconfirmed == []
    assert all(f.confirmation is Confirmation.CONFIRMED_RULE for f in persisted.facts)

    outcomes = run_plan(ws3, task3)
    assert all(o.status == "applied" for o in outcomes.values()), {
        c: o.detail for c, o in outcomes.items()}
    assert all(o.publishable for o in outcomes.values())
    assert str(outcomes["SPEC-004"].result) == "8.0182"


def test_ambiguous_cell_keeps_gap_and_blocks_calculation(ws3, task3, pdf_bytes):
    """人为指定一个"披露成一句话"的单元格：必须留缺口，且计算被拒。"""
    mixed = extract_report(pdf_bytes, file_name=PDF.name, start=START, end=END,
                           wants=WANTS + (ROE_YOY,))
    roe = mixed.by_code("roe_yoy")
    assert roe.status == "ambiguous"
    assert roe.value is None
    assert roe.raw_value_str == "下降0.38个百分点"
    assert any("无法唯一还原" in g for g in roe.gaps)

    persisted = persist_report(ws3, task3, mixed)
    roe_fact = persisted.ref("roe_yoy")
    assert roe_fact is not None
    assert roe_fact.value is None
    assert roe_fact.confirmation is Confirmation.UNCONFIRMED
    assert "roe_yoy" in persisted.unconfirmed

    rev = ws3.store.facts.get_revision(task3.task_id, roe_fact.fact_id,
                                       roe_fact.revision_no)
    with pytest.raises(Exception) as exc:
        ws3.run_calc(task3, "SPEC-004", {
            "current": FactRef.of(persisted.ref("revenue_ytd_2026").revision),
            "prior_direct": FactRef.of(persisted.ref("revenue_ytd_2025").revision),
            "disclosed_yoy": FactRef.of(rev),
        })
    assert "value_missing" in str(exc.value) or "confirmation" in str(exc.value)


# --------------------------------------------------------------------------- #
# 6. 上下游完整失效
# --------------------------------------------------------------------------- #
def test_revising_a_fact_invalidates_calc_and_claim(ws3, task3, report):
    from finrisk.domain import ClaimRef
    from finrisk.enums import (ClaimType, ReviewDecision, SupportStatus)
    from finrisk.enums import RefKind

    persisted = persist_report(ws3, task3, report)
    outcomes = run_plan(ws3, task3)
    calc = ws3.store.calcs.get(task3.task_id, outcomes["SPEC-004"].calc_id)
    assert calc.invalidated is False

    claim = ws3.add_claim(
        task3, text=f"营业收入同比 {outcomes['SPEC-004'].result}%",
        claim_type=ClaimType.NUMERIC,
        refs=(ClaimRef(kind=RefKind.CALC, ref_id=calc.calc_id),),
        support=SupportStatus.SUPPORTED)
    ws3.review_claim(task3, claim, decision=ReviewDecision.ACCEPT, reviewer="t")

    rev = persisted.ref("revenue_ytd_2025").revision
    ws3.revise_fact(task3, rev, new_value=Decimal("199646"),
                    reason="回归：上年同期值变更",
                    expected_version=ws3.store.tasks.version(task3.task_id))

    assert ws3.store.calcs.get(task3.task_id, calc.calc_id).invalidated is True
    fresh_claim = ws3.store.claims.get(task3.task_id, claim.claim_id)
    assert fresh_claim.review_state.value == "stale"
    decision = ws3.export_decision(task3)
    assert claim.claim_id not in decision.included


# --------------------------------------------------------------------------- #
# 7. 重开进程可恢复
# --------------------------------------------------------------------------- #
def test_reopen_process_recovers_persisted_facts(tmp_path, report):
    db = tmp_path / "finrisk.db"
    ws = Workspace(db)
    try:
        task = ws.new_task(seed="phase2a-reopen")
        persisted = persist_report(ws, task, report)
        task_id = task.task_id
        expected = {f.code: str(f.value) for f in persisted.facts if f.value is not None}
    finally:
        ws.close()

    script = (
        "import json,sqlite3,sys;"
        "c=sqlite3.connect(sys.argv[1]);c.row_factory=sqlite3.Row;"
        "rows=c.execute('SELECT f.semantic_key, r.normalized_value, r.confirmation "
        "FROM fact f JOIN fact_revision r ON r.fact_id=f.fact_id "
        "WHERE f.task_id=? AND r.status=\"active\"',(sys.argv[2],)).fetchall();"
        "print(json.dumps([[r['semantic_key'], r['normalized_value'], r['confirmation']] "
        "for r in rows],ensure_ascii=False))"
    )
    env = dict(os.environ)
    env["PYTHONPATH"] = str(ROOT / "src")
    out = subprocess.run([sys.executable, "-c", script, str(db), task_id],
                         capture_output=True, text=True, env=env, timeout=120)
    assert out.returncode == 0, out.stderr
    rows = json.loads(out.stdout)
    assert len(rows) == len(expected) + (len(report.fields) - len(expected))
    values = {row[1] for row in rows if row[1] is not None}
    assert values == set(expected.values())
    assert {row[2] for row in rows} == {"confirmed_rule"}
