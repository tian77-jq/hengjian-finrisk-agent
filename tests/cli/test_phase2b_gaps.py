"""Phase 2B 五个缺口的回归：修复后必须被**真实 CLI 入口**挡住。

五类缺口（对应 `docs/phase2b_gap_probe_before.txt` 的复现）：

1. `extract` 自动 ACCEPT 被当成人工复核；
2. 内核 `blocked` 计算被适配层包装成 `applied`；
3. 人工确认后被重复抽取覆盖回 `confirmed_rule`；
4. 单季值恰好等于累计值就判错（把样例特征写成业务约束）；
5. 只有一处披露却报告"跨表核验通过"。

断言全部走 `python -m finrisk.cli` 子进程；模拟人审的事件来源显式标 `test`。
"""
from __future__ import annotations

from pathlib import Path

import pytest

from .conftest import (PDF, claim_of, claim_views, cli, fact_of, task_row)
from .conftest import export as export_bound


# --------------------------------------------------------------------------- #
# 缺口 1：抽取不产生任何人工复核事件
# --------------------------------------------------------------------------- #
def test_gap1_extract_creates_no_review_event(db, summary):
    row = task_row(db)
    assert row["reviews"]["total"] == 0, "抽取阶段出现了复核事件"
    assert row["reviews"]["by_source"] == {}
    assert summary["review_events_created"] == 0
    assert row["claims"] == {"total": 3, "publishable": 0,
                             "pending": 3, "stale": 0, "rejected": 0}
    for claim in claim_views(db)["claims"]:
        assert claim["review_state"] == "pending"
        assert claim["reviews"] == []
        assert any("缺少有效复核" in r for r in claim["publish_reasons"]), \
            claim["publish_reasons"]
    # 门禁不会因为"抽取跑完了"就放行
    formal = export_bound(db, "formal", name="formal").data
    assert formal["included"] == 0
    assert formal["excluded"] == 3


# --------------------------------------------------------------------------- #
# 缺口 2：blocked 计算不得被包装成 applied，也不得进入结论
# --------------------------------------------------------------------------- #
def test_gap2_blocked_calc_keeps_internal_status(db, task_id):
    prior = fact_of(db, "revenue", "duration_ytd", "2025-01-01")
    cli("fact-reject", "--db", db, "--task", task_id, "--fact", prior["fact_id"],
        "--revision", prior["current_revision"], "--reason", "原文不可核",
        "--expect-version", task_row(db)["version"], "--reviewer", "cli-test")

    out = cli("recalc", "--db", db, "--json").data
    by_code = {c["code"]: c for c in out["calculations"]}
    spec004 = by_code["SPEC-004"]
    assert spec004["status"] == "blocked", spec004
    assert spec004["result"] is None
    assert spec004["publishable"] is False
    assert "缺少可用输入" in spec004["detail"]
    assert any("M-REVENUE-YOY" in n and "blocked" in n for n in out["notes"]), out["notes"]

    pending = [c for c in claim_views(db)["claims"]
               if c["metric_code"] == "M-REVENUE-YOY" and c["review_state"] == "pending"]
    assert pending == [], "blocked 的计算仍然生成了待复核结论"


# --------------------------------------------------------------------------- #
# 缺口 3：重复抽取不得把人工确认降回规则确认
# --------------------------------------------------------------------------- #
def test_gap3_reextract_keeps_confirmed_human(db, task_id):
    before = fact_of(db, "revenue", "duration_ytd", "2026-01-01")
    assert before["current_confirmation"] == "confirmed_rule"
    cli("fact-confirm", "--db", db, "--task", task_id, "--fact", before["fact_id"],
        "--revision", before["current_revision"], "--confirm", "human",
        "--expect-version", task_row(db)["version"], "--reviewer", "cli-test")
    assert fact_of(db, "revenue", "duration_ytd", "2026-01-01")[
        "current_confirmation"] == "confirmed_human"

    cli("extract", PDF, "--db", db, "--task", task_id,
        "--out", db.parent / "again", "--json")

    after = fact_of(db, "revenue", "duration_ytd", "2026-01-01")
    assert after["current_confirmation"] == "confirmed_human", "重抽把人工确认覆盖了"
    assert after["current_revision"] == before["current_revision"], "无意义地追加了修订"
    assert len(after["history"]) == len(before["history"])
    assert after["current_value"] == before["current_value"]


# --------------------------------------------------------------------------- #
# 缺口 4：单季值等于累计值不是错误
#    真实样例里两者并不相等，所以"数值恰好相等"这一条在抽取层规则上验证
#    （见 tests/regression/test_phase2b_extract_rules.py）；CLI 层只验证
#    入口不再输出任何"两个值必须不同"的判定项。
# --------------------------------------------------------------------------- #
def test_gap4_cli_has_no_value_inequality_requirement(summary):
    names = [c["name"] for c in summary["extraction_checks"]]
    assert "单季值不等于累计值" not in names, "把样例特征写成了正确性条件"
    checks = {c["name"]: c for c in summary["extraction_checks"]}
    assert checks["单季/累计同表同行"]["ok"] is True
    assert checks["单季/累计期间不同"]["ok"] is True
    assert checks["单季/累计取自不同列"]["ok"] is True

    q3 = next(f for f in summary["fields"] if f["code"] == "revenue_q3_2026")
    ytd = next(f for f in summary["fields"] if f["code"] == "revenue_ytd_2026")
    assert q3["period"]["type"] != ytd["period"]["type"]
    assert q3["column_label"] != ytd["column_label"]
    assert q3["status"] == "ok" and ytd["status"] == "ok"


# --------------------------------------------------------------------------- #
# 缺口 5：跨表核验只在**真的有两处披露参与**时才成立
#    真实样例确有两处（p2 主要会计数据、p12 利润表），因此这里做正向对照：
#    判定必须列出两处页码；"只有一处"的分支在抽取层规则测试里验证。
# --------------------------------------------------------------------------- #
def test_gap5_cross_table_claim_needs_two_participating_places(summary):
    cross = [c for c in summary["extraction_checks"] if c["name"].startswith("营业收入")]
    assert cross, "缺少营业收入核对项"
    for c in cross:
        if "单处披露" in c["name"]:
            assert "未取得第二处可比披露" in c["detail"]
            assert "不构成跨表核验" in c["detail"]
        elif c["name"].endswith("跨表一致"):
            pages = [p for p in c["detail"].split("；") if p]
            assert len(pages) >= 2, f"只有一处却报告跨表一致：{c}"
            assert len({p.split("@p")[-1] for p in pages}) >= 2, c["detail"]

    ytd = next(f for f in summary["fields"] if f["code"] == "revenue_ytd_2026")
    assert ytd["status"] == "ok"


# --------------------------------------------------------------------------- #
# 附加：复核来源必须显式且受限；测试来源要在报告里被标成"不构成真实人工验收"
# --------------------------------------------------------------------------- #
def test_review_source_is_explicit_and_limited(db):
    claim = claim_of(db, "M-ASSET-GROWTH")
    base = ["review", "--db", db, "--claim", claim["claim_id"],
            "--decision", "accept", "--expect-version", task_row(db)["version"],
            "--expect-basis", claim["basis"], "--reviewer", "cli-test", "--source"]

    bad = cli(*base, "rule", expect=2)
    assert "rule" in bad.err
    assert task_row(db)["reviews"]["total"] == 0, "非法来源仍写入了复核事件"

    ok = cli(*base, "test", "--json")
    assert ok.data["source"] == "test"
    view = claim_of(db, "M-ASSET-GROWTH")
    assert view["reviews"][0]["source"] == "test"
    assert view["publish_reasons"] == []

    out = export_bound(db, "formal", name="formal").data
    md = Path(out["markdown"]).read_text(encoding="utf-8")
    assert "不构成真实人工验收" in md


@pytest.mark.parametrize("missing", ["--expect-version", "--expect-basis"])
def test_review_requires_what_the_user_actually_saw(db, missing):
    """不传"用户看到的版本/依据"就直接拒绝，不让复核落到没看过的内容上。"""
    claim = claim_of(db, "M-ASSET-GROWTH")
    args = ["review", "--db", db, "--claim", claim["claim_id"],
            "--decision", "accept", "--reviewer", "cli-test", "--source", "test"]
    if missing == "--expect-version":
        args += ["--expect-basis", claim["basis"]]
    else:
        args += ["--expect-version", task_row(db)["version"]]
    res = cli(*args, expect=2)
    assert missing in res.err or "required" in res.err.lower()
    assert task_row(db)["reviews"]["total"] == 0
