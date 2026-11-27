"""Round 9（离线）：不可绑定叙述被扣留后的复核门禁。

《Agent开发经》要求「数据坏了由代码拦」：`generate_draft` 会把无法绑定到
事实/计算的叙述段落扣留到 `withheld_narrative`，但页面不显示、复核 accept 也
不检查数量时，用户看到的是一份「看起来完整」的草稿。本文件用离线合成草稿
（不含任何真实模型输出）验证这条约束落在责任层，而不是靠提示词或人工记得。

所有用例都是离线替身，不能用来评价模型语义表现。
"""
from __future__ import annotations

import json
import threading
import urllib.error
import urllib.request

import pytest

from finrisk import actions, explain


def _assertion_args(d):
    review = explain.draft_view(d)["assertion_review"]
    if review is None:
        return {}
    return {"expect_assertions": review["binding"], "assertion_reviews": {
        row["assertion_id"]: {"verdict": "supported", "source_refs": row["primary_refs"]}
        for row in review["assertions"]}}


def _review(ws, d, *, decision="accept", **kw):
    if decision == "accept":
        kw = {**_assertion_args(d), **kw}
    return explain.record_review(
        ws, draft_id=d["draft_id"], decision=decision,
        reviewer="round9-offline", expect_basis=d["basis_hash"], **kw)


def _draft(ws, task, *, withheld=()) -> dict:
    return {
        "draft_id": "EXD-withheld-gate",
        "task_id": task.task_id,
        "status": explain.DRAFT_GENERATED,
        "workspace_id": explain.workspace_id(ws),
        "presentation_contract": explain.REFERENCE_MEASURES_CONTRACT,
        # Synthetic references isolate this gate; not real financial evidence.
        "items": [{"item_id": "EI-1", "phenomenon": "本期金额与披露口径一致。",
                   "fact_refs": ["FCT-fixture"], "calc_refs": [],
                   "evidence_refs": ["EV-fixture"], "candidate_refs": [],
                   "support_extent": "离线合成审阅材料", "possible_causes": [],
                   "hypotheses": [], "insufficient": [], "cannot_conclude": []}],
        "assertion_sources": {"EI-1": {"evidence": [
            {"evidence_id": "EV-fixture", "page": 1, "quote": "离线合成原文"}], "candidates": []}},
        "call": {"test_double": True},
        "checks": {
            "structure": {"status": "passed"},
            "numeric": {"status": "passed", "detail": {}},
            "semantic_support": {"status": "unreviewed"},
        },
        "events": [],
        "basis_hash": explain.compute_basis_hash(ws, task.task_id),
        "withheld_narrative": [
            {"reason": "unbound_numeric_prose", "text": t} for t in withheld
        ],
    }


def test_accept_rejects_draft_with_unbound_narrative_withheld(ws, task):
    """首错：扣留段落存在时，默认 accept 必须被服务端拒绝。"""
    d = _draft(ws, task, withheld=("本期另有 3.27 百万元未绑定引用。",))
    explain.save_draft(ws, d)
    with pytest.raises(ValueError, match="扣留"):
        explain.record_review(ws, draft_id=d["draft_id"], decision="accept",
                              reviewer="round9-offline", expect_basis=d["basis_hash"])
    assert not explain.load_draft(ws, d["draft_id"])["checks"].get("human_decision"), \
        "被拒的复核不得写入人工决定"


def test_explicit_boolean_confirmation_allows_accept_and_records_count(ws, task):
    d = _draft(ws, task, withheld=("本期另有 3.27 百万元未绑定引用。",
                                   "上年同期数据缺少引用。"))
    explain.save_draft(ws, d)
    with pytest.raises(ValueError, match="逐断言"):
        explain.record_review(ws, draft_id=d["draft_id"], decision="accept",
                              reviewer="round9-offline", expect_basis=d["basis_hash"],
                              allow_withheld=True)
    assert explain.load_draft(ws, d["draft_id"])["checks"]["semantic_support"]["status"] == "unreviewed"
    r = _review(ws, d, allow_withheld=True)
    decision = r["checks"]["human_decision"]
    assert decision["status"] == "recorded"
    assert decision["withheld_count"] == 2
    assert r["checks"]["semantic_support"]["status"] == "reviewed_supported"
    assert r["checks"]["semantic_support"]["test_double"] is True


def test_string_truthy_value_cannot_bypass_the_gate(ws, task):
    d = _draft(ws, task, withheld=("未绑定引用的一段。",))
    explain.save_draft(ws, d)
    for value in ("true", "1", 1, "yes"):
        with pytest.raises(ValueError, match="扣留"):
            _review(ws, d, allow_withheld=value)


def test_clean_draft_still_accepts_without_confirmation(ws, task):
    d = _draft(ws, task)
    explain.save_draft(ws, d)
    r = _review(ws, d)
    assert r["checks"]["human_decision"]["withheld_count"] == 0
    assert r["checks"]["human_decision"]["decision"] == "accept"


def test_question_and_reject_are_not_blocked_by_withheld(ws, task):
    for decision in ("question", "reject"):
        d = _draft(ws, task, withheld=("未绑定引用的一段。",))
        d["draft_id"] = "EXD-withheld-" + decision
        explain.save_draft(ws, d)
        r = _review(ws, d, decision=decision)
        assert r["checks"]["human_decision"]["decision"] == decision
        assert r["checks"]["human_decision"]["withheld_count"] == 1


def test_wrong_basis_still_rejected_even_with_withheld_confirmation(ws, task):
    d = _draft(ws, task, withheld=("未绑定引用的一段。",))
    explain.save_draft(ws, d)
    with pytest.raises(ValueError, match="复核依据"):
        explain.record_review(ws, draft_id=d["draft_id"], decision="accept",
                              reviewer="round9-offline", expect_basis="0" * 64,
                              allow_withheld=True)


def test_view_exposes_count_and_reasons_but_not_free_text(ws, task):
    d = _draft(ws, task, withheld=("请勿把这段自由文本回吐到页面。",))
    d["withheld_narrative"].append(
        {"reason": "unsupported_supplement", "text": "第二段自由文本。"})
    view = explain.draft_view(d)
    assert view["withheld_count"] == 2
    assert view["withheld_reasons"] == ["unbound_numeric_prose", "unsupported_supplement"]
    assert "withheld_narrative" not in view
    assert "自由文本" not in str(view)


def test_actions_layer_passes_the_flag_through(ws, task):
    d = _draft(ws, task, withheld=("未绑定引用的一段。",))
    explain.save_draft(ws, d)
    with pytest.raises(ValueError, match="扣留"):
        actions.review_explanation(ws, draft_id=d["draft_id"], decision="accept",
                                   reviewer="round9-offline",
                                   expect_basis=d["basis_hash"])
    v = actions.review_explanation(ws, draft_id=d["draft_id"], decision="accept",
                                   reviewer="round9-offline",
                                   expect_basis=d["basis_hash"], allow_withheld=True,
                                   **_assertion_args(d))
    assert v["withheld_count"] == 1
    assert v["checks"]["human_decision"]["withheld_count"] == 1


def test_view_projects_only_known_reasons_and_counts_non_dict_entries(ws, task):
    d = _draft(ws, task, withheld=("已扣留的自由文本。",))
    d["withheld_narrative"].extend([
        "非结构化内容不得回显", {"reason": "未知的自由文本不得回显"},
    ])
    explain.save_draft(ws, d)
    view = actions.explanation_view(ws, draft_id=d["draft_id"], task_id=task.task_id)
    assert view["withheld_count"] == 3
    assert view["withheld_reasons"] == ["unbound_numeric_prose", "unknown"]
    assert "不得回显" not in str(view)
    with pytest.raises(ValueError, match="扣留"):
        _review(ws, d)
    assert _review(ws, d, allow_withheld=True)["checks"]["human_decision"]["withheld_count"] == 3


@pytest.mark.parametrize("invalid", [False, 7, "", {}])
def test_corrupt_withheld_container_is_not_a_clean_draft(ws, task, invalid):
    d = _draft(ws, task)
    d["withheld_narrative"] = invalid
    explain.save_draft(ws, d)
    view = actions.explanation_view(ws, draft_id=d["draft_id"], task_id=task.task_id)
    assert view["withheld_count"] is None
    assert view["withheld_reasons"] == ["unknown"]
    assert view["withheld_metadata_valid"] is False
    for allow in (False, True):
        with pytest.raises(ValueError, match="扣留记录格式异常"):
            _review(ws, d, allow_withheld=allow)
    assert "human_decision" not in explain.load_draft(ws, d["draft_id"])["checks"]
    for decision in ("question", "reject"):
        verdict = _review(ws, d, decision=decision)["checks"]["human_decision"]
        assert verdict["decision"] == decision and verdict["withheld_count"] is None


def test_missing_withheld_entries_cannot_override_the_validation_count(ws, task):
    d = _draft(ws, task)
    del d["withheld_narrative"]
    d["checks"]["numeric"]["detail"]["withheld_fragments"] = 1
    explain.save_draft(ws, d)
    assert not explain.draft_view(d)["withheld_metadata_valid"]
    with pytest.raises(ValueError, match="扣留记录格式异常"):
        _review(ws, d, allow_withheld=True)


@pytest.mark.parametrize("field,invalid", [
    ("checks", False), ("numeric", False), ("numeric", 7), ("detail", []),
])
def test_corrupt_validation_metadata_is_not_evidence_of_zero_withheld(ws, task, field, invalid):
    d = _draft(ws, task)
    del d["withheld_narrative"]
    owner = {"checks": d, "numeric": d["checks"], "detail": d["checks"]["numeric"]}[field]
    owner[field] = invalid
    explain.save_draft(ws, d)
    for allow in (False, True):
        with pytest.raises(ValueError, match="扣留记录格式异常"):
            _review(ws, d, allow_withheld=allow)
    view = actions.explanation_view(ws, draft_id=d["draft_id"], task_id=task.task_id)
    assert view["withheld_count"] is None
    assert view["withheld_reasons"] == ["unknown"]
    assert view["withheld_metadata_valid"] is False
    assert explain.load_draft(ws, d["draft_id"]) == d
    if field != "checks":
        assert _review(ws, d, decision="question")["checks"]["human_decision"]["withheld_count"] is None
    else:
        with pytest.raises(ValueError, match="无法保存复核决定"):
            _review(ws, d, decision="question")
        assert explain.load_draft(ws, d["draft_id"]) == d


def test_cli_flag_is_required_for_withheld_accept(ws, task, capsys):
    """CLI 不显式带 --allow-withheld 时不得静默接受带扣留段落的草稿。"""
    from finrisk.cli import main

    d = _draft(ws, task, withheld=("未绑定引用的一段。",))
    explain.save_draft(ws, d)
    base = ["explain-review", "--draft", d["draft_id"], "--decision", "accept",
            "--expect-basis", d["basis_hash"], "--reviewer", "round9-offline",
            "--db", str(ws.db_path)]
    assertions = _assertion_args(d)
    base += ["--expect-assertions", assertions["expect_assertions"],
             "--assertion-reviews", json.dumps(assertions["assertion_reviews"])]
    rc = main(base)
    assert rc != 0
    captured = capsys.readouterr()
    assert "扣留" in captured.out + captured.err
    rc2 = main(base + ["--allow-withheld"])
    assert rc2 == 0
    assert json.loads(capsys.readouterr().out)["withheld_count"] == 1


def test_http_rejects_non_boolean_confirmation(tmp_path):
    """HTTP 入口只认 JSON 布尔值，字符串/数字真值不得变成「已确认」。"""
    from finrisk.web.server import Workbench, make_server

    db, out = tmp_path / "ws.db", tmp_path / "out"
    out.mkdir()
    app = Workbench(db=db, out_dir=out, samples=(), allow_files=(),
                    requested_mode=None, reviewer="round9-offline",
                    host="127.0.0.1", port=0, sources_dir=None,
                    corpus_manifest=None)
    httpd = make_server(app)
    th = threading.Thread(target=httpd.serve_forever, daemon=True)
    th.start()
    base = f"http://127.0.0.1:{app.port}"
    try:
        def post(value):
            req = urllib.request.Request(
                base + "/api/explain/review",
                data=json.dumps({"task_id": "TSK-none", "draft_id": "EXD-none",
                                 "decision": "accept", "expect_basis": "x",
                                 "allow_withheld": value}).encode("utf-8"),
                method="POST")
            req.add_header("Content-Type", "application/json")
            req.add_header("X-Finrisk-Token", app.token)
            try:
                with urllib.request.urlopen(req, timeout=20) as resp:
                    return resp.status, resp.read().decode("utf-8", "replace")
            except urllib.error.HTTPError as exc:
                return exc.code, exc.read().decode("utf-8", "replace")

        for value in ("true", "1", 1, "yes"):
            status, body = post(value)
            assert status == 400
            assert "allow_withheld" in body
        for value in (True, False):
            status, body = post(value)
            assert status == 400                      # 草稿不存在，但已越过布尔校验
            assert "allow_withheld 必须是布尔值" not in body
    finally:
        httpd.shutdown()
        httpd.server_close()
        th.join(timeout=5)
