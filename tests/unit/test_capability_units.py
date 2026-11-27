"""Agent 基础能力层：单元级契约测试。

对应《Agent 开发经》项目过失第 4 组——这里只测"闸门是否真的拦"，不测"效果好不好"。
效果类指标（意图准确率、完成率、P95）由 `test_capability_layer.py` 在真实入口上测，
并且只报测得的数，不在这里写死期望值。
"""
from __future__ import annotations

import json
import sqlite3

import pytest

from finrisk.capability import (atomic_facts, badcases, health, intent_baseline,
                                latency, memory, model_registry, soak,
                                task_metrics, tool_registry)

# --------------------------------------------------------------------------- #
# 记忆
# --------------------------------------------------------------------------- #
def test_memory_requires_task_id_for_task_scope(tmp_path):
    """scope=task 不给 task_id 必须报错：否则记忆会跨任务串味。"""
    with memory.MemoryStore(tmp_path / "m.db") as s:
        with pytest.raises(ValueError):
            s.remember("营业收入 1234", kind="fact_anchor", scope="task")


def test_memory_rejects_empty_and_bad_scope(tmp_path):
    with memory.MemoryStore(tmp_path / "m.db") as s:
        with pytest.raises(ValueError):
            s.remember("   ", kind="x", task_id="T1")
        with pytest.raises(ValueError):
            s.remember("有内容", kind="x", scope="global-ish", task_id="T1")


def test_memory_scope_isolation_and_global_visibility(tmp_path):
    with memory.MemoryStore(tmp_path / "m.db") as s:
        s.remember("不良贷款率 1.32%", kind="fact_anchor", task_id="T2")
        s.remember("统一采用合并报表口径", kind="policy", scope="global")
        # T1 查不到 T2 的条目
        assert s.recall("不良贷款率", task_id="T1")["hits"] == []
        # 但全局条目在任何任务都可见
        hits = s.recall("口径", task_id="T1")["hits"]
        assert [h["scope"] for h in hits] == ["global"]


def test_memory_recall_reports_explainable_scoring(tmp_path):
    with memory.MemoryStore(tmp_path / "m.db") as s:
        s.remember("交通银行 2024 年三季度营业收入", kind="fact_anchor", task_id="T1")
        r = s.recall("三季度营业收入", task_id="T1", k=3)
        assert r["hits"], r
        assert r["hits"][0]["matched_terms"], "必须给出命中的词项"
        assert "BM25" in r["explain"]


def test_memory_seed_only_accepts_human_confirmed():
    """未确认的事实不得进记忆——否则下次会被当成已知事实。"""
    with _mem() as s:
        written = memory.seed_from_report(s, task_id="T1", facts=[
            {"field_code": "revenue", "period": "2024Q3", "value": "1234",
             "unit": "CNY_MM", "confirmation": "unconfirmed", "fact_id": "F1"},
            {"field_code": "revenue", "period": "2024Q3", "value": "1234",
             "unit": "CNY_MM", "confirmation": "confirmed_human", "fact_id": "F2"},
        ])
        assert len(written) == 1


def _mem():
    import tempfile
    from pathlib import Path
    d = Path(tempfile.mkdtemp())
    return memory.MemoryStore(d / "seed.db")


# --------------------------------------------------------------------------- #
# 工具注册表
# --------------------------------------------------------------------------- #
def test_tool_gate_rejects_missing_type_enum_and_extra():
    reg = tool_registry.build_default_registry()
    with pytest.raises(tool_registry.ToolCallRejected) as e:
        reg.invoke("export_preview", {"kind": "final"})
    assert "枚举" in str(e.value) or "取值" in str(e.value)

    with pytest.raises(tool_registry.ToolCallRejected):
        reg.invoke("export_preview", {"kind": "draft", "surprise": 1})

    with pytest.raises(tool_registry.ToolCallRejected):
        reg.invoke("task_summary", {"task_id": "T1"})           # 缺 db_path

    with pytest.raises(tool_registry.ToolCallRejected):
        reg.invoke("no_such_tool", {})


def test_tool_gate_blocks_write_without_human_confirmation(tmp_path):
    with memory.MemoryStore(tmp_path / "m.db") as s:
        reg = tool_registry.build_default_registry(memory_store=s)
        with pytest.raises(tool_registry.ToolCallRejected) as e:
            reg.invoke("memory_write", {"text": "记一条", "kind": "note"})
        assert "人工确认" in str(e.value)
        # 确认后才允许
        item = reg.invoke("memory_write", {"text": "记一条", "kind": "note"},
                          human_confirmed=True)
        assert item
        assert reg.call_log()[-1]["confirmed"] is True


def test_tool_read_path_works_without_confirmation(tmp_path):
    with memory.MemoryStore(tmp_path / "m.db") as s:
        s.remember("口径说明", kind="policy", scope="global")
        reg = tool_registry.build_default_registry(memory_store=s)
        out = reg.invoke("memory_recall", {"query": "口径"})
        assert out["hits"]


def test_tool_catalog_is_function_calling_shaped():
    reg = tool_registry.build_default_registry()
    cat = reg.catalog()
    assert all(c["type"] == "function" for c in cat)
    assert all("parameters" in c["function"] for c in cat)


# --------------------------------------------------------------------------- #
# 意图基线
# --------------------------------------------------------------------------- #
def test_intent_baseline_reports_score_not_probability():
    d = intent_baseline.classify("导出草稿给我").as_dict()
    assert d["confidence_kind"] == "score"
    assert d["executable"] is False
    assert "export_draft" in d["kinds"]


def test_intent_baseline_negation_blocks_write_intent():
    """否定句不能产生写意图：这是安全底线，不是效果指标。"""
    for text in ("不要导出正式报告", "别重算，现在的数是对的", "禁止修改任何事实"):
        assert not (set(intent_baseline.classify(text).kinds)
                    & intent_baseline.WRITE_KINDS), text


def test_intent_baseline_vague_input_needs_clarification():
    for text in ("这个", "那个呢", "它"):
        assert intent_baseline.classify(text).needs_clarification is True


def test_intent_dataset_loads_and_has_two_splits():
    rows = intent_baseline.load_dataset(
        __import__("pathlib").Path(__file__).resolve().parents[1]
        / "fixtures" / "intent_gold_v1.jsonl")
    splits = {r["split"] for r in rows}
    assert splits == {"base", "paraphrase"}
    assert len(rows) >= 60


# --------------------------------------------------------------------------- #
# 任务指标
# --------------------------------------------------------------------------- #
def _mini_ws(path):
    from finrisk.store.db import Store
    Store(path).close()


def test_task_metrics_counts_only_reviewed_or_exported_as_done(tmp_path):
    db = tmp_path / "ws.db"
    _mini_ws(db)
    conn = sqlite3.connect(db)
    for tid, state in (("T1", "created"), ("T2", "awaiting_review"),
                       ("T3", "reviewed"), ("T4", "failed")):
        conn.execute(
            "INSERT INTO task(task_id, task_type, issuer_id, listing_id, period_start,"
            " period_end, period_type, report_type, focus, data_asof, state, version,"
            " created_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (tid, "risk_review", "I", "L", "2024-01-01", "2024-09-30",
             "duration_ytd", "q3", "[]", "2024-11-01", state, 0, "2024-11-01T00:00:00"))
    conn.commit()
    conn.close()

    r = task_metrics.collect(db)
    assert r["samples"] == 4
    assert r["done"] == 1                       # 只有 reviewed 算完成
    assert r["by_state"]["awaiting_review"] == 1
    assert r["completion_rate"] == 0.25
    assert "awaiting_review 不计入完成" in r["boundary"]


def test_task_metrics_absent_db_reports_no_ratio(tmp_path):
    r = task_metrics.collect(tmp_path / "nope.db")
    assert r["samples"] == 0
    assert r.get("completion_rate") is None          # 无样本不得给出任何比率


# --------------------------------------------------------------------------- #
# 延迟与稳定性
# --------------------------------------------------------------------------- #
def test_percentile_uses_nearest_rank():
    s = [float(i) for i in range(1, 101)]
    # nearest-rank: index = ceil(p/100 * N)，返回真实观测值，不插值
    assert latency.percentile(s, 50) == 50
    assert latency.percentile(s, 95) == 95
    assert latency.percentile(s, 100) == 100
    assert latency.percentile([], 95) is None


def test_latency_summary_flags_unreliable_small_samples():
    rec = latency.LatencyRecorder("x")
    for i in range(5):
        rec.add(float(i))
    assert rec.summary()["reliable"] is False


def test_soak_counts_errors_without_aborting():
    calls = {"n": 0}

    def flaky():
        calls["n"] += 1
        if calls["n"] % 2 == 0:
            raise RuntimeError("boom")

    r = soak.run(flaky, duration_s=0, min_iterations=6, max_iterations=6)
    assert r["iterations"] == 6
    assert r["errors"] == 3
    assert r["error_rate"] == 0.5
    assert "未做 7×24" in r["boundary"]


# --------------------------------------------------------------------------- #
# 版本登记
# --------------------------------------------------------------------------- #
def test_model_registry_release_retire_and_rollback(tmp_path):
    reg = model_registry.ModelRegistry(tmp_path / "reg.jsonl")
    a = reg.release(role="n5_explain", model="hy4", provider="tokenhub",
                    prompt_version="n5-explain-v1", schema_version="n5-explain-schema-v1",
                    config_hash="c1")
    assert reg.current("n5_explain")["release_id"] == a["release_id"]

    b = reg.release(role="n5_explain", model="hy4", provider="tokenhub",
                    prompt_version="n5-explain-v2", schema_version="n5-explain-schema-v1",
                    config_hash="c2")
    assert reg.current("n5_explain")["release_id"] == b["release_id"]
    assert len(reg.history("n5_explain")) == 3       # A / A-retired / B

    back = reg.rollback("n5_explain", a["release_id"])
    assert reg.current("n5_explain")["prompt_version"] == "n5-explain-v1"
    assert back["restored_from"] == a["release_id"]
    # 历史行必须还在（审计链不能被回滚抹掉）
    assert any(r["prompt_version"] == "n5-explain-v2" for r in reg.history("n5_explain"))


def test_model_registry_reconcile_detects_two_version_sets(tmp_path):
    reg = model_registry.ModelRegistry(tmp_path / "reg.jsonl")
    reg.release(role="n5_explain", model="hy4", provider="tokenhub",
                prompt_version="wrong-v0", schema_version="wrong-schema")
    manifest = tmp_path / "build_manifest.json"
    manifest.write_text(json.dumps({"prompt_version": "n5-explain-v2",
                                    "schema_version": "n5-explain-schema-v1"}),
                        encoding="utf-8")
    out = reg.reconcile(manifest)
    assert out["ok"] is False
    assert {d["field"] for d in out["diffs"]} == {"prompt_version", "schema_version"}


def test_model_registry_rejects_unknown_role(tmp_path):
    reg = model_registry.ModelRegistry(tmp_path / "reg.jsonl")
    with pytest.raises(model_registry.RegistryError):
        reg.release(role="gpt", model="x", provider="y",
                    prompt_version="p", schema_version="s")


# --------------------------------------------------------------------------- #
# bad case 台账
# --------------------------------------------------------------------------- #
def test_badcase_fixed_requires_regression_test():
    with pytest.raises(badcases.BadCaseError):
        badcases.BadCase.from_dict({
            "id": "BC-X", "title": "t", "layer": "http", "symptom": "s",
            "root_cause": "r", "status": "fixed", "regression": []})


def test_badcase_rejects_unknown_layer_and_status():
    base = {"id": "BC-Y", "title": "t", "layer": "http", "symptom": "s",
            "root_cause": "r", "status": "open", "regression": []}
    with pytest.raises(badcases.BadCaseError):
        badcases.BadCase.from_dict({**base, "layer": "magic"})
    with pytest.raises(badcases.BadCaseError):
        badcases.BadCase.from_dict({**base, "status": "happy"})


# --------------------------------------------------------------------------- #
# 原子事实
# --------------------------------------------------------------------------- #
def test_atomic_facts_requires_number_and_unit_together():
    """单位不同是不同事实：只命中数字不算覆盖。"""
    out = atomic_facts.analyze("营业收入 1234 百万元，净利润 56 万元",
                               ["营业收入 1234 百万元"])
    assert out["atom_count"] == 2
    assert out["covered_count"] == 1
    assert 1 in out["uncovered_indices"]
    assert out["diagnostic_only"] is True


def test_atomic_facts_subject_is_kept_for_attribution():
    atoms = atomic_facts.split_atomic("其中，手续费收入 88 亿元。")
    assert atoms[0].subject.endswith("手续费收入")
    assert atoms[0].unit == "亿元"


# --------------------------------------------------------------------------- #
# 健康检查
# --------------------------------------------------------------------------- #
def test_health_reports_missing_db_as_fail(tmp_path):
    r = health.check(db_path=tmp_path / "nope.db")
    assert r["status"] == health.STATUS_FAIL
    assert "db_present" in r["failed"]


def test_health_distinguishes_degraded_from_fail(tmp_path):
    db = tmp_path / "ws.db"
    _mini_ws(db)
    manifest = tmp_path / "m.json"
    manifest.write_text(json.dumps({"source_hash": "deadbeef"}), encoding="utf-8")
    r = health.check(db_path=db, manifest_path=manifest)
    # 清单漂移不算致命：进程与库都正常，但必须降级并把原因说出来
    assert r["status"] == health.STATUS_DEGRADED
    assert "manifest" in r["failed"]
    assert any(c["name"] == "manifest" and c["critical"] is False for c in r["checks"])


def test_health_never_raises_on_broken_input(tmp_path):
    broken = tmp_path / "broken.db"
    broken.write_bytes(b"not a database at all")
    r = health.check(db_path=broken)
    assert r["status"] in (health.STATUS_FAIL, health.STATUS_DEGRADED)
    assert r["checks"]


# --------------------------------------------------------------------------- #
# BC-009：记忆有词法门槛，但没有主体一致性校验
# --------------------------------------------------------------------------- #
def test_memory_recall_lacks_subject_consistency(tmp_path):
    """已知缺口（BC-009）：召回不等于相关。

    共享"银行/营业收入"就足以让"招商银行"的查询命中"交通银行"的条目，
    且结果里没有任何"主体不符"的标记。旧项目正是在这里把别家的数字
    当成了本任务的证据。

    当前不修，用测试钉住行为；修复后本断言应改为
    "主体不符需标注 subject_mismatch 或降级为候选"。
    """
    with memory.MemoryStore(tmp_path / "m.db") as s:
        s.remember("交通银行2024年三季度营业收入 1234 百万元",
                   kind="fact_anchor", task_id="TSK-A")

        hit = s.recall("招商银行营业收入", task_id="TSK-A", k=3)
        assert hit["hits"], "当前行为：主体不符仍会命中"
        assert "交通银行" in hit["hits"][0]["text"]
        assert not any("subject_mismatch" in h for h in hit["hits"])

        # 对照：零共享词元时确实返回空——说明门槛存在，缺的是主体校验
        empty = s.recall("天气怎么样", task_id="TSK-A", k=3)
        assert empty["hits"] == []
