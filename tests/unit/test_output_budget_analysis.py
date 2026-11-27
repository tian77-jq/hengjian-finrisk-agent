"""Character-ratio estimates are not exact output tokens or quality evidence."""
import importlib.util
import json
from pathlib import Path
import pytest

from finrisk import explain
from finrisk.explainprompt import SCHEMA_VERSION

ROOT = Path(__file__).resolve().parents[2]
spec = importlib.util.spec_from_file_location(
    "output_size_analysis", ROOT / "tools/estimate_output_budget.py")
tool = importlib.util.module_from_spec(spec)
spec.loader.exec_module(tool)


def test_invalid_sample_cannot_be_described_as_contract_valid(ws, task, sample):
    ctx = explain.build_explanation_input(ws, task.task_id).ctx
    report = tool.sample_report({"some_fields": []}, ctx, 2.86)
    assert report["contract_valid"] is False
    assert report["validation_errors"]
    assert report["supports_output_budget_conclusion"] is False


def test_analysis_uses_a_copy_and_closes_it_before_windows_cleanup(
        ws, task, monkeypatch):
    copies = []
    def analyze(copied, task_id):
        assert copied.db_path != ws.db_path
        assert copied.store.tasks.get(task_id).task_id == task.task_id
        copies.append(copied.db_path)
        return 0
    monkeypatch.setattr(tool, "analyze", analyze)
    assert tool.main([str(ws.db_path), task.task_id]) == 0
    assert copies and not copies[0].parent.exists()


def test_missing_evidence_database_is_not_silently_created(tmp_path):
    missing = tmp_path / "missing.db"
    with pytest.raises(SystemExit) as result:
        tool.main([str(missing), "TSK-not-present"])
    assert result.value.code == 2
    assert not missing.exists()


def test_valid_short_sample_does_not_prove_output_budget_or_semantic_support(
        ws, task, sample):
    inp = explain.build_explanation_input(ws, task.task_id)
    f = inp.payload["facts"][0]
    s = inp.ctx.fact_scopes[f["fact_id"]]
    body = dict(schema_version=SCHEMA_VERSION, task_id=task.task_id,
        explanation_items=[dict(item_id="TEST-ITEM", kind="evidence_gap",
            phenomenon="还需核对经营成因材料。", fact_refs=[f["fact_id"]],
            calc_refs=[], evidence_refs=[f["evidence_id"]], candidate_refs=[],
            support_extent="仅指向当前披露记录。", possible_causes=[],
            hypotheses=[], insufficient=["缺少成因依据。"], cannot_conclude=[],
            entity_id=s["entity_id"], period=s["period"], unit_code=s["unit_code"],
            value_ref=None)], global_gaps=[], global_cannot_conclude=[])
    report = tool.sample_report(body, inp.ctx, 2.86)
    assert report["contract_valid"] is True
    assert report["pretty_chars"] == len(json.dumps(body, ensure_ascii=False, indent=2))
    assert report["exact_output_tokens"] is None
    assert report["semantic_support"] == "unverified"
    assert report["supports_output_budget_conclusion"] is False
