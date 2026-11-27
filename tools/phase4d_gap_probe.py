"""Phase 4D 缺口的反例复现 / 修复后复验探针。

只写临时目录与 `var/phase4d/`，不改演示数据、共享知识库，也不发起真实网络调用。
派发点用 `FakeRealAdapter`（不联网、`test_double=False`，与 StubProvider 区分），
只统计「实际调用适配器的次数」，即真实外发计数。

输出 `reproduced: true` 表示缺陷仍然存在；修复后全项应为 false。

用法：
    python tools/phase4d_gap_probe.py                  # gap-probe-before.json
    python tools/phase4d_gap_probe.py --out after      # gap-probe-after.json
"""
from __future__ import annotations

import json
import os
import sys
import tempfile
from dataclasses import replace
from datetime import date
from decimal import Decimal
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from finrisk import explain  # noqa: E402
from finrisk.enums import Confirmation, PeriodType, UnitCode  # noqa: E402
from finrisk.modeladapter import (BudgetLedger, ModelRequest,  # noqa: E402
                                  ModelResult, ModelRuntime)
from finrisk.modelconfig import for_tests  # noqa: E402
from finrisk.routing import RouteContext, Strategy  # noqa: E402
from finrisk.service import Workspace  # noqa: E402

RESULT: dict[str, object] = {}


class FakeRealAdapter:
    """不联网的真实派发点替身：`test_double=False`，统计真实外发次数。"""

    is_test_double = False
    label = "fake-real-probe"

    def __init__(self):
        self.invokes = 0
        self.requests: list[ModelRequest] = []

    def invoke(self, req: ModelRequest) -> ModelResult:
        self.invokes += 1
        self.requests.append(req)
        return ModelResult(
            request_id=req.request_id, status="ok", raw_text="{}",
            model_identity="probe/fake-real",
            usage={"prompt_tokens": 1000, "completion_tokens": 50})


def make_ws(root: Path, name: str = "finrisk.db") -> tuple:
    w = Workspace(root / name)
    t = w.new_task(seed="p4d-gap")
    d = w.add_document(t, file_sha256="b" * 64, page_count=2,
                       source_url="https://example.invalid/p4d.pdf",
                       announcement_id="ANN-P4D-1")
    ev = w.add_evidence(t, d, page=1, quote="营业收入 215,653 百万元")
    key = w.fact_key(t, field_code="revenue",
                     period_start=date(2026, 1, 1), period_end=date(2026, 9, 30),
                     period_type=PeriodType.DURATION_YTD, unit_code=UnitCode.CNY_MM)
    rev = w.put_fact(t, key, value=Decimal("215653"), doc=d, evidence=ev,
                     raw_value_str="215,653", raw_text="营业收入 215,653 百万元",
                     confirmation=Confirmation.CONFIRMED_HUMAN)
    return w, t, rev


def real_cfg(**kw):
    os.environ.setdefault("PROBE_FAKE_KEY", "probe-dummy-not-a-secret")
    base = dict(mode="real", provider="deepseek/tokenhub",
                endpoint="https://example.invalid/v1/chat/completions",
                credential_env="PROBE_FAKE_KEY",
                provider_contract_verified=True,
                cost_budget=1.0, max_calls_total=10, max_calls_per_task=10)
    base.update(kw)
    return for_tests(**base)


def gap1_none_role_still_dispatches(root: Path) -> dict:
    """role=NONE（证据返工）+ allowed=True 时，派发路径仍会调用适配器。"""
    w, t, _ = make_ws(root, "g1.db")
    try:
        cfg = real_cfg()
        adapter = FakeRealAdapter()
        rt = ModelRuntime(cfg, adapter)
        # 显式注入证据不合格的路由上下文：路由决定应为 role=NONE / 不调用模型
        ctx = RouteContext(mode="real", provider=cfg.provider,
                           strategy=Strategy.ECONOMY,
                           evidence_ready=False)
        draft = explain.generate_draft(w, task_id=t.task_id, config=cfg,
                                       runtime=rt, request_id="REQ-p4d-g1",
                                       route_context=ctx)
        return {
            "reproduced": adapter.invokes > 0,
            "adapter_invokes": adapter.invokes,
            "draft_status": draft.get("status"),
            "failure_status": (draft.get("failure") or {}).get("status"),
            "route_role": (draft.get("route") or {}).get("role"),
        }
    finally:
        w.close()


def gap2_identity_conflict_dispatches(root: Path) -> dict:
    """配置标签 DeepSeek、实际 model_id 是 hy4：派发前无人拒绝。"""
    w, t, _ = make_ws(root, "g2.db")
    try:
        cfg = real_cfg(model_id="hy4")
        adapter = FakeRealAdapter()
        rt = ModelRuntime(cfg, adapter)
        draft = explain.generate_draft(w, task_id=t.task_id, config=cfg,
                                       runtime=rt, request_id="REQ-p4d-g2")
        return {
            "reproduced": adapter.invokes > 0,
            "adapter_invokes": adapter.invokes,
            "cfg_model_id": cfg.model_id,
            "route_role": (draft.get("route") or {}).get("role"),
            "draft_status": draft.get("status"),
        }
    finally:
        w.close()


def gap3_unobserved_cost_unconstrained(root: Path) -> dict:
    """usage 无费用字段时，金额预算必须照样被消耗，不能无限继续调用。

    场景 A（真实路径）：model_id 有已核实价目 → 按 usage token 保守估计；
    场景 B（价目外配置）：unknown_cost_reserve 保守预占。
    """
    results = {}
    tmp = root / "g3-ledger"
    tmp.mkdir(parents=True, exist_ok=True)

    def run_case(tag: str, cfg_kwargs: dict) -> dict:
        cfg = real_cfg(**cfg_kwargs)
        ledger = BudgetLedger(path=tmp / f"budget-{tag}.json")
        adapter = FakeRealAdapter()
        rt = ModelRuntime(cfg, adapter, budget=ledger)
        statuses = []
        for i in range(5):
            res, _rec = rt.invoke(ModelRequest(
                request_id=f"REQ-p4d-g3-{tag}-{i}",
                messages=({"role": "user", "content": "探针"},),
                max_output_tokens=100, timeout_seconds=5.0,
                payload_hash=f"h{i}", prompt_version="n5-explain-v1",
                schema_version="n5-explain-schema-v1", task_id="T-p4d-g3"))
            statuses.append(res.status)
        snap = ledger.snapshot()
        return {"adapter_invokes": adapter.invokes, "statuses": statuses,
                "spent_by_currency": snap["spent_by_currency"],
                "estimated_spent_by_currency": snap["estimated_spent_by_currency"],
                "cost_unobserved_calls": snap["cost_unobserved_calls"]}

    # A：价目已知；单次估计 0.002 ≥ 预算 0.001 → 第一次预占即被拒
    results["A_price_known_small_budget"] = run_case(
        "a", dict(model_id="deepseek/deepseek-flash",
                  cost_budget=0.001, max_calls_total=5, max_calls_per_task=5))
    # B：价目未知但配置了保守预占 0.5 ≥ 预算 0.001 → 同样第一次即被拒
    results["B_unknown_cost_reserve"] = run_case(
        "b", dict(model_id="", unknown_cost_reserve=0.5,
                  cost_budget=0.001, max_calls_total=5, max_calls_per_task=5))
    a = results["A_price_known_small_budget"]
    b = results["B_unknown_cost_reserve"]
    # 修复判据：不允许「无界继续」。允许至多 1 次外发（预估计 ≤ 预算、实际
    # 用量超估计的固有超支），但对账必须把费用入账并随后硬停；任何
    # 「外发 ≥ 2 次而金额预算从未被消耗」都判复现。
    def unconstrained(case: dict) -> bool:
        invokes = case["adapter_invokes"]
        consumed = sum(case["spent_by_currency"].values()) + \
            sum(case["estimated_spent_by_currency"].values())
        return invokes >= 2 or (invokes >= 1 and consumed <= 0)
    reproduced = unconstrained(a) or unconstrained(b)
    return {
        "reproduced": reproduced,
        "note": "金额预算必须进入执行点：预占含本次保守估计；实际用量超估计时"
                "允许至多 1 次外发，对账入账后硬停；不退额度无限重发",
        **results,
    }


def main() -> int:
    with tempfile.TemporaryDirectory(prefix="p4d-probe-") as td:
        root = Path(td)
        RESULT["gap1_none_role_still_dispatches"] = gap1_none_role_still_dispatches(root)
        RESULT["gap2_identity_conflict_dispatches"] = gap2_identity_conflict_dispatches(root)
        RESULT["gap3_unobserved_cost_unconstrained"] = gap3_unobserved_cost_unconstrained(root)
    out_dir = ROOT / "var" / "phase4d"
    out_dir.mkdir(parents=True, exist_ok=True)
    tag = "after" if ("--out" in sys.argv and "after" in sys.argv) else "before"
    for path, payload in ((out_dir / f"gap-probe-{tag}.json", RESULT),
                          (out_dir / f"gap-probe-{tag}.txt", None)):
        if payload is None:
            path.write_text(json.dumps(RESULT, ensure_ascii=False, indent=2),
                            encoding="utf-8")
        else:
            path.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n",
                            encoding="utf-8")
    print(json.dumps(RESULT, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
