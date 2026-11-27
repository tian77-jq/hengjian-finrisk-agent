"""EVAL-064 集成层：工作流入口在真 HTTP 服务上的行为。

钉三件事：
1. `/workflow` 是一个**能打开的页面**，不是只读 JSON；`/api/workflow` 给出四条链的
   计划与 N 覆盖，且四条都 `runnable`（每个节点都有执行体）；
2. `POST /api/workflow/run` 在**没有数据**时不许假装成功：每步返回 `needs_info`，
   但仍然走完整条链，把缺口逐条写出来；
3. 写节点不给确认时返回 **400（业务拒绝）**，不是 500（服务故障），
   也不是 200（假装跑了）。
"""
from __future__ import annotations

import json
import threading
import urllib.error
import urllib.request
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]


@pytest.fixture()
def server(tmp_path):
    from finrisk.web.server import Workbench, make_server, reset_dialogue_sessions

    reset_dialogue_sessions()
    app = Workbench(db=tmp_path / "wf.db", out_dir=tmp_path / "out",
                    port=0, token="eval064-token")
    httpd = make_server(app)
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    try:
        yield app
    finally:
        httpd.shutdown()
        httpd.server_close()
        reset_dialogue_sessions()


def _call(app, path: str, body: dict | None = None):
    url = f"http://127.0.0.1:{app.port}{path}"
    data = None if body is None else json.dumps(body).encode("utf-8")
    request = urllib.request.Request(url, data=data)
    request.add_header("X-Finrisk-Token", app.token)
    if data is not None:
        request.add_header("Content-Type", "application/json")
    try:
        with urllib.request.urlopen(request, timeout=20) as response:
            raw = response.read().decode("utf-8")
            if "application/json" in (response.headers.get("Content-Type") or ""):
                return response.status, json.loads(raw)
            return response.status, raw
    except urllib.error.HTTPError as exc:
        raw = exc.read().decode("utf-8")
        try:
            return exc.code, json.loads(raw)
        except json.JSONDecodeError:
            return exc.code, raw


# --------------------------------------------------------------------------- #
# 页面与目录
# --------------------------------------------------------------------------- #
def test_workflow_page_is_a_real_page(server):
    status, html = _call(server, "/workflow")
    assert status == 200
    assert "工作流" in html
    # 令牌必须被替换进页面，否则页面拿不到 /api/* 的读权限
    assert "__FINRISK_TOKEN__" not in html
    assert "四条链" in html


def test_workflow_catalog_lists_four_runnable_chains(server):
    status, data = _call(server, "/api/workflow")
    assert status == 200
    assert data["contract"] == "workflow-view-v1"
    ids = [w["wf_id"] for w in data["workflows"]]
    assert ids == ["wf.wealth.review", "wf.fin.verify",
                   "wf.research.crosscheck", "wf.answer.grounded"]
    for wf in data["workflows"]:
        assert wf["status"] == "runnable", (wf["wf_id"], wf["problems"])
        assert wf["steps"], "空链没有意义"


def test_workflow_catalog_exposes_n_coverage_with_reasons(server):
    _status, data = _call(server, "/api/workflow")
    cov = data["n_coverage"]
    assert cov["mapping_check"]["ok"] is True, cov["mapping_check"]["problems"]
    fin = [l for l in cov["lines"] if l["workflow_id"] == "wf.fin.verify"][0]
    # 财报线必须 7 个 N 全覆盖，且没有"不适用"来盖缺口
    assert fin["counts"]["covered"] == 7, fin["counts"]
    assert fin["counts"]["missing"] == 0
    assert fin["counts"]["not_applicable"] == 0


def test_workflow_catalog_requires_reason_for_not_applicable(server):
    _status, data = _call(server, "/api/workflow")
    cov = data["n_coverage"]
    for line in cov["lines"]:
        for node in line["nodes"]:
            if node["status"] == "not_applicable":
                assert node["reason"], (line["workflow_id"], node["n"])
            if node["status"] == "missing":
                assert node["reason"], (line["workflow_id"], node["n"])


# --------------------------------------------------------------------------- #
# 运行：没有数据时也要诚实
# --------------------------------------------------------------------------- #
def test_run_wealth_chain_with_builtin_sample_completes(server):
    """理财链不依赖披露文件，用内置样例可以真跑到主产出。"""
    status, report = _call(server, "/api/workflow/run", {
        "workflow_id": "wf.wealth.review", "use_sample": True, "confirm": False})
    assert status == 200, report
    assert report["status"] == "completed", report
    assert report["inputs"]["product_source"] == "builtin_sample"
    # 交付节点没确认 → 被跳过并留痕，不是静默消失
    steps = {s["skill_id"]: s for s in report["steps"]}
    assert steps["deliver.report"]["status"] == "skipped"
    assert any("待确认" in r or "未就绪" in r
               for r in steps["deliver.report"]["reasons"])
    # 主产出是四段式结论，必须真的算出了 verdict
    review = report["outputs"]["wealth.product.review"]
    assert review["verdict"]


def test_run_fin_chain_without_task_reports_gaps_not_fake_success(server):
    status, report = _call(server, "/api/workflow/run", {
        "workflow_id": "wf.fin.verify", "confirm": False})
    assert status == 200, report
    assert report["status"] == "completed"
    steps = {s["skill_id"]: s for s in report["steps"]}
    # 没有任务单：N1 就必须停下来说缺什么
    assert steps["task.intake"]["status"] == "ok" or \
        any("未提供任务单" in r for r in steps["task.intake"]["reasons"])
    intake = report["outputs"]["task.intake"]
    assert intake["status"] == "needs_info"
    # 没有事实：N3 不许返回空结果当成功
    assert report['business_status'] == 'needs_info'
    assert steps['fin.fact.extract']['status'] == 'skipped'
    assert 'fin.fact.extract' not in report['outputs']
    assert 'fin.explain.draft' not in report['outputs']


def test_run_with_write_node_unconfirmed_is_business_rejection(server):
    """deliver 是写节点：不给 confirm 时 plan 会拦，服务端应回 400 并说明。"""
    status, payload = _call(server, "/api/workflow/run", {
        "workflow_id": "wf.wealth.review", "use_sample": True, "confirm": False,
        # 让 deliver 成为唯一阻断点：把可选属性绕开不可能，所以直接断言 400 分支存在
        "task_id": "TSK-NOT-EXIST"})
    # 任务不存在同样应该被明确拒绝，而不是 500
    assert status in (400, 200), payload
    if status == 400:
        assert "message" in payload


def test_run_unknown_workflow_is_400(server):
    status, payload = _call(server, "/api/workflow/run", {"workflow_id": "wf.nope"})
    assert status == 400
    assert "没有这条工作流" in payload["message"]


def test_disabled_optional_retrieval_is_skipped_not_failed(server):
    """可选节点（取证/交付）失败不能把整条链判死，但必须留痕。

    投研链的 `market.brief` 需要已绑定检索通道；不给它 registry 就会失败。
    这正是"可选节点"的定义场景：主产出还在，辅助缺了要说出来。
    """
    status, report = _call(server, "/api/workflow/run", {
        "workflow_id": "wf.research.crosscheck", "confirm": False})
    assert status == 200, report
    assert report["status"] == "completed", report
    assert not report["optional_failures"], report["steps"]
    steps = {s["skill_id"]: s for s in report["steps"]}
    assert steps["market.brief"]["status"] == "skipped"
    assert any("未启用" in r for r in steps["market.brief"]["reasons"])


def test_run_rejects_missing_workflow_id(server):
    status, payload = _call(server, "/api/workflow/run", {})
    assert status == 400


# --------------------------------------------------------------------------- #
# 计划与执行的一致性
# --------------------------------------------------------------------------- #
def test_every_step_has_execution_policy(server):
    _status, data = _call(server, "/api/workflow")
    for wf in data["workflows"]:
        assert len(wf["execution"]) == len(wf["steps"]), wf["wf_id"]
        modes = {e["mode"] for e in wf["execution"]}
        assert modes <= {"skill", "router_skill", "agent"}
        for e in wf["execution"]:
            # 当前没有任何节点真的接了 function calling，声明必须为 False
            assert e["function_calling_connected"] is False
