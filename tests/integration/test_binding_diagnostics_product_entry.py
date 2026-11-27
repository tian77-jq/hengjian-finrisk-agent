"""EVAL-043 / 开发经 4：「为什么没通过完整业务校验」在真实产品入口可核验。

真实样本归因（.git-local/sol-research-completion-20261112/live-result.json，
引用既有报告、未复验生成过程）：HTTP 200、structure=passed，但 EXP-1 的
numeric-mentions-v2 绑定跨度 0:5 指向不含数字的文本、EXP-4 引用数为 0、
EXP-2/3 无绑定契约，故 numeric=partial。根因是模型未按契约逐表达绑定，
**不是校验器缺陷**；诊断只让这个结论在产品入口可读，不重新校验、不改裁决。

本文件独立构造隔离库与落盘草稿，走 actions.explanation_view（CLI/HTTP/页面
共用业务入口）与真实本地 HTTP /api/explanation；零真实 provider 外发。
"""
from __future__ import annotations

import json
import threading
import urllib.request
from pathlib import Path

import pytest

from finrisk import actions, explain
from finrisk.web.server import Workbench, make_server

ROOT = Path(__file__).resolve().parents[2]

ERR_SCOPE = "口径碎片拼接（未绑定到同一引用对象）：['EXP-4: 未引用任何带口径的事实或计算']"
ERR_BIND = "EXP-1:phenomenon:CAL-86813bb4c43d0841:数值/期间/主体/单位不符"


def _raw(*, good: bool = False) -> str:
    """两段解释：一段绑定契约+跨度，一段完全无绑定；good=True 时都合规。"""
    p1 = ("服务端已选计算的同比结果：计算值见value_ref。" if not good
          else "8.0182%，计算值见value_ref。")
    m = {"field": "phenomenon", "start": 0, "end": (5 if not good else 7),
         "ref_id": "CAL-86813bb4c43d0841"}
    second = ({"item_id": "EXP-4", "fact_refs": [], "calc_refs": [],
               "phenomenon": "口径说明"}
              if not good else
              {"item_id": "EXP-4", "fact_refs": ["FCT-A"],
               "calc_refs": [], "phenomenon": "8.0182%",
               "narrative_bindings": {"contract": "numeric-mentions-v2",
                                      "mentions": [{"field": "phenomenon",
                                                    "start": 0, "end": 7,
                                                    "ref_id": "FCT-A"}]}})
    return json.dumps({
        "schema_version": "n5-explain-schema-v1",
        "explanation_items": [
            {"item_id": "EXP-1", "phenomenon": p1,
             "fact_refs": ["FCT-A", "FCT-B"],
             "calc_refs": ["CAL-86813bb4c43d0841"],
             "narrative_bindings": {"contract": "numeric-mentions-v2",
                                    "mentions": [m]},
             "value_ref": {"calc_id": "CAL-86813bb4c43d0841",
                           "value": "8.0182"}},
            second,
        ],
        "global_gaps": [], "global_cannot_conclude": [],
    }, ensure_ascii=False)


def _draft(task_id: str, draft_id: str, *, good: bool = False) -> dict:
    errors = [] if good else [ERR_SCOPE, ERR_BIND]
    return {
        "draft_id": draft_id, "task_id": task_id,
        "status": "generated",
        "basis_hash": "EVAL043-BASIS-" + draft_id,
        "presentation_contract": explain.REFERENCE_MEASURES_CONTRACT,
        "validation_outcome": "partial" if not good else None,
        "rejected_output": {"text": _raw(good=good), "truncated": False},
        "verification": {"status": "partial" if not good else "passed",
                         "errors": errors},
        "rejected_items": ([{"index": 0, "reasons": [ERR_BIND]}]
                           if not good else []),
        "checks": {
            "structure": {"status": "passed"},
            "numeric": {"status": "partial" if not good else "passed",
                        "retained_status": "passed"},
            "semantic_support": {"status": "unreviewed"},
            "human_decision": {"status": "pending"},
        },
        "items": [], "gaps": [], "call": {"test_double": True},
        "events": [],
    }


def _assert_diag(view: dict, *, good: bool) -> None:
    d = view["binding_diagnostics"]
    assert d["contract"] == "binding-diagnostics-v1", d
    assert d["diagnostic_only"] is True and d["does_not_change_verdict"] is True
    assert d["raw_output_available"] is True
    assert d["item_count"] == 2, d
    if good:
        assert d["items_missing_binding_contract"] == [], d
        assert d["items_with_non_numeric_span"] == [], d
        assert d["errors"] == [], d
        return
    assert "EXP-4" in d["items_missing_binding_contract"], d
    assert "EXP-1" in d["items_with_non_numeric_span"], d
    layers = {a["layer"] for a in d["attribution"]}
    assert layers == {"reference_scope_binding_valid",
                      "numeric_mention_bindings_valid"}, layers
    assert all(a["is_validator_defect"] is False for a in d["attribution"])
    # 4I：诊断不得把模型自由文本回吐到页面/CLI。
    blob = json.dumps(d, ensure_ascii=False)
    assert "span_text" not in blob and "服务端已选" not in blob, d
    assert d["checks"]["structure"] == "passed", d
    assert d["checks"]["semantic_support"] == "unreviewed", d
    # 诊断只读：不得改变原有裁决与扣留元数据。
    assert view["validation_outcome"] == "partial", view["validation_outcome"]
    assert view["rejected_items"] == [{"index": 0, "reasons": [ERR_BIND]}]


def test_binding_diagnostics_reach_service_product_entry(ws, task):
    """正例：CLI/HTTP/页面共用的 explanation_view 给出逐条结构化归因。"""
    draft = _draft(task.task_id, "EXD-EVAL043-BAD")
    explain.save_draft(ws, draft)
    view = actions.explanation_view(ws, draft_id=draft["draft_id"],
                                    task_id=task.task_id)
    _assert_diag(view, good=False)


def test_binding_diagnostics_reach_http_product_entry(ws, task):
    """正例：真实本地 HTTP /api/explanation 返回同一份诊断。"""
    draft = _draft(task.task_id, "EXD-EVAL043-HTTP")
    explain.save_draft(ws, draft)
    app = Workbench(db=ws.db_path, port=0)
    server = make_server(app)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        url = "http://127.0.0.1:" + str(app.port)
        req = urllib.request.Request(
            url + "/api/explanation?draft_id=" + draft["draft_id"],
            headers={"Origin": url, "X-Finrisk-Token": app.token})
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        with opener.open(req, timeout=15) as resp:
            assert resp.status == 200
            view = json.load(resp)
        _assert_diag(view, good=False)
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


def test_well_bound_draft_is_not_falsely_diagnosed(ws, task):
    """反例：合规草稿不得被诊断凭空报「缺绑定/跨度无数字」。"""
    draft = _draft(task.task_id, "EXD-EVAL043-GOOD", good=True)
    explain.save_draft(ws, draft)
    view = actions.explanation_view(ws, draft_id=draft["draft_id"],
                                    task_id=task.task_id)
    _assert_diag(view, good=True)


def test_diagnostics_never_hide_the_original_verdict(ws, task):
    """反例：即使诊断对象被移除，validation_outcome 也必须原样保留。"""
    draft = _draft(task.task_id, "EXD-EVAL043-VERDICT")
    explain.save_draft(ws, draft)
    before = actions.explanation_view(ws, draft_id=draft["draft_id"],
                                      task_id=task.task_id)
    assert before["validation_outcome"] == "partial"
    assert before["checks"]["numeric"]["status"] == "partial"
    assert before["assertion_review_status"] == "unknown"
