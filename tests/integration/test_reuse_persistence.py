"""Every reuse route must persist the same history. Explicit offline doubles only."""
import json

import pytest

from finrisk import explain, explainprompt
from finrisk.modeladapter import ModelRuntime, StubProvider
from finrisk.modelconfig import for_tests
from finrisk.routing import RouteContext
from finrisk.service import Workspace


def _runtime():
    cfg = for_tests(mode="stub")
    calls = []

    def output(req):
        calls.append(req.request_id)
        text = req.messages[1]["content"]
        payload = json.JSONDecoder().raw_decode(text[text.index("{"):])[0]
        fact = payload["facts"][0]
        item = dict(
            item_id="OFFLINE-REUSE", kind="disclosure_fact",
            phenomenon="该披露记录保留原文定位。", fact_refs=[fact["fact_id"]],
            calc_refs=[], evidence_refs=[fact["evidence_id"]], candidate_refs=[],
            support_extent="仅支持所引披露记录", possible_causes=[], hypotheses=[],
            insufficient=[], cannot_conclude=[], entity_id=fact["entity_id"],
            period=fact["period_start"] + "~" + fact["period_end"],
            unit_code=fact["unit_code"], value_ref=None)
        return json.dumps(dict(
            schema_version=explainprompt.SCHEMA_VERSION,
            task_id=payload["task"]["task_id"], explanation_items=[item],
            global_gaps=[], global_cannot_conclude=[]), ensure_ascii=False)

    return cfg, ModelRuntime(cfg, StubProvider(output, config=cfg)), calls


@pytest.mark.parametrize("declared_routes", [(True, True), (False, False), (True, False)])
def test_reuse_routes_persist_counter_events_and_original_generation(
        ws, task, sample, declared_routes):
    cfg, runtime, calls = _runtime()
    original = explain.generate_draft(ws, task_id=task.task_id, config=cfg, runtime=runtime)
    assert original["status"] == "generated" and original["call"]["test_double"]
    did = original["draft_id"]
    original_stored = explain.load_draft(ws, did)
    for expected_count, declared in enumerate(declared_routes, 1):
        prepared, response = explain.prepare_generate(
            ws, task_id=task.task_id, config=cfg, runtime=runtime,
            route_context=RouteContext(mode="stub", reusable=declared))
        assert prepared is None and response["reused"]
        assert response["draft_id"] == did
        assert response["reuse_count"] == expected_count
        # Reopen the actual workspace: a response-only copy cannot satisfy this.
        with Workspace(ws.db_path) as reopened:
            stored = explain.load_draft(reopened, did)
            assert stored["reuse_count"] == expected_count
            assert stored["reused"] is False
            assert stored["last_reused_at"] == response["last_reused_at"]
            assert sum(e["event"] == "idempotent_reuse" for e in stored["events"]) == expected_count
            assert stored["items"] == original["items"]
            assert stored["call"] == original_stored["call"]
    assert len(calls) == 1, "every cache hit must remain zero dispatch"


def test_declared_reuse_with_changed_prompt_still_fails_closed(ws, task, sample, monkeypatch):
    cfg, runtime, calls = _runtime()
    original = explain.generate_draft(ws, task_id=task.task_id, config=cfg, runtime=runtime)
    monkeypatch.setattr(explainprompt, "SYSTEM_PROMPT", explainprompt.SYSTEM_PROMPT + "\nNew asset.")
    prepared, response = explain.prepare_generate(
        ws, task_id=task.task_id, config=cfg, runtime=runtime,
        route_context=RouteContext(mode="stub", reusable=True))
    assert prepared is None and response["failure"]["status"] == "reuse_declared_but_not_found"
    stored = explain.load_draft(ws, original["draft_id"])
    assert stored.get("reuse_count", 0) == 0
    assert not any(e["event"] == "idempotent_reuse" for e in stored["events"])
    assert len(calls) == 1
