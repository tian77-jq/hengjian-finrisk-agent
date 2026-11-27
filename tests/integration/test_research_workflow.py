import base64
from dataclasses import replace
from pathlib import Path
import uuid

import pytest
from finrisk import api, actions, explain, report
from finrisk.errors import InvalidInput
from finrisk.research_actions import create, import_pdf, calculate
from finrisk.service import Workspace

ROOT = Path(__file__).resolve().parents[2]
PDFS = {2025: "4aeaa726e4fd24f041b61f1eed7d303d3eb144c1f53a51d8437164802b0aec95",
        2026: "442abf9f2b92f22a66b645ee40661b6f356dfe5ec82ff227f7f4177ae29c0d1f"}


def request():
    return {"request_id": str(uuid.uuid4()), "current_year": 2026, "base_year": 2025,
            "question": "比较两期累计营业收入并说明口径", "data_asof": "2026-10-31"}


def import_body(ws, tid, year):
    sha = PDFS[year]
    data = (ROOT / "var/sources/files" / sha[:2] / (sha + ".pdf")).read_bytes()
    return {"task_id": tid, "expect_version": ws.store.tasks.version(tid),
            "report_year": year, "pdf_base64": base64.b64encode(data).decode()}


def prepared(ws):
    view = create(ws, request())
    tid = view["task_id"]
    for year in (2025, 2026):
        import_pdf(ws, import_body(ws, tid, year))
    return tid, calculate(ws, {"task_id": tid, "expect_version": ws.store.tasks.version(tid)})


def test_create_idempotency_and_invalid_input_atomic(tmp_path):
    with Workspace(tmp_path / "create.db", requested_mode="drill") as ws:
        body = request()
        first = create(ws, body)
        assert create(ws, body)["replayed"]
        with pytest.raises(InvalidInput):
            create(ws, {**body, "question": "换一个问题"})
        assert ws.store.table_count("task") == 1


def test_real_pdf_workflow_scope_and_review_export(tmp_path):
    with Workspace(tmp_path / "flow.db", requested_mode="drill") as ws:
        tid, computed = prepared(ws)
        assert computed["result"] == "8.0182"
        task = ws.store.tasks.get(tid)
        inp = explain.build_explanation_input(ws, tid)
        assert inp.ctx.fact_ids
        assert all(f["period_start"][:4] in ("2025", "2026") for f in inp.payload["facts"])
        preview = api.export_preview(ws, task, "formal")
        assert len(preview["included"]) == 0
        claim = ws.store.claims.list(tid)[0]
        actions.review_claim(ws, task_id=tid, claim_id=claim.claim_id, decision="accept",
                             expect_version=ws.store.tasks.version(tid), expect_basis=ws.basis_hash(claim),
                             reviewer="automated-drill", note="test only", idem_key=str(uuid.uuid4()))
        preview = api.export_preview(ws, task, "formal")
        assert len(preview["included"]) == 1
        exported = actions.export_report(ws, task_id=tid, kind="formal", out_dir=tmp_path / "out",
                                         preview=report.PreviewBinding(preview["digest"], preview["task_version"], "cli"))
        assert exported["qualification"] == "drill"
        assert "投研资料包" in Path(exported["markdown"]).read_text("utf-8")


def test_context_change_invalidates_preview_and_explanation(tmp_path):
    with Workspace(tmp_path / "stale.db", requested_mode="drill") as ws:
        tid, _ = prepared(ws)
        task = ws.store.tasks.get(tid)
        before = report.plan(ws, task, "draft")
        basis = explain.compute_basis_hash(ws, tid)
        ctx = ws.store.research.latest_context(tid)
        ws.store.research.save_context(replace(ctx, version=2, question="换成口径核对"))
        assert report.plan(ws, task, "draft").digest != before.digest
        assert explain.compute_basis_hash(ws, tid) != basis


def test_model_assertion_review_promotes_only_after_explicit_drill_review(tmp_path):
    import json
    from finrisk import explainprompt
    from finrisk.modeladapter import ModelRuntime, StubProvider
    from finrisk.modelconfig import for_tests
    from finrisk.research_actions import review_explanation
    with Workspace(tmp_path / "model.db", requested_mode="drill") as ws:
        tid, _ = prepared(ws)
        inp = explain.build_explanation_input(ws, tid)
        f = inp.payload["facts"][0]
        item = dict(item_id="disclosure", kind="disclosure_fact", phenomenon="报告披露营业收入。",
                    fact_refs=[f["fact_id"]], calc_refs=[], evidence_refs=[f["evidence_id"]],
                    candidate_refs=[], value_ref=None, support_extent="待逐项核对",
                    possible_causes=[], hypotheses=[], insufficient=[], cannot_conclude=[],
                    **inp.ctx.scope_of(f["fact_id"]))
        raw = json.dumps(dict(schema_version=explainprompt.SCHEMA_VERSION, task_id=tid,
                              explanation_items=[item], global_gaps=[], global_cannot_conclude=[]), ensure_ascii=False)
        cfg = for_tests(mode="stub")
        generated = explain.generate_draft(ws, task_id=tid, config=cfg,
                           runtime=ModelRuntime(cfg, StubProvider(raw, config=cfg, label="research-test")))
        assert generated["status"] == "generated", generated.get("failure")
        view = explain.draft_view(generated)
        assert len(ws.store.claims.list(tid)) == 1  # numeric claim only
        material = view["assertion_review"]
        body = {"task_id": tid, "expect_version": ws.store.tasks.version(tid),
                "draft_id": view["draft_id"], "decision": "accept", "reviewer": "automated-drill",
                "expect_basis": view["basis_hash"], "expect_assertions": material["binding"],
                "assertion_reviews": {a["assertion_id"]: {"verdict": "supported", "source_refs": a["primary_refs"]}
                                      for a in material["assertions"]}}
        rejected = {**body, "assertion_reviews": {}}
        with pytest.raises(ValueError):
            review_explanation(ws, rejected)
        assert len(ws.store.claims.list(tid)) == 1
        review_explanation(ws, body)
        claims = ws.store.claims.list(tid)
        assert len(claims) == 2
        assert ws.store.reviews.list_for_claim(tid, claims[-1].claim_id)[0].source == "test"
