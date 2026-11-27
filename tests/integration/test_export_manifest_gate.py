"""导出路径构建清单漂移门禁的常驻回归（CLI 与页面共用业务入口）。

对应《Agent开发经》项目过失第 4 组「候选修复未在真实入口生效」与
R15 / R17 / R24：`verify_manifest()` 早就是责任层纯函数，但只有显式
`manifest --check` 会调用它；本轮把它接到 `actions.export_report` 与
`actions.commit_snapshot` 的**落盘前**，并用真实导出路径做正反例。

借鉴的开源思路（仅契约，标准库实现）：
- in-toto / Sigstore 发布前验证：verification failure stops publication；
- xgauntlet 两层边界：本地验证报告与权威证明分开，任何 digest 漂移
  fail closed；本地轻量、离线、零依赖，不冒充 CI 签名证明；
- preloop / wrangle：workflow 在发布前核对 manifest 与 staged payload，
  失败即停止，不把「上次跑过测试」当本次身份证据。

诚实边界：这是**本地发布前漂移门禁**，不是 CI/打包流水线，也不是签名
证明；仓库仍无 CI 入口，不据此写成「发布已自动阻断漂移」或「已接 CI」。
"""
from __future__ import annotations

import base64
import json
import uuid
from pathlib import Path

import pytest

from finrisk import actions, api, report
from finrisk.build import ROOT as BUILD_ROOT, write_manifest
from finrisk.errors import ExportConflict
from finrisk.research_actions import calculate, create, import_pdf
from finrisk.service import Workspace

ROOT = Path(__file__).resolve().parents[2]
PDFS = {
    2025: "4aeaa726e4fd24f041b61f1eed7d303d3eb144c1f53a51d8437164802b0aec95",
    2026: "442abf9f2b92f22a66b645ee40661b6f356dfe5ec82ff227f7f4177ae29c0d1f",
}


def _request() -> dict:
    return {"request_id": str(uuid.uuid4()), "current_year": 2026,
            "base_year": 2025, "question": "比较两期累计营业收入并说明口径",
            "data_asof": "2026-10-31"}


def _import_body(ws, tid: str, year: int) -> dict:
    sha = PDFS[year]
    data = (ROOT / "var" / "sources" / "files" / sha[:2] / (sha + ".pdf")).read_bytes()
    return {"task_id": tid, "expect_version": ws.store.tasks.version(tid),
            "report_year": year, "pdf_base64": base64.b64encode(data).decode()}


def _exportable(ws) -> str:
    """真实两份公开季报 → 导入 → 计算 → 接受一条断言，构成可导出任务。"""
    tid = create(ws, _request())["task_id"]
    for year in (2025, 2026):
        import_pdf(ws, _import_body(ws, tid, year))
    calculate(ws, {"task_id": tid,
                   "expect_version": ws.store.tasks.version(tid)})
    claim = ws.store.claims.list(tid)[0]
    actions.review_claim(
        ws, task_id=tid, claim_id=claim.claim_id, decision="accept",
        expect_version=ws.store.tasks.version(tid),
        expect_basis=ws.basis_hash(claim), reviewer="automated-drill",
        note="test only", idem_key=str(uuid.uuid4()))
    return tid


def _preview(ws, tid: str):
    p = api.export_preview(ws, ws.store.tasks.get(tid), "formal")
    return report.PreviewBinding(p["digest"], p["task_version"], "cli")


def test_export_gate_accepts_matching_manifest(tmp_path):
    """正例：清单与当前源码树一致 → 放行，并把身份记录写进回执。"""
    with Workspace(tmp_path / "gate.db", requested_mode="drill") as ws:
        tid = _exportable(ws)
        good = tmp_path / "good.json"
        write_manifest(good)
        out = tmp_path / "out-good"
        payload = actions.export_report(
            ws, task_id=tid, kind="formal", out_dir=out,
            preview=_preview(ws, tid), manifest_path=good)
        identity = payload["manifest_identity"]
        assert identity["ok"] is True
        assert identity["reason"] == "ok"
        assert identity["source_hash"] == identity["recorded_source_hash"]
        assert Path(identity["path"]) == good
        assert Path(payload["markdown"]).is_file(), "正式产物必须落盘"


@pytest.mark.parametrize("tamper", [
    "source_hash", "real_call_verified", "missing",
])
def test_export_gate_blocks_drift_before_writing(tmp_path, tamper):
    """反例：三类漂移/缺失一律拒绝，且**不产生任何导出产物**。"""
    with Workspace(tmp_path / f"{tamper}.db", requested_mode="drill") as ws:
        tid = _exportable(ws)
        good = tmp_path / "good.json"
        write_manifest(good)
        target = tmp_path / f"{tamper}.json"
        if tamper != "missing":
            data = json.loads(good.read_text(encoding="utf-8"))
            if tamper == "source_hash":
                data["source_hash"] = "0" * 64
            elif tamper == "real_call_verified":
                data["real_call_verified"] = True
            target.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
        out = tmp_path / f"out-{tamper}"
        with pytest.raises(ExportConflict) as caught:
            actions.export_report(
                ws, task_id=tid, kind="formal", out_dir=out,
                preview=_preview(ws, tid), manifest_path=target)
        assert "构建清单漂移" in str(caught.value)
        assert not out.exists() or not any(out.iterdir())


def test_commit_snapshot_uses_the_same_gate(tmp_path):
    """第二条落盘路径不得绕过门禁（避免只堵住 export_report）。"""
    with Workspace(tmp_path / "commit.db", requested_mode="drill") as ws:
        tid = _exportable(ws)
        good = tmp_path / "good.json"
        write_manifest(good)
        out = tmp_path / "out-commit"
        payload = actions.export_report(
            ws, task_id=tid, kind="formal", out_dir=out,
            preview=_preview(ws, tid), manifest_path=good)
        assert payload["manifest_identity"]["ok"] is True
        with pytest.raises(ExportConflict) as caught:
            actions.commit_snapshot(
                ws, task_id=tid, snapshot_id=payload["snapshot_id"],
                out_dir=tmp_path / "out-commit-2",
                manifest_path=tmp_path / "absent.json")
        # 必须绑定到「清单漂移」原因：若只是其它导出冲突，禁用门禁后
        # 这条用例仍会假通过，反证就检不出「第二条落盘路径绕过了门禁」。
        assert "构建清单漂移" in str(caught.value)
        assert "manifest_missing" in str(caught.value)


def test_default_gate_targets_product_manifest():
    """生产调用方不传路径时，固定核对产品清单，且要求它当前不漂移。"""
    identity = actions._manifest_gate("SNAP-DEFAULT")
    assert Path(identity["path"]) == BUILD_ROOT / "build_manifest.json"
    assert identity["ok"] is True
    assert identity["reason"] == "ok"
