"""EVAL-056 检索执行器：把契约接到真实通道后，**每条失败路径都要说清原因**。

这些用例故意用临时索引与临时脚本，而不是仓库里那份开发索引：执行器要能在
"索引没了""脚本崩了""输出不是 JSON"这些情况下如实报错，才敢说它不是在
"总是返回一大串看起来对的结果"。
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

from finrisk.capability.tool_registry import ToolRegistry, build_default_registry
from finrisk.skills.retrieval import (WEB_MAX_COUNT, CorpusIndex, bind_retrieval,
                                      corpus_search, web_search)

# --------------------------------------------------------------------------- #
# 夹具：临时"索引 + 检索脚本"
# --------------------------------------------------------------------------- #
_OK_SCRIPT = '''
import json, sys
query = sys.argv[1]
k = int(sys.argv[sys.argv.index("--top-k") + 1])
rows = [{"chunk_id": "c%d" % i, "source_file": "f.pdf", "document_title": "样例报告",
         "section_title": "第%d页" % (i + 2), "date": "2026-01-01",
         "score": 0.5 - i / 10.0, "text": "片段" * 400}
        for i in range(k)]
print(json.dumps({"query": query, "total_results": k, "results": rows},
                 ensure_ascii=False))
'''

_CRASH_SCRIPT = '''
import sys
print("boom", file=sys.stderr)
sys.exit(3)
'''

_BAD_JSON_SCRIPT = '''
print("这不是 JSON")
'''

_NO_RESULTS_SCRIPT = '''
import json
print(json.dumps({"query": "x", "total_results": 0, "results": []}))
'''


def _index(tmp_path: Path, script_text: str, *, name: str = "s.py") -> CorpusIndex:
    script = tmp_path / name
    script.write_text(script_text, encoding="utf-8")
    index = tmp_path / "chunks.json"
    index.write_text('{"chunks": []}', encoding="utf-8")
    (tmp_path / "chunks.manifest.json").write_text(
        json.dumps({"corpus_id": "tmp", "corpus_version": "9.9", "chunk_count": 1}),
        encoding="utf-8")
    return CorpusIndex(index_path=index, script=script, python=sys.executable)


def test_local_search_returns_hits_and_process_evidence(tmp_path):
    handler = corpus_search(_index(tmp_path, _OK_SCRIPT))
    out = handler({"query": "营业收入", "k": 3})
    assert out["status"] == "ok"
    assert out["dispatched"] is True
    assert out["returncode"] == 0
    assert len(out["hits"]) == 3
    # 过程证据：命令、耗时、索引哈希都在，才能复核"它真的跑过"
    assert out["command"][1].endswith("s.py")
    assert out["elapsed_ms"] >= 0
    assert out["index"]["index_sha256"]
    assert out["cost"] == "none"


def test_local_hits_are_candidates_with_page_and_truncation_flag(tmp_path):
    handler = corpus_search(_index(tmp_path, _OK_SCRIPT))
    hit = handler({"query": "营业收入", "k": 1})["hits"][0]
    assert hit["evidence_status"] == "candidate"
    assert hit["semantic_support"] == "unreviewed"
    # 本地索引能定位到文档与页，但**没有**回溯源 PDF 校验字节身份
    assert hit["identity_checked"] is False
    assert hit["page"] == 2                      # 从「第2页」取，不是拿序号凑
    assert hit["snippet_truncated"] is True
    assert len(hit["snippet"]) == 300
    assert hit["snippet_chars"] > 300


def test_local_search_honours_k_limit(tmp_path):
    handler = corpus_search(_index(tmp_path, _OK_SCRIPT))
    assert len(handler({"query": "x", "k": 2})["hits"]) == 2
    with pytest.raises(ValueError, match="1–20"):
        handler({"query": "x", "k": 21})


def test_missing_index_is_unavailable_not_empty(tmp_path):
    handler = corpus_search(CorpusIndex(index_path=tmp_path / "nope.json",
                                       script=tmp_path / "nope.py"))
    out = handler({"query": "x", "k": 3})
    # 关键区别：没跑起来 ≠ 查了但没有
    assert out["status"] == "unavailable"
    assert out["dispatched"] is False
    assert out["hits"] == []
    assert "不存在" in out["reason"]


def test_script_crash_reports_error_with_stderr(tmp_path):
    out = corpus_search(_index(tmp_path, _CRASH_SCRIPT))({"query": "x", "k": 3})
    assert out["status"] == "error"
    assert out["returncode"] == 3
    assert out["hits"] == []
    assert "boom" in out["reason"]


def test_non_json_output_is_invalid_response(tmp_path):
    out = corpus_search(_index(tmp_path, _BAD_JSON_SCRIPT))({"query": "x", "k": 3})
    assert out["status"] == "invalid_response"
    assert out["hits"] == []
    assert "JSON" in out["reason"]


def test_zero_results_is_empty_not_error(tmp_path):
    out = corpus_search(_index(tmp_path, _NO_RESULTS_SCRIPT))({"query": "x", "k": 3})
    assert out["status"] == "empty"
    assert out["dispatched"] is True
    assert out["hits"] == []


def test_empty_query_rejected_before_dispatch(tmp_path):
    handler = corpus_search(_index(tmp_path, _OK_SCRIPT))
    with pytest.raises(ValueError, match="不能为空"):
        handler({"query": "   ", "k": 3})


# --------------------------------------------------------------------------- #
# 外网通道：状态原样透出，绝不补假结果
# --------------------------------------------------------------------------- #
class FakeClient:
    def __init__(self, result):
        self.result = result
        self.calls = []

    def invoke(self, operation, payload):
        self.calls.append((operation, payload))
        return self.result


def test_web_disabled_passes_status_through_without_hits():
    client = FakeClient({"status": "disabled", "dispatched": False,
                         "message": "联网检索尚未启用；未发起请求"})
    out = web_search(client)({"query": "x", "limit": 3})
    assert out["status"] == "disabled"
    assert out["dispatched"] is False
    assert out["hits"] == []
    assert "未启用" in out["reason"]
    assert out["cost"] == "cost_unobserved"


def test_web_ok_maps_hits_and_keeps_candidate_label():
    data = [{"title": "T", "url": "https://example.com/a", "site_name": "站点",
             "date": "2026-01-01", "snippet": "s" * 400, "summary": "sum",
             "rerank_score": 1.5, "authority": 3, "url_allowed": True}]
    client = FakeClient({"status": "ok", "dispatched": True, "http_status": 200, "data": data})
    out = web_search(client)({"query": "x", "limit": 3})
    assert out["status"] == "ok"
    assert out["http_status"] == 200
    assert len(out["hits"]) == 1
    hit = out["hits"][0]
    assert hit["evidence_status"] == "candidate"
    assert hit["semantic_support"] == "unreviewed"
    assert hit["url_allowed"] is True
    assert len(hit["snippet"]) == 300


def test_web_limit_is_clamped_to_provider_maximum():
    client = FakeClient({"status": "empty", "dispatched": True, "data": []})
    out = web_search(client)({"query": "x", "limit": 20})
    assert out["count"] == WEB_MAX_COUNT
    assert out["limit_clamped"] is True
    assert client.calls[0][1]["count"] == WEB_MAX_COUNT


def test_web_provider_error_has_no_hits():
    client = FakeClient({"status": "provider_error", "dispatched": True, "http_status": 451,
                         "message": "搜索服务拒绝请求；未自动重试"})
    out = web_search(client)({"query": "x", "limit": 3})
    assert out["status"] == "provider_error"
    assert out["http_status"] == 451
    assert out["hits"] == []


# --------------------------------------------------------------------------- #
# 绑定：给不存在的契约挂执行器要报错，重复绑定不能长出重复标签
# --------------------------------------------------------------------------- #
def test_bind_unknown_tool_rejected():
    with pytest.raises(ValueError, match="未登记"):
        ToolRegistry().bind("nope", lambda args: {})


def test_bind_none_handler_rejected():
    reg = build_default_registry()
    with pytest.raises(ValueError, match="可调用"):
        reg.bind("web_search", None)


def test_bind_replaces_contract_tag_and_is_idempotent():
    reg = build_default_registry()
    assert "contract_only" in reg.get("web_search").tags
    reg.bind("web_search", lambda args: {})
    assert "contract_only" not in reg.get("web_search").tags
    reg.bind("web_search", lambda args: {})
    assert reg.get("web_search").tags.count("bound") == 1
    # 参数 schema 与副作用不许被绑定动作改掉
    assert reg.get("web_search").side_effect == "read"
    assert "query" in reg.get("web_search").params["properties"]


def test_bind_retrieval_reports_what_it_skipped(tmp_path):
    reg = build_default_registry()
    report = bind_retrieval(reg, index=_index(tmp_path, _OK_SCRIPT))
    assert report["bound"] == ["corpus_search"]
    assert [s["tool"] for s in report["skipped"]] == ["web_search"]
    assert "未提供外网检索客户端" in report["skipped"][0]["reason"]


def test_unbound_tool_still_rejects_at_invoke():
    from finrisk.capability.tool_registry import ToolCallRejected

    reg = build_default_registry()
    with pytest.raises(ToolCallRejected, match="没有绑定本地执行器"):
        reg.invoke("corpus_search", {"query": "x"})
