"""EVAL-056 取证信封：两条通道分开报状态，等级不许被抬高。

这里守的是"合并"最容易犯的错：把两条通道揉成一个结果数，于是"本地没跑到、
网页跑到了"看起来像"检索成功"。
"""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

from finrisk.evidence import NOTE, build_registry, gather, merge_sources
from finrisk.skills.retrieval import CorpusIndex

_OK_SCRIPT = '''
import json, sys
query = sys.argv[1]
print(json.dumps({"query": query, "total_results": 1, "results": [
    {"chunk_id": "c0", "source_file": "f.pdf", "document_title": "样例报告",
     "section_title": "第9页", "date": "2026-01-01", "score": 0.42, "text": "片段"}]},
    ensure_ascii=False))
'''

_EMPTY_SCRIPT = '''
import json
print(json.dumps({"query": "x", "total_results": 0, "results": []}))
'''


def _index(tmp_path: Path, script_text: str = _OK_SCRIPT) -> CorpusIndex:
    script = tmp_path / "s.py"
    script.write_text(script_text, encoding="utf-8")
    index = tmp_path / "chunks.json"
    index.write_text("{}", encoding="utf-8")
    return CorpusIndex(index_path=index, script=script, python=sys.executable)


class FakeClient:
    def __init__(self, result):
        self.result = result
        self.calls = 0

    def invoke(self, operation, payload):
        self.calls += 1
        return self.result


def test_default_does_not_touch_network(tmp_path):
    client = FakeClient({"status": "ok", "dispatched": True, "data": []})
    reg, _ = build_registry(index=_index(tmp_path), client=client)
    bundle = gather(reg, "营业收入", limit=3)
    assert [s.name for s in bundle.sources] == ["local"]
    # 默认不出网：外发必须是显式动作
    assert client.calls == 0


def test_bundle_keeps_two_sources_separate(tmp_path):
    client = FakeClient({"status": "provider_error", "dispatched": True, "http_status": 429,
                         "message": "搜索服务拒绝请求；未自动重试",
                         "data": []})
    reg, _ = build_registry(index=_index(tmp_path), client=client)
    bundle = gather(reg, "营业收入", limit=3, include_web=True)
    assert bundle.status == "ok"                      # 本地有结果，整体就是有结果
    local, web = bundle.sources
    assert (local.name, local.status) == ("local", "ok")
    assert (web.name, web.status) == ("web", "provider_error")
    # 但外网通道自己的失败必须能单独看见，且不被本地成功掩盖
    assert web.hits == ()
    assert "未自动重试" in web.reason


def test_all_sources_empty_is_empty_not_ok(tmp_path):
    reg, _ = build_registry(index=_index(tmp_path, _EMPTY_SCRIPT))
    assert gather(reg, "x").status == "empty"


def test_unavailable_local_makes_bundle_unavailable(tmp_path):
    reg, _ = build_registry(index=CorpusIndex(index_path=tmp_path / "nope.json",
                                              script=tmp_path / "nope.py"))
    bundle = gather(reg, "x")
    assert bundle.status == "unavailable"
    assert bundle.sources[0].status == "unavailable"
    assert bundle.sources[0].dispatched is False


def test_unbound_contract_is_reported_as_contract_only():
    reg, _ = build_registry()                       # 两条通道都不绑定
    bundle = gather(reg, "x", include_web=True)
    assert bundle.status == "unavailable"
    statuses = {s.name: s.status for s in bundle.sources}
    # "只登记了契约"必须与"执行时出错"区分开
    assert statuses == {"local": "contract_only", "web": "contract_only"}
    assert all("没有绑定本地执行器" in s.reason for s in bundle.sources)


def test_bundle_never_upgrades_evidence_level(tmp_path):
    reg, _ = build_registry(index=_index(tmp_path))
    payload = gather(reg, "营业收入").as_dict()
    assert payload["evidence_status"] == "candidate"
    assert payload["semantic_support"] == "unreviewed"
    for source in payload["sources"]:
        for hit in source["hits"]:
            assert hit["evidence_status"] == "candidate"
            assert hit["semantic_support"] == "unreviewed"


def test_note_is_fixed_text_not_caller_supplied(tmp_path):
    reg, _ = build_registry(index=_index(tmp_path))
    assert gather(reg, "x").as_dict()["note"] == NOTE
    # 说明文字里必须同时出现"未复核"与"候选"，不许只说好话
    assert "候选" in NOTE and "未复核" in NOTE


def test_invalid_query_and_limit_rejected(tmp_path):
    reg, _ = build_registry(index=_index(tmp_path))
    with pytest.raises(ValueError, match="不能为空"):
        gather(reg, "   ")
    with pytest.raises(ValueError, match="1–20"):
        gather(reg, "x", limit=0)


def test_need_at_least_one_channel(tmp_path):
    reg, _ = build_registry(index=_index(tmp_path))
    with pytest.raises(ValueError, match="至少"):
        gather(reg, "x", include_local=False)


def test_merge_sources_labels_every_hit(tmp_path):
    client = FakeClient({"status": "ok", "dispatched": True, "data": [
        {"title": "T", "url": "https://e.com/a", "snippet": "s", "url_allowed": True}]})
    reg, _ = build_registry(index=_index(tmp_path), client=client)
    flat = merge_sources(gather(reg, "x", include_web=True).sources)
    assert {row["source_label"] for row in flat} == {"本地知识库", "公开网页"}
    assert all(row["source"] in ("local", "web") for row in flat)


def test_build_registry_default_has_no_web_channel():
    reg, binding = build_registry()
    assert binding["bound"] == []
    assert {s["tool"] for s in binding["skipped"]} == {"corpus_search", "web_search"}
