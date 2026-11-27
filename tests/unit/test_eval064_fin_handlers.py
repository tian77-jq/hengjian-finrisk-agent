"""EVAL-064 单元层：N1/N2/N3/N4/N5/N6 的确定性执行体。

这些用例钉的是**边界**，不是"效果"：
- 缺数据必须 `needs_info`，不许用估计值补位；
- 两期不可比时必须说"不可比"，不许折算后说"对上了"；
- 解释草稿只能搬 `calc.result`，不许出现模板里的算术；
- 绑定核验只核「结论→引用」这条边，不判断结论对错。

每个断言都对应一条**具体的错误做法**，删掉断言就等于允许那种做法。
"""
from __future__ import annotations

import pytest

from finrisk.skills import fin_handlers as fh


# --------------------------------------------------------------------------- #
# N1：任务单校验
# --------------------------------------------------------------------------- #
def test_task_intake_accepts_complete_task():
    out = fh.task_intake({"task": {
        "task_id": "T1", "listing_id": "L-SSE-601328",
        "period_start": "2026-01-01", "period_end": "2026-09-30",
        "period_type": "DURATION_YTD", "report_type": "q3",
        "focus": ["revenue"]}})
    assert out["status"] == "ok", out["reasons"]
    assert out["task"]["focus"] == ["revenue"]


def test_task_intake_refuses_to_guess_missing_period():
    out = fh.task_intake({"task": {"task_id": "T1", "listing_id": "L",
                                   "period_type": "DURATION_YTD",
                                   "report_type": "q3", "focus": ["revenue"]}})
    assert out["status"] == "needs_info"
    assert any("报告期末" in r for r in out["reasons"])


def test_task_intake_flags_period_type_conflict():
    """时点报表配期间段类型：这两件事不能同时成立，必须报冲突而不是挑一个。"""
    out = fh.task_intake({"task": {
        "task_id": "T1", "listing_id": "L",
        "period_start": "2026-01-01", "period_end": "2026-09-30",
        "period_type": "DURATION_YTD", "report_type": "balance_bs",
        "focus": ["total_assets"]}})
    assert out["status"] == "needs_info"
    assert any("时点报表" in r for r in out["reasons"])


def test_task_intake_without_task_is_needs_info_not_empty_pass():
    out = fh.task_intake({})
    assert out["status"] == "needs_info"
    assert out["task"] is None


# --------------------------------------------------------------------------- #
# N2：来源盘点
# --------------------------------------------------------------------------- #
def _doc(**over):
    base = {"doc_id": "D1", "variant_no": 1, "file_sha256": "a" * 64,
            "page_count": 24, "report_type": "q3",
            "period_start": "2026-01-01", "period_end": "2026-09-30",
            "source_url": "https://static.cninfo.com.cn/x.pdf",
            "announcement_id": "1200000001",
            "disclosure_ts": "2026-10-28T00:00:00",
            "audit_status": "unaudited", "parse_status": "ok"}
    base.update(over)
    return base


def test_source_acquire_ok_when_provenance_complete():
    out = fh.source_acquire({"documents": [_doc()]})
    assert out["status"] == "ok", out["reasons"]
    assert out["documents"][0]["provenance_complete"] is True


def test_source_acquire_separates_bytes_from_provenance():
    """有文件、有哈希，但缺公告编号：这不算来源完整，必须单独标出来。"""
    out = fh.source_acquire({"documents": [_doc(announcement_id=None)]})
    assert out["status"] == "partial"
    row = out["documents"][0]
    assert row["provenance_complete"] is False
    assert "announcement_id" in row["provenance_missing"]
    assert any("不得计入来源完整率" in r for r in out["reasons"])


def test_source_acquire_reports_partial_parse():
    out = fh.source_acquire({"documents": [_doc(parse_status="partial")]})
    assert out["status"] == "partial"
    assert out["counts"]["partial_parse"] == 1


def test_source_acquire_without_input_is_needs_info():
    out = fh.source_acquire({})
    assert out["status"] == "needs_info"


# --------------------------------------------------------------------------- #
# N3：受控指标取证
# --------------------------------------------------------------------------- #
def _fact(**over):
    base = {"fact_id": "F1", "field_code": "revenue", "entity_id": "E1",
            "basis": "consolidated",
            "period": {"start": "2026-01-01", "end": "2026-09-30", "type": "DURATION_YTD"},
            "unit": "CNY_MILLION", "currency": "CNY", "current_value": "1234",
            "current_confirmation": "human", "current_status": "active",
            "publish_reasons": [], "flags": [],
            "evidence": {"evidence_id": "EV1", "page": 12, "quote": "营业收入 1,234"}}
    base.update(over)
    return base


def test_extract_picks_requested_field_and_keeps_evidence():
    out = fh.extract_facts({"facts": [_fact()], "field_code": "营业收入"})
    assert out["status"] == "ok", out["reasons"]
    assert out["facts"][0]["field_code"] == "revenue"
    assert out["evidence_refs"][0]["evidence_id"] == "EV1"


def test_extract_reports_absent_field_instead_of_inventing():
    out = fh.extract_facts({"facts": [_fact()], "field_code": "net_profit"})
    assert out["status"] == "needs_info"
    assert any("未在事实集合中找到字段" in r for r in out["reasons"])


def test_extract_flags_value_missing_and_no_evidence():
    out = fh.extract_facts({"facts": [_fact(current_value=None, evidence=None)],
                            "field_code": "revenue"})
    assert out["status"] == "partial"
    text = " ".join(out["reasons"])
    assert "没有当前值" in text and "没有证据定位" in text


def test_extract_without_any_source_is_needs_info():
    out = fh.extract_facts({})
    assert out["status"] == "needs_info"
    assert out["facts"] == []


# --------------------------------------------------------------------------- #
# N6：逐项绑定核验
# --------------------------------------------------------------------------- #
def _claim(**over):
    base = {"claim_id": "C1", "metric_code": "revenue", "support_status": "supported",
            "facts": [{"fact_id": "F1", "value": "1234", "unit": "CNY_MILLION"}],
            "calculations": []}
    base.update(over)
    return base


def test_verify_pass_when_all_refs_bound():
    out = fh.verify_claims({"claims": [_claim()]})
    assert out["gate_status"] == "pass", out["reasons"]
    assert out["bound_findings"][0]["bound"] is True


def test_verify_marks_claim_without_any_ref_as_unbound():
    out = fh.verify_claims({"claims": [_claim(facts=[], calculations=[],
                                              support_status="unsupported")]})
    assert out["gate_status"] == "partial"
    assert any("未绑定" in p for p in out["bound_findings"][0]["problems"])


def test_verify_blocks_claim_claiming_supported_without_any_ref():
    """自报已支持却一个引用都没有：矛盾，按 blocked 处理而不是 partial。"""
    out = fh.verify_claims({"claims": [_claim(facts=[], calculations=[])]})
    assert out["gate_status"] == "blocked"
    assert any("状态与证据矛盾" in p for p in out["bound_findings"][0]["problems"])


def test_verify_blocks_when_self_declared_supported_but_unbound():
    """自报 supported 却绑不上引用：这是矛盾，不是"部分通过"。"""
    out = fh.verify_claims({"claims": [_claim(
        facts=[{"fact_id": "F-ghost", "value": None, "unit": "CNY_MILLION"}])]})
    assert out["gate_status"] == "blocked"
    assert any("状态与证据矛盾" in p for p in out["bound_findings"][0]["problems"])


def test_verify_detects_mixed_units_without_conversion():
    out = fh.verify_claims({"claims": [_claim(
        facts=[{"fact_id": "F1", "value": "1234", "unit": "CNY_MILLION"},
               {"fact_id": "F2", "value": "9", "unit": "CNY_BILLION"}])]})
    assert any("口径不一致，不折算" in p for p in out["bound_findings"][0]["problems"])


def test_verify_reports_out_of_scope_reference():
    upstream = {"facts": [{"fact_id": "F1"}]}
    out = fh.verify_claims({"claims": [_claim(
        facts=[{"fact_id": "F9", "value": "1", "unit": "CNY_MILLION"}])],
        "fin.fact.extract": upstream})
    assert any("不在本次抽取范围" in p for p in out["bound_findings"][0]["problems"])


def test_verify_without_claims_is_blocked_not_pass():
    out = fh.verify_claims({})
    assert out["gate_status"] == "blocked"


# --------------------------------------------------------------------------- #
# N5：解释草稿（不调模型）
# --------------------------------------------------------------------------- #
def test_explain_moves_calc_result_verbatim():
    claim = _claim(calculations=[{
        "calc_id": "K1", "spec": "SPEC-004", "spec_version": "v1",
        "formula": "a-b", "result": "6.7295", "unit": "%", "status": "applied"}])
    out = fh.explain_draft({"claims": [claim]})
    assert out["status"] == "ok"
    assert out["no_model"] is True
    assert "6.7295%" in out["draft"][0]["text"]
    assert out["draft"][0]["numeric_source"] == "calc.result"


def test_explain_skips_claim_without_calculation():
    out = fh.explain_draft({"claims": [_claim(calculations=[])]})
    assert out["status"] == "needs_info"
    assert out["draft"][0]["skipped"] is True


def test_explain_marks_partial_when_upstream_blocked():
    claim = _claim(calculations=[{"calc_id": "K1", "spec": "S", "spec_version": "v1",
                                  "formula": "f", "result": "1", "unit": "%",
                                  "status": "applied"}])
    out = fh.explain_draft({"claims": [claim],
                            "fin.claim.verify": {"gate_status": "blocked"}})
    assert out["status"] == "partial"
    assert any("不得进入正式报告" in r for r in out["reasons"])


# --------------------------------------------------------------------------- #
# 投研：两期可比性
# --------------------------------------------------------------------------- #
def test_pair_compare_ok_when_units_align():
    cur = [_fact()]
    base = [_fact(fact_id="F0", current_value="1100",
                  period={"start": "2025-01-01", "end": "2025-09-30",
                          "type": "DURATION_YTD"})]
    out = fh.pair_compare({"current_facts": cur, "base_facts": base})
    assert out["status"] == "ok", out["reasons"]
    assert out["pairs"][0]["comparable"] is True


def test_pair_compare_refuses_to_convert_units():
    cur = [_fact()]
    base = [_fact(fact_id="F0", unit="CNY_BILLION")]
    out = fh.pair_compare({"current_facts": cur, "base_facts": base})
    assert out["pairs"][0]["comparable"] is False
    assert "不折算" in out["pairs"][0]["reason"]
    assert out["conflicts"], "不可比项必须单独列出来"


def test_pair_compare_requires_both_periods():
    out = fh.pair_compare({"current_facts": [_fact()]})
    assert out["status"] == "needs_info"
    assert out["pairs"] == []


def test_pair_compare_rejects_same_period_direction():
    cur = [_fact()]
    base = [_fact(fact_id="F0",
                  period={"start": "2026-01-01", "end": "2026-09-30",
                          "type": "DURATION_YTD"})]
    out = fh.pair_compare({"current_facts": cur, "base_facts": base})
    assert out["pairs"][0]["comparable"] is False
    assert "比较方向不成立" in out["pairs"][0]["reason"]


def test_pair_compare_has_no_change_field():
    """本执行体不算差额/同比：出现 change 字段就说明它越界去算了。"""
    out = fh.pair_compare({"current_facts": [_fact()], "base_facts": [_fact(fact_id="F0")]})
    assert "change" not in out["pairs"][0]


# --------------------------------------------------------------------------- #
# N4：计算清单
# --------------------------------------------------------------------------- #
def test_calc_run_reports_applied_and_blocked():
    claims = [{"claim_id": "C1", "calculations": [
        {"calc_id": "K1", "status": "applied", "result": "1", "unit": "%"},
        {"calc_id": "K2", "status": "blocked", "result": None, "unit": None}]}]
    out = fh.calc_run({"claims": claims})
    assert out["status"] == "partial"
    assert out["counts"] == {"calculations": 2, "applied": 1, "blocked": 1, "no_result": 0}


def test_calc_run_reads_only_by_default():
    """默认只读：没有 allow_recalc 就绝不能碰写库路径。"""
    out = fh.calc_run({"claims": []})
    assert out["status"] == "needs_info"
    assert out["recalc"] is None


def test_calc_run_recalc_without_workspace_is_needs_info():
    out = fh.calc_run({"allow_recalc": True})
    assert out["status"] == "needs_info"
    assert any("workspace" in r for r in out["reasons"])
