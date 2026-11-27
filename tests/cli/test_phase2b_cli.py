"""Phase 2B：A–P 十六个场景，全部通过**真实 CLI 子进程**驱动。

每个用例对应交付说明里的一项：

A 正常抽取后结论待复核，没有自动人工接受      I 预览后依据变化 → 旧提交被拒
B 查看事实/结论不改状态                      J 同请求重放不重复写入、新决定可追加
C 确认/修改/拒绝可回读，原文不变              K 人工处理后重复抽取不被重置
D 修改后按依赖失效（计算/结论/复核）           L 关进程重开后状态与依据一致
E 无关指标仍有效                             M 两任务同 PDF 互不污染
F 重算成功后旧复核仍无效                      N 缺口明确不补数
G 新结论重新接受后才进正式报告                O 正式报告不含排除项与过期计算
H 最新复核决定生效                           P 导出期间状态变化不生成冒称当前版本的报告

测试里模拟的人审动作一律 `--source test`；预期数值只出现在本文件。
"""
from __future__ import annotations

import json
import re
from pathlib import Path

from .conftest import (PDF, accept, claim_of, claim_views, cli, fact_of, task_row)
from .conftest import export as _export_bound

PROFIT = "net_profit_parent"          # field_code：归属于母公司股东的净利润
REVENUE = "revenue"


# --------------------------------------------------------------------------- #
# 辅助（都只做 CLI 调用，不碰服务层）
# --------------------------------------------------------------------------- #
def _ver(db: Path, task: str | None = None) -> int:
    return task_row(db, task)["version"]


def _traceable_alternative(fact: dict) -> str:
    """从**同一行原文片段**里取一个与当前值不同的数字。

    这是"取错列"这类可回溯的更正：新值仍是原文披露值，因此不应被标成
    `raw_mismatch`（对照 case 见 test_c：改成原文里没有的数会被标出来）。
    """
    quote = fact["evidence"]["quote"]
    current = fact["current_value"]
    for token in re.findall(r"\d[\d,]*(?:\.\d+)?", quote or ""):
        value = token.replace(",", "")
        if value != current:
            return value
    raise AssertionError(f"同行没有第二个数字可作可回溯更正：{quote!r}")


def revise_fact(db: Path, fact: dict, value: str, *, kind: str = "correction",
                reason: str = "测试：人工修正解析值", task: str | None = None,
                expect: int = 0):
    args = ["fact-revise", "--db", db, "--fact", fact["fact_id"],
            "--revision", fact["current_revision"], "--value", value,
            "--reason", reason, "--kind", kind,
            "--expect-version", _ver(db, task), "--reviewer", "cli-test", "--json"]
    if task:
        args += ["--task", task]
    return cli(*args, expect=expect)


def reject_fact(db: Path, fact: dict, *, reason: str = "测试：人工否定该披露",
                task: str | None = None):
    args = ["fact-reject", "--db", db, "--fact", fact["fact_id"],
            "--revision", fact["current_revision"], "--reason", reason,
            "--expect-version", _ver(db, task), "--reviewer", "cli-test", "--json"]
    if task:
        args += ["--task", task]
    return cli(*args)


def recalc(db: Path, task: str | None = None) -> dict:
    args = ["recalc", "--db", db, "--json"]
    if task:
        args += ["--task", task]
    return cli(*args).data


def export(db: Path, kind: str, *, name: str, expect: int = 0, extra=(),
           digest: str | None = None, version: int | None = None):
    """先预览再导出；构造"旧预览"场景时显式传 digest/version。"""
    return _export_bound(db, kind, name=name, extra=extra, expect=expect,
                         digest=digest, version=version)


def _section(md: str, title: str) -> str:
    """取出 markdown 中某一节（到下一个二级标题为止）。"""
    start = md.index(title)
    rest = md[start + len(title):]
    nxt = rest.find("\n## ")
    return rest if nxt < 0 else rest[:nxt]


# --------------------------------------------------------------------------- #
# A. 正常抽取 → 待复核；没有自动人工接受
# --------------------------------------------------------------------------- #
def test_a_extraction_leaves_claims_pending(db, summary):
    row = task_row(db)
    assert row["reviews"]["total"] == 0
    assert summary["review_events_created"] == 0
    assert row["claims"]["pending"] == 3
    assert row["claims"]["publishable"] == 0

    draft = export(db, "draft", name="a-draft").data
    assert draft["included"] == 3 and draft["excluded"] == 0
    md = Path(draft["markdown"]).read_text(encoding="utf-8")
    assert "诊断草稿（非正式）" in md
    assert "这是一份草稿" in md

    formal = export(db, "formal", name="a-formal").data
    assert formal["included"] == 0, "没有人工复核却生成了正式内容"
    md = Path(formal["markdown"]).read_text(encoding="utf-8")
    assert "任何结论通过门禁" in md
    assert "不表示该财报已核验完成" in md


# --------------------------------------------------------------------------- #
# B. 查看事实与结论不改状态
# --------------------------------------------------------------------------- #
def test_b_viewing_never_changes_state(db):
    before_task = task_row(db)
    before_facts = cli("facts", "--db", db, "--json").data
    before_claims = claim_views(db)

    cli("facts", "--db", db, "--json")
    cli("claims", "--db", db, "--json")
    cli("tasks", "--db", db, "--json")

    assert task_row(db) == before_task
    assert cli("facts", "--db", db, "--json").data == before_facts
    assert claim_views(db) == before_claims
    assert task_row(db)["reviews"]["total"] == 0


# --------------------------------------------------------------------------- #
# C. 确认 / 修改 / 拒绝都能回读，且原文不变
# --------------------------------------------------------------------------- #
def test_c_confirm_revise_reject_keep_original_text(db):
    revenue = fact_of(db, REVENUE, "duration_ytd", "2026-01-01")
    assert revenue["current_confirmation"] == "confirmed_rule"
    cli("fact-confirm", "--db", db, "--fact", revenue["fact_id"],
        "--revision", revenue["current_revision"], "--confirm", "human",
        "--expect-version", _ver(db), "--reviewer", "cli-test", "--json")

    profit = fact_of(db, PROFIT, "duration_ytd")
    raw_before = profit["raw_value_str"]
    value_before = profit["current_value"]
    revise_fact(db, profit, "80000")

    q3 = fact_of(db, REVENUE, "duration_q")
    reject_fact(db, q3)

    # 确认：只改确认状态，原文与来源不动
    confirmed = fact_of(db, REVENUE, "duration_ytd", "2026-01-01")
    assert confirmed["current_confirmation"] == "confirmed_human"
    assert confirmed["current_value"] == revenue["current_value"]
    assert confirmed["raw_value_str"] == revenue["raw_value_str"]
    assert confirmed["origin"] == "disclosure"

    # 修改：追加 r2，原文保留在 r1 与 r2 上，标记与原文不一致
    revised = fact_of(db, PROFIT, "duration_ytd")
    assert revised["current_revision"] == 2
    assert revised["current_value"] == "80000"
    assert revised["current_confirmation"] == "confirmed_human"
    assert revised["origin"] == "manual_correction"
    assert revised["raw_value_str"] == raw_before, "修改值不得覆盖原文片段"
    assert "raw_mismatch" in revised["flags"]
    hist = {h["revision_no"]: h for h in revised["history"]}
    assert hist[1]["value"] == value_before and hist[1]["raw"] == raw_before
    assert hist[2]["raw"] == raw_before
    assert any("不一致" in r for r in revised["publish_reasons"])

    # 拒绝：保留修订与理由，不硬删
    denied = fact_of(db, REVENUE, "duration_q")
    assert denied["current_revision"] is None and denied["current_status"] is None
    assert denied["history"][-1]["status"] == "rejected"
    assert "人工否定" in (denied["history"][-1]["note"] or "")


def test_c2_assumption_does_not_touch_disclosure_fact(db):
    profit = fact_of(db, PROFIT, "duration_ytd")
    raw_before = profit["raw_value_str"]
    before = {c["code"]: c["result"] for c in recalc(db)["calculations"]}

    res = revise_fact(db, profit, "90000", kind="assumption",
                      reason="测试：假设净利润按此值试算")
    assert res.data["kind"] == "assumption"

    after = fact_of(db, PROFIT, "duration_ytd")
    assert after["current_value"] == profit["current_value"], "假设覆盖了披露事实"
    assert after["current_revision"] == profit["current_revision"]
    assert after["raw_value_str"] == raw_before
    assert len(after["assumptions"]) == 1
    assert after["assumptions"][0]["assumed_value"] == "90000"
    # 假设不参与正式计算：重算结果与假设前完全一致
    checked = {c["code"]: c["result"] for c in recalc(db)["calculations"]}
    assert checked == before, "假设影响了正式计算结果"


# --------------------------------------------------------------------------- #
# D. 人工改值 → 直接/间接计算、结论、复核按依赖失效
# --------------------------------------------------------------------------- #
def test_d_change_invalidates_dependent_calcs_claims_reviews(db):
    accept(db, claim_of(db, "M-OCF-PROFIT"))
    accepted = claim_of(db, "M-OCF-PROFIT")
    assert accepted["publish_reasons"] == []
    assert accepted["review_state"] == "accepted"

    profit = fact_of(db, PROFIT, "duration_ytd")
    res = revise_fact(db, profit, "80000")

    # 直接依赖该事实的计算全部失效（SPEC-001/002A/002B 共用净利润）
    assert len(res.data["invalidated_calcs"]) >= 3, res.data

    after = claim_of(db, "M-OCF-PROFIT", live_only=False)
    assert after["claim_id"] == accepted["claim_id"]
    assert after["review_state"] == "stale", "结论没有随事实变化失效"
    assert after["reviews"][0]["stale"] is True, "旧复核没有失效"
    assert after["latest_review"] is None
    assert any("失效" in r for r in after["publish_reasons"])
    spec001 = next(c for c in after["calculations"] if c["spec"] == "SPEC-001")
    assert spec001["invalidated"] is True
    assert res.data["stale_reviews"], "复核事件没有被标记"


# --------------------------------------------------------------------------- #
# E. 与改动无关的指标仍然有效
# --------------------------------------------------------------------------- #
def test_e_unrelated_metrics_keep_their_reviews(db):
    accept(db, claim_of(db, "M-ASSET-GROWTH"))
    accept(db, claim_of(db, "M-REVENUE-YOY"))
    before = {m: claim_of(db, m)["claim_id"] for m in ("M-ASSET-GROWTH", "M-REVENUE-YOY")}

    revise_fact(db, fact_of(db, PROFIT, "duration_ytd"), "80000")

    for metric in ("M-ASSET-GROWTH", "M-REVENUE-YOY"):
        view = claim_of(db, metric)
        assert view["claim_id"] == before[metric]
        assert view["review_state"] == "accepted", f"{metric} 被无关改动带崩"
        assert view["reviews"][0]["stale"] is False
        assert view["publish_reasons"] == []

    # 对照组：依赖净利润的那条确实失效了
    assert claim_of(db, "M-OCF-PROFIT")["review_state"] == "stale"


# --------------------------------------------------------------------------- #
# F. 重算成功 ≠ 复核通过：旧复核不复活
# --------------------------------------------------------------------------- #
def test_f_recalc_does_not_revive_old_review(db):
    accept(db, claim_of(db, "M-OCF-PROFIT"))
    old = claim_of(db, "M-OCF-PROFIT")
    revise_fact(db, fact_of(db, PROFIT, "duration_ytd"), "80000")

    out = recalc(db)
    assert "重新复核" in out["review_state_hint"]
    assert any(c["metric_code"] == "M-OCF-PROFIT" for c in out["claims"])

    new = claim_of(db, "M-OCF-PROFIT")
    assert new["claim_id"] != old["claim_id"], "重算后应产生绑定新数值的结论"
    assert new["review_state"] == "pending"
    assert new["reviews"] == []
    assert any("缺少有效复核" in r for r in new["publish_reasons"])

    superseded = cli("claims", "--db", db, "--claim", old["claim_id"], "--json").data
    old_after = superseded["claims"][0]
    assert any("已被" in r for r in old_after["publish_reasons"])
    assert old_after["reviews"][0]["stale"] is True


# --------------------------------------------------------------------------- #
# G. 新结论重新接受之后才进正式报告
# --------------------------------------------------------------------------- #
def test_g_formal_report_only_after_fresh_review(db):
    old = claim_of(db, "M-OCF-PROFIT")
    profit = fact_of(db, PROFIT, "duration_ytd")
    res = revise_fact(db, profit, _traceable_alternative(profit))
    assert res.data["flags"] == [], "同一行披露值不应被标成与原文不一致"

    out = recalc(db)
    assert any(c["metric_code"] == "M-OCF-PROFIT" for c in out["claims"])

    before = export(db, "formal", name="g1").data
    assert before["included"] == 0, "新结论未经复核就进了正式报告"

    new = claim_of(db, "M-OCF-PROFIT")
    assert new["claim_id"] != old["claim_id"]
    accept(db, new)

    after = export(db, "formal", name="g2").data
    assert after["included"] == 1
    assert after["review_sources"] == ["test"]
    md = Path(after["markdown"]).read_text(encoding="utf-8")
    assert "M-OCF-PROFIT" in _section(md, "## 一、")
    assert "不构成真实人工验收" in md


# --------------------------------------------------------------------------- #
# H. 先接受后驳回：最新决定生效
# --------------------------------------------------------------------------- #
def test_h_latest_decision_wins(db):
    claim = claim_of(db, "M-ASSET-GROWTH")
    accept(db, claim)
    accept(db, claim, decision="reject", idem_key="h-reject")

    view = claim_of(db, "M-ASSET-GROWTH")
    assert view["review_state"] == "rejected"
    assert [r["decision"] for r in view["reviews"]] == ["accept", "reject"]
    assert view["latest_review"] == view["reviews"][-1]["review_id"]
    assert any("最新复核决定为 reject" in r for r in view["publish_reasons"])

    out = export(db, "formal", name="h").data
    assert out["included"] == 0


# --------------------------------------------------------------------------- #
# I. 预览后依据变化（任务版本未变）→ 旧提交被拒
# --------------------------------------------------------------------------- #
def test_i_commit_rejected_when_basis_changed(db):
    pre = export(db, "draft", name="i", extra=["--prepare-only"]).data
    assert pre["status"] == "prepared" and pre["task_version"] == _ver(db)

    accept(db, claim_of(db, "M-ASSET-GROWTH"))          # 只写复核事件，不改任务版本
    assert _ver(db) == pre["task_version"], "本用例要求版本不变"

    bad = export(db, "draft", name="i", expect=5,
                 extra=["--commit-snapshot", pre["snapshot_id"]])
    assert "冲突" in bad.err
    rows = {r["snapshot_id"]: r for r in cli("reports", "--db", db,
                                             "--json").data}
    assert rows[pre["snapshot_id"]]["status"] == "conflict"
    assert not list((db.parent / "i").glob("draft-*.md")), "冲突时仍落了文件"


# --------------------------------------------------------------------------- #
# J. 幂等重放不重复写入；新决定可追加
# --------------------------------------------------------------------------- #
def test_j_review_idempotency(db):
    claim = claim_of(db, "M-ASSET-GROWTH")
    first = accept(db, claim, idem_key="j-1").data
    again = accept(db, claim, idem_key="j-1").data
    assert again["replayed"] is True
    assert again["review_id"] == first["review_id"]
    assert again["seq"] == first["seq"]
    assert len(claim_of(db, "M-ASSET-GROWTH")["reviews"]) == 1

    clash = accept(db, claim, decision="reject", idem_key="j-1", expect=4)
    assert "幂等键" in clash.err
    assert len(claim_of(db, "M-ASSET-GROWTH")["reviews"]) == 1

    third = accept(db, claim, decision="question", idem_key="j-2").data
    assert third["seq"] == 2 and third["replayed"] is False
    view = claim_of(db, "M-ASSET-GROWTH")
    assert len(view["reviews"]) == 2
    assert view["review_state"] == "questioned"


# --------------------------------------------------------------------------- #
# K. 人工拒绝/纠正之后重复抽取不被重置
# --------------------------------------------------------------------------- #
def test_k_reextract_keeps_manual_decisions(db, task_id):
    q3 = fact_of(db, REVENUE, "duration_q")
    reject_fact(db, q3)
    profit = fact_of(db, PROFIT, "duration_ytd")
    revise_fact(db, profit, "80000")

    again = cli("extract", PDF, "--db", db, "--task", task_id,
                "--out", db.parent / "k", "--json").data
    persisted = {f["code"]: f for f in again["persisted"]["facts"]}
    assert persisted["revenue_q3_2026"]["decision"] == "kept"
    assert persisted["profit_ytd_2026"]["decision"] == "kept"
    assert persisted["profit_ytd_2026"]["note"]
    assert len(again["persisted"]["conflicts"]) >= 2
    assert again["review_events_created"] == 0

    denied = fact_of(db, REVENUE, "duration_q")
    assert denied["history"][-1]["status"] == "rejected", "被拒绝的事实复活了"

    kept = fact_of(db, PROFIT, "duration_ytd")
    assert kept["current_value"] == "80000"
    assert kept["current_revision"] == 2, "重抽又追加了修订"
    assert kept["current_confirmation"] == "confirmed_human"
    assert kept["candidates"], "差异没有进入待处理候选"

    # 其余未被人工处理的字段照常复用，不产生无意义修订
    other = persisted["revenue_ytd_2026"]
    assert other["decision"] in ("reused", "created")


# --------------------------------------------------------------------------- #
# L. 关进程重开：状态、依据、审计一致
# --------------------------------------------------------------------------- #
def test_l_state_persists_across_processes(db):
    claim = claim_of(db, "M-ASSET-GROWTH")
    done = accept(db, claim, idem_key="l-1").data

    first = claim_views(db)
    second = claim_views(db)                     # 两个独立进程
    assert first == second
    view = claim_of(db, "M-ASSET-GROWTH")
    assert view["latest_review"] == done["review_id"]
    assert view["review_state"] == "accepted"
    assert view["basis"] == claim["basis"], "依据摘要在重开后变了"

    task = task_row(db)
    assert task["version"] == _ver(db)
    assert task["reviews"]["total"] == 1
    assert task["reviews"]["last"]["review_id"] == done["review_id"]
    assert task["reviews"]["last"]["source"] == "test"
    assert any(d.get("latest_review") == done["review_id"]
               for d in task["recent_decisions"])


# --------------------------------------------------------------------------- #
# M. 两个任务导入同一份 PDF，互不污染
# --------------------------------------------------------------------------- #
def test_m_two_tasks_same_pdf_are_isolated(db, summary):
    other = cli("extract", PDF, "--db", db, "--seed", "phase2b-other",
                "--out", db.parent / "m", "--json").data
    assert other["task_id"] != summary["task_id"]

    rows = cli("tasks", "--db", db, "--json").data
    assert len(rows) == 2

    # 不指定 --task 时拒绝静默合并
    amb = cli("facts", "--db", db, expect=3)
    assert "多个任务" in amb.err

    t1, t2 = summary["task_id"], other["task_id"]
    f1 = {v["fact_id"] for v in cli("facts", "--db", db, "--task", t1, "--json").data}
    f2 = {v["fact_id"] for v in cli("facts", "--db", db, "--task", t2, "--json").data}
    assert f1 and f2 and not (f1 & f2), "两个任务共用了事实身份"

    # 在 t1 里否定一条事实，t2 的对应事实不受影响
    target = [v for v in cli("facts", "--db", db, "--task", t1, "--json").data
              if v["field_code"] == REVENUE and v["period"]["type"] == "duration_q"][0]
    reject_fact(db, target, task=t1)

    t1_after = [v for v in cli("facts", "--db", db, "--task", t1, "--json").data
                if v["fact_id"] == target["fact_id"]][0]
    t2_same = [v for v in cli("facts", "--db", db, "--task", t2, "--json").data
               if v["field_code"] == REVENUE and v["period"]["type"] == "duration_q"][0]
    assert t1_after["history"][-1]["status"] == "rejected"
    assert t2_same["current_status"] == "active", "另一个任务被连带影响"
    assert t2_same["current_revision"] == 1


# --------------------------------------------------------------------------- #
# N. 缺输入就报缺口，不补数、不猜
# --------------------------------------------------------------------------- #
def test_n_missing_input_is_reported_not_filled(db):
    prior = fact_of(db, REVENUE, "duration_ytd", "2025-01-01")
    reject_fact(db, prior)

    out = recalc(db)
    spec004 = {c["code"]: c for c in out["calculations"]}["SPEC-004"]
    assert spec004["status"] == "blocked"
    assert spec004["result"] is None
    assert "缺少可用输入" in spec004["detail"]
    assert any("M-REVENUE-YOY" in n for n in out["notes"])

    # 缺口必须出现在报告里，不能被"算不出就跳过"
    formal = export(db, "formal", name="n").data
    md = Path(formal["markdown"]).read_text(encoding="utf-8")
    assert "M-REVENUE-YOY" in _section(md, "## 二、")

    denied = fact_of(db, REVENUE, "duration_ytd", "2025-01-01")
    assert denied["current_revision"] is None
    assert "rejected" in denied["history"][-1]["status"]


# --------------------------------------------------------------------------- #
# O. 正式报告不含排除项与过期计算
# --------------------------------------------------------------------------- #
def test_o_formal_report_excludes_stale_and_pending(db):
    accept(db, claim_of(db, "M-ASSET-GROWTH"))
    old = claim_of(db, "M-OCF-PROFIT")
    revise_fact(db, fact_of(db, PROFIT, "duration_ytd"), "80000")
    recalc(db)

    out = export(db, "formal", name="o").data
    assert out["included"] == 1
    # 三条被排除：旧结论（被替代）、新结论（待复核）、另一条未复核
    assert out["excluded"] == 3

    payload = json.loads(Path(out["json"]).read_text(encoding="utf-8"))
    assert [e["metric_code"] for e in payload["included"]] == ["M-ASSET-GROWTH"]
    assert payload["snapshot_id"].startswith("SNP-")
    assert payload["task_version"] == out["task_version"]
    assert payload["documents"][0]["sha256"]
    # 纳入的结论只引用有效计算
    included_calcs = {r["ref_id"] for r in payload["included"][0]["refs"]
                      if r["kind"] == "calc"}
    by_id = {c["calc_id"]: c for c in payload["calculations"]}
    assert included_calcs
    for cid in included_calcs:
        assert by_id[cid]["invalidated"] is False
        assert by_id[cid]["status"] == "applied"

    md = Path(out["markdown"]).read_text(encoding="utf-8")
    included_md = _section(md, "## 一、")
    excluded_md = _section(md, "## 二、")
    assert "M-ASSET-GROWTH" in included_md
    assert "M-OCF-PROFIT" not in included_md, "未复核/被替代的结论混进了纳入区"
    assert "M-REVENUE-YOY" not in included_md
    assert "M-OCF-PROFIT" in excluded_md and old["claim_id"] in excluded_md
    assert "已被" in excluded_md


# --------------------------------------------------------------------------- #
# P. 导出期间状态变化 → 拒绝发布，不冒称当前版本
# --------------------------------------------------------------------------- #
def test_p_commit_after_state_change_refuses_to_publish(db):
    out_dir = db.parent / "p"
    pre = export(db, "formal", name="p", extra=["--prepare-only"]).data
    prepared_version = pre["task_version"]
    assert pre["status"] == "prepared"

    revise_fact(db, fact_of(db, PROFIT, "duration_ytd"), "80000")
    assert _ver(db) == prepared_version + 1

    bad = export(db, "formal", name="p", expect=5,
                 extra=["--commit-snapshot", pre["snapshot_id"]])
    assert "冲突" in bad.err
    assert "准备时为版本" in bad.err and f"版本 {prepared_version}" in bad.err

    rows = {r["snapshot_id"]: r for r in cli("reports", "--db", db, "--json").data}
    snap = rows[pre["snapshot_id"]]
    assert snap["status"] == "conflict"
    assert snap["current"] == "conflict"
    assert not list(out_dir.glob("formal-*.md")), "冲突时仍产出了文件"

    # 同一个快照不能二次提交
    again = export(db, "formal", name="p", expect=5,
                   extra=["--commit-snapshot", pre["snapshot_id"]])
    assert "不可重复提交" in again.err

    # 重新准备一份（当前状态）才可以发布
    fresh = export(db, "formal", name="p2").data
    assert fresh["current"] == "current", fresh
    assert fresh["task_version"] == _ver(db)
