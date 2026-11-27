"""Phase 4A §六：真实产品入口验证探针（不是测试替身、不是验收报告）。

做两件事：
1. 在指定输出目录建一个演练工作区，写入真实 fixture 事实 + 确定性计算 + 结论；
2. 用同一份后端启动本地 T6 工作台，通过 HTTP 实际调用
   `/api/explanations` `/api/explain/generate` `/api/explanation`，
   把原始响应落盘，验证「CLI 与页面共用业务路径」且失败状态如实显示。

真实模型调用条件未满足时，本探针只会拿到 failed / disabled / unavailable，
不会伪造一次模型调用。
"""
from __future__ import annotations

import argparse
import json
import threading
import urllib.request
from datetime import date
from decimal import Decimal
from pathlib import Path

from finrisk.build import ROOT
from finrisk.domain import ClaimRef
from finrisk.enums import (Adjustment, Basis, ClaimType, Confirmation, PeriodType,
                           RefKind, SupportStatus, UnitCode)
from finrisk.service import FactRef, Workspace
from finrisk.web.server import Workbench, make_server

FIXTURE = ROOT / "tests" / "fixtures" / "sample_601328_2026q3.json"


def build_db(db: Path) -> str:
    data = json.loads(FIXTURE.read_text(encoding="utf-8"))
    db.parent.mkdir(parents=True, exist_ok=True)
    if db.exists():
        db.unlink()                      # 仅本探针自建的库，非用户文件
    ws = Workspace(db, requested_mode="drill")
    try:
        task = ws.new_task(seed="phase4a-entry-probe")
        doc = ws.add_document(
            task, file_sha256=data["source"]["file_sha256"],
            page_count=data["source"]["page_count"],
            source_url=data["source"]["url"],
            announcement_id=data["source"]["announcement_id"])
        facts = {}
        for f in data["facts"]:
            ev = ws.add_evidence(task, doc, page=f["page"], quote=f["quote"],
                                 section_title=f["label"],
                                 locator_hint=f["column_label"])
            key = ws.fact_key(
                task, field_code=f["field_code"],
                period_start=date.fromisoformat(f["period_start"]),
                period_end=date.fromisoformat(f["period_end"]),
                period_type=PeriodType(f["period_type"]),
                unit_code=UnitCode(f["unit_code"]), basis=Basis(f["basis"]),
                adjustment=Adjustment.NOT_APPLICABLE)
            facts[f["id"]] = ws.put_fact(
                task, key, value=Decimal(f["value"]), doc=doc, evidence=ev,
                column_label=f["column_label"], raw_value_str=f["raw_value_str"],
                raw_text=f["quote"], confirmation=Confirmation.CONFIRMED_HUMAN)
        c1 = ws.run_calc(task, "SPEC-001", {
            "ocf": FactRef.of(facts["ocf_ytd_2026"]),
            "profit": FactRef.of(facts["profit_ytd_2026"])})
        c3 = ws.run_calc(task, "SPEC-003", {
            "end": FactRef.of(facts["assets_end_2026"]),
            "begin": FactRef.of(facts["assets_begin_2026"])})
        ws.add_claim(
            task, text="经营现金流为净利润的倍数、资产总额较年初增长由确定性计算给出",
            claim_type=ClaimType.NUMERIC,
            refs=(ClaimRef(kind=RefKind.CALC, ref_id=c1.calc_id),
                  ClaimRef(kind=RefKind.CALC, ref_id=c3.calc_id)),
            support=SupportStatus.SUPPORTED)
        return task.task_id
    finally:
        ws.close()


def http_check(db: Path, task_id: str, out: Path) -> dict:
    app = Workbench(db=db, out_dir=out / "reports", port=0)
    httpd = make_server(app)
    port = httpd.server_address[1]
    base = f"http://127.0.0.1:{port}"
    th = threading.Thread(target=httpd.serve_forever, daemon=True)
    th.start()
    responses: dict[str, object] = {}
    try:
        def get(path: str):
            req = urllib.request.Request(base + path, headers={"Accept": "application/json",
                                                               "X-Finrisk-Token": app.token})
            with urllib.request.urlopen(req, timeout=15) as r:
                return r.status, json.loads(r.read().decode("utf-8"))

        def post(path: str, body: dict):
            req = urllib.request.Request(
                base + path, data=json.dumps(body).encode("utf-8"),
                headers={"Content-Type": "application/json",
                         "X-Finrisk-Token": app.token,
                         "Accept": "application/json"}, method="POST")
            with urllib.request.urlopen(req, timeout=30) as r:
                return r.status, json.loads(r.read().decode("utf-8"))

        for name, call in (
            ("bootstrap", lambda: get("/api/bootstrap")),
            ("explanations_before", lambda: get(
                f"/api/explanations?task_id={task_id}")),
            ("explain_generate", lambda: post(
                "/api/explain/generate", {"task_id": task_id,
                                          "focus": ["revenue"]})),
            ("explanations_after", lambda: get(
                f"/api/explanations?task_id={task_id}")),
        ):
            status, payload = call()
            responses[name] = {"http_status": status, "payload": payload}

        after = responses["explanations_after"]["payload"]
        if isinstance(after, list) and after:
            did = after[-1]["draft_id"]
            status, payload = get(f"/api/explanation?draft_id={did}"
                                  f"&task_id={task_id}")
            responses["explanation_view"] = {"http_status": status,
                                             "payload": payload}
        else:
            responses["explanation_view"] = {"error": "生成后无草稿可查看"}
    finally:
        httpd.shutdown()
        httpd.server_close()
        th.join(timeout=5)
    return responses


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", required=True, help="本轮 probe 专用输出目录")
    ap.add_argument("--http", action="store_true", help="同时启动本地服务并跑 HTTP 入口")
    args = ap.parse_args()
    out = Path(args.out).resolve()
    out.mkdir(parents=True, exist_ok=True)
    db = out / "finrisk.db"
    task_id = build_db(db)
    summary = {"db": str(db), "task_id": task_id,
               "workspace_mode": "drill",
               "note": "演练工作区；产物不构成真实人工验收"}
    if args.http:
        responses = http_check(db, task_id, out)
        (out / "http-responses.json").write_text(
            json.dumps(responses, ensure_ascii=False, indent=2), encoding="utf-8")
        summary["http"] = {
            k: {"http_status": v.get("http_status"),
                "status": (v.get("payload") or {}).get("status")
                if isinstance(v.get("payload"), dict) else None}
            for k, v in responses.items()}
        gen = responses.get("explain_generate", {}).get("payload", {})
        summary["generate_display_kind"] = gen.get("display_kind")
        summary["generate_failure"] = gen.get("failure")
        summary["generate_gaps"] = gen.get("gaps")
    (out / "probe-summary.json").write_text(
        json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
