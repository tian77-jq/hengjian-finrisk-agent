"""EVAL-063 真实入口：会话读路径上的长记忆（真 HTTP、真 SQLite 文件）。

这些用例走**回环端口上的真服务**，不是直接调函数——否则"记忆接进读路径了"
这句话没有证据。同时钉住四条边界：
1. 每条注入的记忆必须带得出出处，且 `is_fact` 恒为 False；
2. 别的任务的条目不得串进来（向量通道也不例外）；
3. 预算超了**整条丢弃**，绝不返回被截断的片段（截断会造出假数字）；
4. 记忆读失败不得拖垮对话，但必须留下可观测的计数与状态。
"""
from __future__ import annotations

import json
import threading
import urllib.request
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]


# --------------------------------------------------------------------------- #
# 夹具：真服务 + 显式指定的记忆目录
# --------------------------------------------------------------------------- #
@pytest.fixture()
def mem_dir(tmp_path, monkeypatch):
    from finrisk.web.server import MEMORY_ENV, reset_dialogue_sessions

    target = tmp_path / "mem"
    target.mkdir()
    monkeypatch.setenv(MEMORY_ENV, str(target))
    reset_dialogue_sessions()
    try:
        yield target
    finally:
        reset_dialogue_sessions()


@pytest.fixture()
def server(tmp_path, mem_dir):
    from finrisk.web.server import Workbench, make_server, reset_dialogue_sessions

    reset_dialogue_sessions()
    app = Workbench(db=tmp_path / "ui.db", out_dir=tmp_path / "out",
                    port=0, token="eval063-token")
    httpd = make_server(app)
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    try:
        yield app
    finally:
        httpd.shutdown()
        httpd.server_close()
        reset_dialogue_sessions()


def _call(app, path: str, body: dict | None = None) -> dict:
    url = f"http://127.0.0.1:{app.port}{path}"
    data = None if body is None else json.dumps(body).encode("utf-8")
    request = urllib.request.Request(url, data=data,
                                     method="POST" if body else "GET")
    request.add_header("X-Finrisk-Token", app.token)
    if body is not None:
        request.add_header("Content-Type", "application/json")
    with urllib.request.urlopen(request, timeout=30) as response:
        return json.loads(response.read().decode("utf-8"))


def _seed(mem_dir: Path, entries: list[dict]) -> None:
    """预先写记忆库：模拟"上一个会话/上一次运行留下的长记忆"。"""
    from finrisk.capability.memory import MemoryStore

    with MemoryStore(mem_dir / "memory.db") as store:
        for entry in entries:
            store.remember(**entry)


def _open(app, task_id: str | None = None) -> dict:
    body = {"line": "risk_review"}
    if task_id:
        body["task_id"] = task_id
    return _call(app, "/api/dialogue/open", body)


def _turn(app, sid: str, utterance: str, slots: dict | None = None) -> dict:
    body = {"session_id": sid, "utterance": utterance}
    if slots is not None:
        body["slots"] = slots
    return _call(app, "/api/dialogue/turn", body)


# --------------------------------------------------------------------------- #
# 1. 预热回执
# --------------------------------------------------------------------------- #
def test_open_reports_memory_warm_receipt(server, mem_dir):
    _seed(mem_dir, [
        {"text": "优先看营业收入和归母净利润", "kind": "preference", "scope": "global",
         "payload": {"field": "preferred_metrics",
                     "value": ["营业收入", "归母净利润"],
                     "confirmation": "confirmed_human"}},
        {"text": "交通银行 2024 年三季度营业收入 1234 百万元",
         "kind": "fact_anchor", "task_id": "TSK-A"},
    ])
    opened = _open(server, "TSK-A")
    warm = opened["memory"]
    assert warm["attached"] is True
    assert warm["status"] == "ok"
    assert warm["items"] == 2
    assert warm["profile_applied"] == 1
    assert "profile" in warm["elapsed_ms"], "预热必须给出分通道耗时"


# --------------------------------------------------------------------------- #
# 2. 注入带出处，且不是事实
# --------------------------------------------------------------------------- #
def test_turn_injects_memory_items_with_provenance_and_is_fact_false(server, mem_dir):
    _seed(mem_dir, [
        {"text": "交通银行 2024 年三季度营业收入 1234 百万元",
         "kind": "fact_anchor", "task_id": "TSK-A"},
    ])
    opened = _open(server, "TSK-A")
    turn = _turn(server, opened["session_id"], "帮我核验三季度营业收入",
                 {"entity": "交通银行", "metrics": ["营业收入"]})

    ctx = turn["memory_context"]
    assert ctx["status"] == "ok"
    assert ctx["items"], ctx
    first = ctx["items"][0]
    assert "交通银行" in first["text"]
    assert first["is_fact"] is False, "记忆条目永远不能标成事实"
    prov = first["provenance"]
    assert prov["source"] and prov["created_at"]
    assert prov["bm25_rank"] == 1
    assert 0.0 < prov["cosine"] <= 1.0
    assert ctx["budget"]["truncated_items"] == 0
    assert "记忆不是事实" in ctx["explain"]


# --------------------------------------------------------------------------- #
# 3. 作用域隔离
# --------------------------------------------------------------------------- #
def test_other_task_items_never_leak_into_turn_context(server, mem_dir):
    _seed(mem_dir, [
        {"text": "工商银行 2024 年三季度营业收入 999 百万元",
         "kind": "fact_anchor", "task_id": "TSK-B"},
        {"text": "交通银行 2024 年三季度营业收入 1234 百万元",
         "kind": "fact_anchor", "task_id": "TSK-A"},
    ])
    opened = _open(server, "TSK-A")
    turn = _turn(server, opened["session_id"], "三季度营业收入",
                 {"entity": "交通银行", "metrics": ["营业收入"]})

    texts = [it["text"] for it in turn["memory_context"]["items"]]
    assert texts
    assert all("工商银行" not in t for t in texts), texts


# --------------------------------------------------------------------------- #
# 4. 冲突画像不进提示词
# --------------------------------------------------------------------------- #
def test_conflicted_profile_is_withheld_from_prompt_hints(server, mem_dir):
    _seed(mem_dir, [
        {"text": "单位口径保持原样", "kind": "preference", "scope": "global",
         "payload": {"field": "unit_policy", "value": "keep_original",
                     "confirmation": "confirmed_human"}},
        {"text": "单位口径换算成元", "kind": "preference", "scope": "global",
         "payload": {"field": "unit_policy", "value": "convert_to_yuan",
                     "confirmation": "confirmed_human"}},
        {"text": "优先看营业收入", "kind": "preference", "scope": "global",
         "payload": {"field": "preferred_metrics", "value": ["营业收入"],
                     "confirmation": "confirmed_human"}},
    ])
    opened = _open(server, "TSK-A")
    turn = _turn(server, opened["session_id"], "看营业收入",
                 {"entity": "交通银行", "metrics": ["营业收入"]})

    hints = turn["memory_context"]["profile"]
    assert hints["preferred"] == {"preferred_metrics": ["营业收入"]}
    assert "unit_policy" not in hints["preferred"]
    assert hints["unresolved"] == ["单位口径"]
    detail = turn["memory_context"]["profile_detail"]
    assert detail["conflicted"]["unit_policy"]["values"] == ["convert_to_yuan",
                                                            "keep_original"]


# --------------------------------------------------------------------------- #
# 5. 预算：整条丢弃，绝不截断
# --------------------------------------------------------------------------- #
def test_budget_drops_whole_items_and_never_truncates(server, mem_dir):
    long_body = "营业总收入明细" + "（一）营业收入构成" * 120      # 远超 800 字上限
    short_body = "优先看营业收入和归母净利润"
    assert len(long_body) > 800
    _seed(mem_dir, [
        {"text": long_body, "kind": "fact_anchor", "task_id": "TSK-A"},
        {"text": short_body, "kind": "preference", "scope": "global"},
    ])
    opened = _open(server, "TSK-A")
    turn = _turn(server, opened["session_id"], "营业总收入明细",
                 {"entity": "交通银行", "metrics": ["营业收入"]})

    ctx = turn["memory_context"]
    assert ctx["budget"]["dropped_items"] >= 1, ctx["budget"]
    assert ctx["budget"]["truncated_items"] == 0
    # 返回的每一条都必须是**库里的完整原文**，不能是任何一段前缀
    for item in ctx["items"]:
        assert item["text"] in (long_body, short_body), item["text"][:40]
        assert item["text"] != long_body, "超预算条目必须整条消失，不得出现片段"


# --------------------------------------------------------------------------- #
# 6. 失败降级但可观测
# --------------------------------------------------------------------------- #
def test_memory_failure_degrades_but_is_observable(server):
    from finrisk.web.server import dialogue_sessions

    opened = _open(server, "TSK-A")
    dialogue_sessions().memory.close()          # 人为弄坏：连接已关闭

    turn = _turn(server, opened["session_id"], "核验营业收入",
                 {"entity": "交通银行", "metrics": ["营业收入"]})
    ctx = turn["memory_context"]
    assert ctx["status"] == "unavailable"
    assert ctx["items"] == []
    assert turn["effective"]["entity"] == "交通银行", "对话本身必须照常成立"
    stats = dialogue_sessions().stats()
    assert stats["memory_failures"] >= 1
    assert stats["memory_last_error"]


# --------------------------------------------------------------------------- #
# 7. 关会话落锚点：只有语境完整才写
# --------------------------------------------------------------------------- #
def test_close_endpoint_persists_anchor_only_for_complete_context(server, mem_dir):
    from finrisk.capability.memory import MemoryStore

    def anchors(task_id: str) -> list[str]:
        with MemoryStore(mem_dir / "memory.db") as store:
            # 必须带 task_id：不给 task_id 时 items() 只返回全局条目（作用域隔离）
            return [i.text for i in store.items(kinds=("dialogue_anchor",),
                                                task_id=task_id)]

    complete = _open(server, "TSK-C")
    _turn(server, complete["session_id"], "核验营业收入",
          {"entity": "交通银行", "metrics": ["营业收入"]})
    closed = _call(server, "/api/dialogue/close",
                   {"session_id": complete["session_id"]})
    assert closed["closed"] is True
    after_complete = anchors("TSK-C")
    assert len(after_complete) == 1
    assert "交通银行" in after_complete[0] and "营业收入" in after_complete[0]

    # 残缺语境：只有任务、没有主体与指标 —— 不许写
    partial = _open(server, "TSK-D")
    _turn(server, partial["session_id"], "你好")
    _call(server, "/api/dialogue/close", {"session_id": partial["session_id"]})
    assert anchors("TSK-D") == [], "残缺语境写进长记忆，下次会被当成已知事实"
    assert anchors("TSK-C") == after_complete, "别的任务的锚点不得被顺带改动"


# --------------------------------------------------------------------------- #
# 8. 默认不启用
# --------------------------------------------------------------------------- #
def test_memory_is_detached_without_env(tmp_path, monkeypatch):
    from finrisk.web.server import MEMORY_ENV, dialogue_sessions, reset_dialogue_sessions

    monkeypatch.delenv(MEMORY_ENV, raising=False)
    reset_dialogue_sessions()
    try:
        opened = dialogue_sessions().open(line="risk_review", task_id="TSK-X")
        assert opened["memory"]["attached"] is False
        turn = dialogue_sessions().turn(opened["session_id"], "核验营业收入")
        assert turn["memory_context"]["status"] == "detached"
        assert turn["memory_context"]["items"] == []
    finally:
        reset_dialogue_sessions()
