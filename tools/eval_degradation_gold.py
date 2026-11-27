"""降级策略基准运行器（TEST-CRAFT-v1 的 L3）：跑 `tests/fixtures/degradation_gold_v1.jsonl`。

判定的是**代码裁定**是否符合设计（哪一档降级、降级几次、工具次数是否守住），
不是模型好坏——这里全部是 test double，模型行为由脚本给定。

用法：
    python tools/eval_degradation_gold.py            # 跑全部
    python tools/eval_degradation_gold.py --verbose  # 打印每案裁定
    python tools/eval_degradation_gold.py --json     # 机器读
退出码：0 = 每条 case 都符合；1 = 有 case 不符。
"""
from __future__ import annotations

import argparse
import json
import sys
import tempfile
import uuid
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

FIXTURE = ROOT / "tests" / "fixtures" / "degradation_gold_v1.jsonl"
CONTRACT = "degradation-gold-v1"


def load(path: Path) -> list[dict]:
    cases: list[dict] = []
    for line in Path(path).read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if line:
            cases.append(json.loads(line))
    return cases


def _result(req, spec: dict):
    from finrisk.modeladapter import ModelResult

    kind = spec.get("kind", "ok")
    if kind == "ok":
        body = {k: spec.get(k) for k in ("reply", "title", "skill", "make_document",
                                         "requested_fact_ids", "product_json",
                                         "investor_json")}
        body.setdefault("title", "核对")
        body.setdefault("skill", "none")
        body.setdefault("make_document", False)
        body.setdefault("requested_fact_ids", [])
        body.setdefault("product_json", "{}")
        body.setdefault("investor_json", "{}")
        return ModelResult(req.request_id, "ok", raw_text=json.dumps(body, ensure_ascii=False),
                           test_double=True)
    if kind == "empty":
        return ModelResult(req.request_id, "invalid_format",
                           error="JSON 模式返回空白 content", http_status=200,
                           empty_content=True, test_double=True)
    if kind == "timeout":
        return ModelResult(req.request_id, "timeout", error="provider 调用超时",
                           test_double=True)
    raise ValueError(f"未知脚本行为：{kind}")


def run_case(case: dict, *, verbose: bool = False) -> dict:
    """Drive one scripted conversation through the real ChatService."""
    from finrisk import modeladapter, routing
    from finrisk.modelconfig import ModelConfig
    from finrisk.web.chat_service import ChatService
    from finrisk.web.server import Workbench

    cfg = ModelConfig(mode="stub", provider="deepseek/direct",
                      model_id="deepseek-flash", role="deepseek")
    queue = list(case["behaviors"])
    seen: list[dict] = []

    class Runtime:
        def __init__(self, *args, **kwargs):
            pass

        def invoke(self, req):
            spec = queue.pop(0) if queue else {"kind": "ok", "reply": "（脚本已用尽）"}
            result = _result(req, spec)
            seen.append({"kind": spec.get("kind"), "status": result.status,
                         "messages": len(req.messages),
                         "timeout_seconds": req.timeout_seconds})
            return result, SimpleNamespace(as_dict=lambda: {
                "status": result.status, "test_double": True,
                "empty_content": result.empty_content})

    originals = (routing.load_role_config, routing.decide_route,
                 routing.resolve_dispatch_config, modeladapter.build_adapter,
                 modeladapter.ModelRuntime)
    tmp = Path(tempfile.mkdtemp(prefix="fr-deg-"))
    problems: list[str] = []
    audit: dict = {}
    status = None
    try:
        routing.load_role_config = lambda *a, **kw: cfg
        routing.decide_route = lambda *a, **kw: SimpleNamespace(
            blocks_real_call=False, role=routing.ModelRole.DEEPSEEK)
        routing.resolve_dispatch_config = lambda *a: (cfg, ())
        modeladapter.build_adapter = lambda *a: object()
        modeladapter.ModelRuntime = Runtime

        app = Workbench(db=tmp / "bench.db", out_dir=tmp / "out",
                        requested_mode="normal", port=0)
        service = ChatService(app)
        cid = service.new()["conversation"]["id"]
        try:
            for index, utterance in enumerate(case["utterances"]):
                result = service.send(cid, utterance, str(uuid.uuid4()), "wealth_edu")
            last = result["messages"][-1]
            status = last.get("status")
            audit = json.loads(last.get("receipt") or "{}")
        except Exception as exc:  # noqa: BLE001 - 任何异常都要如实成为该案裁定
            status = f"exception:{type(exc).__name__}:{str(exc)[:80]}"
    finally:
        (routing.load_role_config, routing.decide_route, routing.resolve_dispatch_config,
         modeladapter.build_adapter, modeladapter.ModelRuntime) = originals

    calls = audit.get("calls") or {}
    # 降级回执有两种位置：规划/回答阶段直接在 calls.degradation，
    # 工具回答阶段在 calls["tool_N"].degradation。两处都要取。
    degradations = [calls["degradation"]] if isinstance(calls.get("degradation"), dict) else []
    degradations += [v["degradation"] for v in calls.values()
                     if isinstance(v, dict) and isinstance(v.get("degradation"), dict)]
    last_deg = degradations[-1] if degradations else {}
    attempts = last_deg.get("attempts") or []
    got = {
        "status": status,
        "tier": last_deg.get("tier", "full"),
        "applied": bool(last_deg.get("applied", False)),
        "retried_on_empty": bool(last_deg.get("retried_on_empty", False)),
        "retried_on_timeout": bool(last_deg.get("retried_on_timeout", False)),
        # 未降级时回执不写 attempts（只记一次尝试）；判据按“成功即 1 次”折算，
        # 并在 --json 里保留原始 attempts 便于核对，不当成模型统计。
        "attempts": len(attempts) if attempts else (1 if status == "ok" else 0),
        "timed_out_first": bool(attempts[0].get("timed_out")) if attempts else False,
        "timeouts_decreasing": (
            len(attempts) > 1
            and float(attempts[0].get("timeout_seconds") or 0)
            > float(attempts[-1].get("timeout_seconds") or 0)),
        "tool_calls_used": audit.get("tool_calls_used") or 0,
        "tool_limit_reached": bool(audit.get("tool_limit_reached")),
        "duplicate_tool_request": bool(audit.get("duplicate_tool_request")),
    }

    # 子集语义：只比对 case 里写出来的键，没写的不约束。
    for key, want in (case.get("expect") or {}).items():
        if key not in got:
            problems.append(f"未知判定键 {key}")
        elif got[key] != want:
            problems.append(f"{key} 期望 {want!r}，实际 {got[key]!r}")
    if verbose:
        print(f"  {case['case_id']} {case.get('category')}: {got}")
    return {"case_id": case["case_id"], "ok": not problems, "problems": problems, "got": got}


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--verbose", action="store_true")
    ap.add_argument("--json", action="store_true")
    args = ap.parse_args(argv)

    cases = load(FIXTURE)
    rows = [run_case(c, verbose=args.verbose) for c in cases]
    failed = [r for r in rows if not r["ok"]]
    if args.json:
        print(json.dumps({"contract": CONTRACT, "cases": len(cases),
                          "passed": len(rows) - len(failed), "failed": failed},
                         ensure_ascii=False, indent=1))
    else:
        print(f"{CONTRACT}：{len(rows) - len(failed)}/{len(cases)} 通过")
        for row in rows:
            print(f"  [{'ok' if row['ok'] else 'NO'}] {row['case_id']} —— "
                  + ("; ".join(row["problems"]) if row["problems"] else "符合设计"))
    if failed:
        return 1
    out = ROOT / "var" / "eval068" / "degradation-bench.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps({"contract": CONTRACT, "cases": len(cases),
                               "passed": len(rows), "rows": rows},
                              ensure_ascii=False, indent=1), encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
