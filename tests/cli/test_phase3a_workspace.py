"""Phase 3A：工作区模式边界——谁能构成"正式核验报告"的复核资格。

三条边界，各自正例 + 反例，全部走真实 CLI：

1. 正常工作区只认当前有效的人工复核；`test/rule/system/unknown` 一律不构成资格；
2. 演练工作区允许脚本模拟人审，但产物必须显式标为演练样例，不能当正式报告；
3. 模式在**建库时**确定，不能由某次请求用参数切换（没有 --force/--skip 旁路）。
"""
from __future__ import annotations

import json
from pathlib import Path

from .conftest import PDF, claim_of, cli, task_row
from .conftest import export as export_bound


def _export(db: Path, kind: str = "formal", *, name: str = "x") -> dict:
    """先预览再导出（Phase 3B 起预览绑定是硬要求）。"""
    return export_bound(db, kind, name=name).data


# --------------------------------------------------------------------------- #
# 1. 正常工作区：脚本复核进不来
# --------------------------------------------------------------------------- #
def test_normal_workspace_refuses_script_review(normal_db):
    claim = claim_of(normal_db, "M-ASSET-GROWTH")
    res = cli("review", "--db", normal_db, "--claim", claim["claim_id"],
              "--decision", "accept",
              "--expect-version", task_row(normal_db)["version"],
              "--expect-basis", claim["basis"], "--reviewer", "cli-test",
              "--source", "test", "--json", expect=3)

    assert "正常工作区" in res.err
    assert "演练工作区" in res.err, res.err
    # 反例证据：拒绝后没有写入任何复核事件
    assert task_row(normal_db)["reviews"]["total"] == 0
    assert claim_of(normal_db, "M-ASSET-GROWTH")["reviews"] == []


def test_normal_workspace_human_review_still_unlocks_formal_report(normal_db):
    """正例：同一入口换成人工作业就能发布，说明拒绝的是"来源"不是"能力"。"""
    claim = claim_of(normal_db, "M-ASSET-GROWTH")
    out = cli("review", "--db", normal_db, "--claim", claim["claim_id"],
              "--decision", "accept",
              "--expect-version", task_row(normal_db)["version"],
              "--expect-basis", claim["basis"], "--reviewer", "local-user",
              "--source", "human", "--json").data
    assert out["source"] == "human"
    assert claim_of(normal_db, "M-ASSET-GROWTH")["publish_reasons"] == []

    rep = _export(normal_db, "formal", name="normal-human")
    assert rep["included"] == 1
    assert rep["qualification"] == "formal"
    assert rep["workspace_mode"] == "normal"
    md = Path(rep["markdown"]).read_text(encoding="utf-8")
    assert "演练" not in md.split("## 一、")[0]


def test_normal_workspace_empty_formal_report_is_not_a_pass(normal_db):
    rep = _export(normal_db, "formal", name="normal-empty")
    assert rep["included"] == 0
    md = Path(rep["markdown"]).read_text(encoding="utf-8")
    assert "任何结论通过门禁" in md
    assert "不表示该财报已核验完成" in md
    # 排除项写清原因，不是空着让读者以为"没问题"
    assert "缺少有效复核" in md


# --------------------------------------------------------------------------- #
# 2. 演练工作区：允许模拟，但产物必须自我标明
# --------------------------------------------------------------------------- #
def test_drill_workspace_accepts_script_review_and_marks_product(db):
    claim = claim_of(db, "M-ASSET-GROWTH")
    out = cli("review", "--db", db, "--claim", claim["claim_id"],
              "--decision", "accept",
              "--expect-version", task_row(db)["version"],
              "--expect-basis", claim["basis"], "--reviewer", "cli-test",
              "--source", "test", "--json").data
    assert out["source"] == "test"

    rep = _export(db, "formal", name="drill-formal")
    assert rep["included"] == 1
    assert rep["qualification"] == "drill", "演练库的 formal 不能是正式资格"
    assert rep["workspace_mode"] == "drill"

    md = Path(rep["markdown"]).read_text(encoding="utf-8")
    head = md.split("## 一、")[0]
    assert "演练" in head, "演练产物的标题区必须显式标出"
    assert "不构成真实人工验收" in md

    payload = json.loads(Path(rep["json"]).read_text(encoding="utf-8"))
    assert payload["qualification"] == "drill"
    assert payload["workspace_mode"] == "drill"
    assert payload["formal"] is False and payload["drill"] is True
    assert "test" in payload["review_sources"]


def test_drill_workspace_is_named_in_tasks_and_reports(db):
    assert task_row(db)["workspace_mode"] == "drill"
    _export(db, "formal", name="drill-named")
    rows = cli("reports", "--db", db, "--json").data
    assert rows and rows[-1]["qualification"] == "drill"
    assert rows[-1]["workspace_mode"] == "drill"


# --------------------------------------------------------------------------- #
# 3. 模式不可由请求切换
# --------------------------------------------------------------------------- #
def test_mode_cannot_be_switched_by_a_request(normal_db, tmp_path):
    res = cli("extract", PDF, "--db", normal_db, "--out", tmp_path / "out",
              "--mode", "drill", "--json", expect=3)
    assert "不能按本次请求改成" in res.err, res.err
    # 库内登记没有变
    assert task_row(normal_db)["workspace_mode"] == "normal"


def test_mode_is_recorded_at_creation_and_read_only(normal_db, db):
    assert task_row(normal_db)["workspace_mode_origin"] == "created"
    assert task_row(db)["workspace_mode_origin"] == "created"
    assert task_row(normal_db)["workspace_mode"] == "normal"
    assert task_row(db)["workspace_mode"] == "drill"


def test_review_source_choice_is_still_closed_set(db):
    """`rule` 这类来源连参数层都进不来，不存在"宽松模式"能放它过门禁。"""
    claim = claim_of(db, "M-ASSET-GROWTH")
    cli("review", "--db", db, "--claim", claim["claim_id"], "--decision", "accept",
        "--expect-version", task_row(db)["version"], "--expect-basis", claim["basis"],
        "--reviewer", "cli-test", "--source", "rule", expect=2)
    assert task_row(db)["reviews"]["total"] == 0
