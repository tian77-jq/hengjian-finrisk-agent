"""EVAL-067：Jev 真实多问题决策实测（打通地域出口后的端到端验证）。

目的：不是再 ping 一次端点，而是用**产品现成的 JevStateProvider**发一个
财报域 state + Choice/Noul/Score 三类问题，验证：
  1. 真实外发成立（test_double=false、http 200、模型身份自报）；
  2. 答案按 question_id 关联、类型合法、值在协议范围内；
  3. 不做任何重试碰运气——单次请求，失败如实记。

凭据从 Windows Credential Manager（FinancialAgent/Jev）读取，**不回显、不落盘**；
出口走 FINRISK_ROLE_JEV_PROXY（本机 FlClash 127.0.0.1:7890，台北出口）。
原始响应写入 var/eval067/jev-live-decision.json（不含凭据）。
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import sys
import time
import uuid
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from finrisk.modeladapter import ModelRequest, ModelRuntime, build_adapter
from finrisk.routing import (ModelRole, Purpose, RouteContext, decide_route,
                            load_policy, load_role_config, resolve_dispatch_config)

STATE = {
    "utterance": "帮我看看交通银行2024年年报里净利润有没有异常，和上年同期对得上吗？",
    "locale": "zh-CN",
}
QUESTIONS = {
    "task_kind": {
        "type": "choice",
        "instructions": "这句话表达的是哪一类业务请求？",
        "criteria": {
            "risk_review": "财报风险核验：查数、比对、口径核对",
            "invest_research": "投研资料核对与两期比较",
            "wealth_edu": "理财产品/投资者教育",
            "other": "以上都不是",
        },
    },
    "needs_clarification": {
        "type": "noul",
        "instructions": "这句话是否缺少完成任务所需的关键信息（如具体文件名或主体）而必须先追问？",
    },
    "risk_focus": {
        "type": "score",
        "instructions": "用户关注点的风险敏感度有多高（越高越需要对口径与证据严格核验）？",
        "criteria": ["低：一般了解", "中：关注数字准确性", "高：涉及异常与对账，必须严格核验"],
    },
}


def build_config():
    """用产品真实的配置加载器构造 Jev 配置（与 model-probe 同一条路径）。

    不自己 new ModelConfig——那样会漏掉 cost_policy=observe 等责任层默认，
    导致 preflight 误判。真实调用必须走产品加载器。
    """
    return load_role_config(ModelRole.JEV)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry", action="store_true", help="只打印请求形状，不外发")
    ap.add_argument("--live", action="store_true", help="显式允许一次真实诊断；仍需服务端门禁放行")
    ap.add_argument("--db", default="var/eval067/diagnostic.db")
    ap.add_argument("--out", default=f"var/eval067/jev-live-decision-{uuid.uuid4().hex[:12]}.json")
    args = ap.parse_args()

    cfg = build_config()
    payload = {
        "contract": "jev-live-decision-v1",
        "eval": "EVAL-067",
        "model": f"{cfg.provider}/{cfg.model_id}",
        "state": STATE,
        "questions": QUESTIONS,
        "egress": "configured_proxy" if os.environ.get("FINRISK_ROLE_JEV_PROXY") else "direct",
        "credential_source": cfg.credential_source,
    }
    if args.dry:
        payload["verdict"] = "dry_request_shape_only"
        print(json.dumps(payload, ensure_ascii=False, indent=2))
        return 0
    if not args.live:
        print(json.dumps({"verdict": "readonly", "dispatch_attempts": 0,
                          "note": "真实诊断需显式 --live；本次未外发"}, ensure_ascii=False))
        return 0

    if not cfg.is_real or cfg.preflight():
        payload.update(verdict="preflight_blocked", preflight=cfg.preflight(),
                       note="配置未就绪，未外发")
        print(json.dumps(payload, ensure_ascii=False, indent=2))
        return 2

    # 用产品适配器工厂：它会读 FINRISK_ROLE_JEV_PROXY 注入代理 opener，
    # 直接 new JevStateProvider 会漏掉代理而走默认出口（中国大陆→451）。
    policy = load_policy()
    route = decide_route(RouteContext(mode=cfg.mode, provider=cfg.provider,
        strategy=policy.strategy, purpose=Purpose.LIVE_EVALUATION,
        requested_role=ModelRole.JEV, live_budget_confirmed=policy.live_eval_enabled,
        task_id="EVAL067-PROTOCOL"), policy)
    if route.blocks_real_call:
        print(json.dumps({"verdict": "policy_blocked", "dispatch_attempts": 0,
                          "reason": route.reason}, ensure_ascii=False))
        return 2
    cfg, problems = resolve_dispatch_config(cfg, route, policy)
    if problems:
        print(json.dumps({"verdict": "config_blocked", "dispatch_attempts": 0,
                          "problems": problems}, ensure_ascii=False))
        return 2
    rid = f"REQ-EVAL067-{uuid.uuid4().hex[:12]}"
    req = ModelRequest(
        request_id=rid,
        messages=(),
        max_output_tokens=cfg.max_output_tokens,
        timeout_seconds=cfg.timeout_seconds,
        payload_hash=hashlib.sha256(json.dumps(
            {"state": STATE, "questions": QUESTIONS}, sort_keys=True, ensure_ascii=False).encode()).hexdigest(),
        prompt_version="eval067-decision-v1",
        schema_version="jev-state-v1",
        task_id="EVAL067-PROTOCOL",
        jev_state=STATE,
        jev_questions=QUESTIONS,
    )
    t0 = time.monotonic()
    from finrisk import actions
    from finrisk.service import Workspace
    ws = Workspace(args.db)
    try:
        runtime = ModelRuntime(cfg, build_adapter(cfg),
            log_path=Path(args.db).with_suffix('.calls.jsonl'),
            budget=actions._intent_ledger(ws), workspace_budget=policy.workspace_budget())
        result, record = runtime.invoke(req)
    finally:
        ws.close()
    latency = int((time.monotonic() - t0) * 1000)

    out = dict(payload)
    out.update({
        "request_id": rid,
        "latency_ms": latency,
        "status": result.status,
        "http_status": result.http_status,
        "test_double": result.test_double,
        "model_identity": result.model_identity,
        "error": result.error,
        "raw_text": result.raw_text,
        "usage": getattr(result, "usage", None),
        "call_receipt": record.as_dict(),
    })
    # 判定：真实外发 + 结构合法
    answer_types = {}
    try:
        parsed = json.loads(result.raw_text or "")
        answers = parsed.get("answers") or {}
        for qid, ans in answers.items():
            answer_types[qid] = {
                "type": ans.get("type"),
                "status": ans.get("status"),
                "choice": ans.get("choice"),
                "noul": ans.get("noul"),
                "score": ans.get("score"),
            }
    except (ValueError, AttributeError):
        parsed = None
    out["answers"] = answer_types
    real = (result.http_status == 200 and result.test_double is False
            and result.status == "ok")
    structurally_valid = (
        set(answer_types) == set(QUESTIONS)
        and answer_types.get("task_kind", {}).get("type") == "choice"
        and answer_types.get("needs_clarification", {}).get("type") == "noul"
        and answer_types.get("risk_focus", {}).get("type") == "score"
        and all(a.get("status") == "ok" for a in answer_types.values())
        and answer_types["task_kind"]["choice"] in QUESTIONS["task_kind"]["criteria"]
        and type(answer_types["needs_clarification"]["noul"]) in (int, float)
        and 0 <= answer_types["needs_clarification"]["noul"] <= 1
        and type(answer_types["risk_focus"]["score"]) in (int, float)
        and 0 <= answer_types["risk_focus"]["score"] <= 2
    )
    out["verdict"] = ("real_decision_ok" if (real and structurally_valid)
                      else "real_decision_invalid")
    out["honesty"] = [
        "单次真实请求，失败不重试不碰运气",
        "凭据从 Windows 凭据管理器读取，未回显未落盘",
        "费用无账单；探针 usage 有值但金额不写成 0 元",
        "答案结构合法只证明通道可用，不等于业务判断已验收",
    ]
    p = Path(args.out)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(out, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps({
        "verdict": out["verdict"], "status": result.status,
        "http_status": result.http_status, "test_double": result.test_double,
        "model_identity": result.model_identity, "latency_ms": latency,
        "answer_types": answer_types, "out": str(p),
    }, ensure_ascii=False, indent=2))
    return 0 if out["verdict"] == "real_decision_ok" else 1


if __name__ == "__main__":
    raise SystemExit(main())
