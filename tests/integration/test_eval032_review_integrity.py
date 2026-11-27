"""EVAL-032: offline runtime regressions. Scripted review is not human acceptance."""
from copy import deepcopy
from dataclasses import replace
import json
import subprocess
import sys
import threading

import pytest

from finrisk import explain, explainprompt
from finrisk.errors import AssertionReviewUnavailable
from finrisk.web.server import Workbench, make_server
from test_explain_flow import ready, _generate, _output, _runtime, STUB
from test_web_workbench import Client


def path_of(ws, draft):
    return explain._root(ws) / "drafts" / (draft["draft_id"] + ".json")


def review_body(task, draft):
    view = explain.draft_view(draft)["assertion_review"]
    return dict(task_id=task.task_id, draft_id=draft["draft_id"], decision="accept",
                expect_basis=draft["basis_hash"], expect_assertions=view["binding"],
                assertion_reviews={row["assertion_id"]: {
                    "verdict": "supported", "source_refs": row["primary_refs"]}
                    for row in view["assertions"]})


@pytest.fixture
def bench(ready, tmp_path):
    ws, task, _ = ready
    app = Workbench(db=ws.db_path, out_dir=tmp_path / "reports", samples=(), allow_files=(),
                    requested_mode=None, port=0, sources_dir=None, corpus_manifest=None)
    server = make_server(app)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield ws, task, Client(f"http://127.0.0.1:{app.port}", app.token)
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


@pytest.mark.parametrize("corruption", [
    "missing", "null", "list", "empty", "item_null", "evidence_null", "evidence_row",
    "evidence_id", "candidates_null", "selected_cells", "assertion_type", "prior_type",
    "prior_verdict", "prior_refs",
])
def test_missing_or_damaged_material_fixed_projection_and_http_refusal(bench, corruption):
    ws, task, client = bench
    draft = _generate(ws, task.task_id, _output)
    body = review_body(task, draft)
    iid = draft["items"][0]["item_id"]
    sources = draft["assertion_sources"]
    if corruption == "missing":
        del draft["assertion_sources"]
    elif corruption in ("null", "list", "empty"):
        draft["assertion_sources"] = {"null": None, "list": [], "empty": {}}[corruption]
    elif corruption == "item_null":
        sources[iid] = None
    elif corruption == "evidence_null":
        sources[iid]["evidence"] = None
    elif corruption == "evidence_row":
        sources[iid]["evidence"] = [None]
    elif corruption == "evidence_id":
        sources[iid]["evidence"][0]["evidence_id"] = []
    elif corruption == "candidates_null":
        sources[iid]["candidates"] = None
    elif corruption == "selected_cells":
        sources[iid]["evidence"][0]["selected_cells"] = [None]
    elif corruption == "assertion_type":
        draft["items"][0]["hypotheses"] = [None]
    elif corruption == "prior_type":
        draft["checks"]["semantic_support"] = []
    elif corruption == "prior_verdict":
        draft["checks"]["semantic_support"]["verdicts"] = {"bad": {"verdict": [], "source_refs": []}}
    elif corruption == "prior_refs":
        draft["checks"]["semantic_support"]["verdicts"] = {"bad": {"verdict": "supported", "source_refs": None}}
    explain.save_draft(ws, draft)
    path = path_of(ws, draft)
    before = path.read_bytes()
    basis = explain.compute_basis_hash(ws, task.task_id)
    status, view = client.get(f"/api/explanation?task_id={task.task_id}&draft_id={draft['draft_id']}")
    assert status == 200
    assert view["assertion_review"] is None
    assert view["assertion_review_status"] == "unknown"
    assert view["assertion_review_code"] == "assertion_review_unavailable"
    status, error = client.post("/api/explain/review", {**body, "allow_withheld": True, "allow_partial": True})
    assert status == 400
    assert error == {"error": "assertion_review_unavailable", "message": str(AssertionReviewUnavailable())}
    assert path.read_bytes() == before
    assert explain.compute_basis_hash(ws, task.task_id) == basis
    assert not ws.store.reviews.list_for_task(task.task_id)


def test_valid_http_review_still_requires_complete_supported_assertions(bench):
    ws, task, client = bench
    draft = _generate(ws, task.task_id, _output)
    body = review_body(task, draft)
    path = path_of(ws, draft)
    before = path.read_bytes()
    assert client.post("/api/explain/review", {**body, "assertion_reviews": {}})[0] == 400
    assert path.read_bytes() == before
    status, result = client.post("/api/explain/review", body)
    assert status == 200, result
    assert result["checks"]["semantic_support"]["status"] == "reviewed_supported"
    assert result["checks"]["human_decision"]["test_double"] is True
    assert not ws.store.reviews.list_for_task(task.task_id)


def partial_draft(ws, task):
    def output(inp):
        doc = json.loads(_output(inp))
        bad = deepcopy(doc["explanation_items"][0])
        bad.update(item_id="bad", phenomenon="本期金额999999999百万元")
        doc["explanation_items"].append(bad)
        return json.dumps(doc, ensure_ascii=False)
    return _generate(ws, task.task_id, output)


@pytest.mark.parametrize("flag", [{}, {"allow_withheld": True}, {"allow_partial": "true"}])
def test_partial_requires_distinct_boolean_confirmation(bench, flag):
    ws, task, client = bench
    draft = partial_draft(ws, task)
    assert draft["status"] == "generated" and draft["validation_outcome"] == "partial"
    assert draft["checks"]["numeric"]["status"] == "partial"
    assert draft["checks"]["numeric"]["retained_status"] == "passed"
    assert draft["checks"]["structure"]["status"] == "passed"
    assert draft["checks"]["numeric"]["original_errors"]
    path = path_of(ws, draft)
    before = path.read_bytes()
    assert client.post("/api/explain/review", {**review_body(task, draft), **flag})[0] == 400
    assert path.read_bytes() == before
    status, result = client.post("/api/explain/review", {**review_body(task, draft), "allow_partial": True})
    assert status == 200, result
    assert result["checks"]["human_decision"]["allow_partial"] is True
    assert result["checks"]["human_decision"]["allow_withheld"] is False
    assert [it["item_id"] for it in result["items"]] == ["EI-1"]


def test_partial_confirmation_cli_entry(ready):
    ws, task, _ = ready
    draft = partial_draft(ws, task)
    body = review_body(task, draft)
    command = [sys.executable, "-B", "-m", "finrisk.cli", "explain-review", "--db", str(ws.db_path),
               "--draft", draft["draft_id"], "--decision", "accept", "--expect-basis", draft["basis_hash"],
               "--expect-assertions", body["expect_assertions"], "--assertion-reviews",
               json.dumps(body["assertion_reviews"]), "--json"]
    path = path_of(ws, draft)
    before = path.read_bytes()
    denied = subprocess.run(command + ["--allow-withheld"], capture_output=True, timeout=30)
    assert denied.returncode != 0
    assert path.read_bytes() == before
    accepted = subprocess.run(command + ["--allow-partial"], capture_output=True, timeout=30)
    assert accepted.returncode == 0, accepted.stderr.decode("utf-8", errors="replace")
    assert explain.load_draft(ws, draft["draft_id"])["checks"]["human_decision"]["allow_partial"] is True


@pytest.mark.parametrize("damage", [None, {}, [None], [{"index": True, "reasons": ["bad"]}],
                                    [{"index": 0, "reasons": None}], []])
def test_partial_metadata_damage_cannot_be_waived(ready, damage):
    ws, task, _ = ready
    draft = partial_draft(ws, task)
    body = review_body(task, draft)
    draft["rejected_items"] = damage
    explain.save_draft(ws, draft)
    before = path_of(ws, draft).read_bytes()
    assert explain.draft_view(draft)["partial_metadata_valid"] is False
    with pytest.raises(ValueError):
        explain.record_review(ws, reviewer="script", allow_partial=True, allow_withheld=True,
                              **{k: v for k, v in body.items() if k != "task_id"})
    assert path_of(ws, draft).read_bytes() == before


@pytest.mark.parametrize("erase", ["outcome", "outcome_and_items", "numeric_status"])
def test_partial_state_cannot_be_erased_to_avoid_confirmation(ready, erase):
    ws, task, _ = ready
    draft = partial_draft(ws, task)
    body = review_body(task, draft)
    if erase in ("outcome", "outcome_and_items"):
        draft.pop("validation_outcome")
    if erase == "outcome_and_items":
        draft.pop("rejected_items")
    if erase == "numeric_status":
        draft["checks"]["numeric"]["status"] = "passed"
    explain.save_draft(ws, draft)
    before = path_of(ws, draft).read_bytes()
    with pytest.raises(ValueError, match="隔离记录"):
        explain.record_review(ws, reviewer="script", allow_partial=True,
                              **{k: v for k, v in body.items() if k != "task_id"})
    assert path_of(ws, draft).read_bytes() == before


def test_absent_evidence_context_is_not_run_not_passed(ready):
    ws, task, _ = ready
    inp = explain.build_explanation_input(ws, task.task_id)
    ctx = replace(inp.ctx, evidence_by_ref=None)
    output = _output(inp)
    check = explainprompt.validate_output(output, ctx)
    assert check.checks["evidence_matches_references"] is None
    runtime = _runtime(output)
    prepared, terminal = explain.prepare_generate(ws, task_id=task.task_id, config=STUB, runtime=runtime)
    assert terminal is None
    prepared = replace(prepared, inp=replace(prepared.inp, ctx=ctx))
    result, call = explain.invoke_prepared(prepared)
    draft = explain.complete_generate(ws, prepared, result, call)
    assert draft["checks"]["structure"]["status"] == "not_run"
    assert "evidence_matches_references" in draft["checks"]["structure"]["not_run"]
    before = path_of(ws, draft).read_bytes()
    with pytest.raises(AssertionReviewUnavailable):
        explain.record_review(ws, reviewer="script", draft_id=draft["draft_id"],
                              decision="accept", expect_basis=draft["basis_hash"])
    assert path_of(ws, draft).read_bytes() == before


@pytest.mark.parametrize("mode", ["valid", "unknown", "wrong_value", "wrong_scope"])
def test_legitimate_numeric_input_kept_and_bad_bindings_rejected(ready, sample, mode):
    ws, task, _ = ready
    fact = sample["revenue_ytd_2026"]
    inp = explain.build_explanation_input(ws, task.task_id)
    item = dict(inp.ctx.scope_of(fact.fact_id), fact_refs=[fact.fact_id], calc_refs=[],
                evidence_refs=[fact.evidence_id], value_ref=None,
                phenomenon="本期营业收入为215653百万元")
    if mode == "unknown":
        item["fact_refs"] = ["FCT-unknown"]
    if mode == "wrong_value":
        item["phenomenon"] = "本期营业收入为215654百万元"
    if mode == "wrong_scope":
        item["period"] = "2025-01-01~2025-09-30"
    check = explainprompt.validate_output(_output(inp, item=item), inp.ctx)
    assert check.ok == (mode == "valid"), check.errors
    if mode == "valid":
        assert check.parsed["explanation_items"][0]["phenomenon"] == item["phenomenon"]
        assert not check.withheld_narrative
