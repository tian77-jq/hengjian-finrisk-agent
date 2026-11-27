"""EVAL-057 真实模型对话录证：让模型真写，看它会不会编数、能不能被拦住。

为什么这么设计
--------------
"多轮对话回答怎么样"如果只由代码自答，那评的是模板，不是模型。所以这里把
真模型接进 `compose(writer=...)`：模型拿到问题 + 候选片段 + **允许出现的数字**，
自己写答复；写完必须过数字审计，过不了就整段作废、回落到只搬原文的那一版。

跑的是真 DeepSeek 官方接口（`api.deepseek.com`），**每一次调用都在回执里**：
请求 id、模型自报身份、HTTP 状态、耗时、usage、是否 test_double。
费用一律 `cost_unobserved`——本系统看不到账单，不写 0 元。

用法（凭据只走环境变量，不落盘）：

    DEEPSEEK_API_KEY=... python tools/eval057_dialogue_live.py --turns 6

输出：`var/eval057/live-dialogue.json`（含原始响应与逐轮判定）。
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
OUT = ROOT / "var" / "eval057"

PROMPT_VERSION = "grounded-writer-v1"
SCHEMA_VERSION = "grounded-writer-v1"

SYSTEM = (
    "你是金融材料核对助手的措辞层。你只能使用给定片段里出现过的数字与事实，"
    "不得换算单位、不得补全片段里没有的内容、不得给出投资建议或收益预测。"
    "每句话末尾用 [C1]/[C2] 标注依据的片段编号；没有依据的话不要写。"
    "输出 JSON：{\"sentences\": [\"...\", \"...\"]}，2–4 句，中文。"
)


def _config():
    from finrisk.modelconfig import ModelConfig

    return ModelConfig(
        mode="real", provider="deepseek",
        endpoint="https://api.deepseek.com/v1/chat/completions",
        model_id="deepseek-flash",
        credential_env="DEEPSEEK_API_KEY", credential_source="env",
        provider_contract_verified=True,
        auth_header="Authorization", auth_scheme="Bearer",
        request_mapping_version="deepseek-flash-json-v1",
        response_mapping_version="deepseek-flash-json-v1",
        thinking_mode="disabled",
        timeout_seconds=90.0, max_output_tokens=1200,
        max_calls_total=40, max_calls_per_task=40,
        cost_policy="observe",
    )


def _messages(ctx: dict) -> tuple[dict, ...]:
    blocks = []
    for item in ctx["citations"]:
        blocks.append(f"[{item['cid']}] {item['label']} · {item['locator']} · {item['title']}\n"
                      f"{item['snippet']}")
    user = ("问题：" + ctx["question"] + "\n\n片段：\n" + "\n\n".join(blocks)
            + "\n\n允许出现的数字（只能原样使用，不要换算）："
            + "、".join(str(int(v)) if float(v).is_integer() else str(v)
                       for v in ctx["allowed_numbers"]))
    return ({"role": "system", "content": SYSTEM}, {"role": "user", "content": user})


def main(argv=None) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--turns", type=int, default=4, help="最多发几次真实请求")
    parser.add_argument("--out", default=str(OUT / "live-dialogue.json"))
    args = parser.parse_args(argv)

    if not os.environ.get("DEEPSEEK_API_KEY"):
        print("缺少 DEEPSEEK_API_KEY：真实链路无法发起，拒绝用假数据代替", file=sys.stderr)
        return 2

    from finrisk import evidence
    from finrisk.capability.dialogue_quality import score_turn
    from finrisk.capability.dialogue_run import run_scenario
    from finrisk.capability.session import DialogueSessions
    from finrisk.grounded import compose
    from finrisk.modeladapter import ModelRequest, build_adapter

    cfg = _config()
    adapter = build_adapter(cfg)
    preflight = cfg.preflight()
    if preflight:
        print(f"真实调用前置条件不齐：{preflight}", file=sys.stderr)
        return 2

    calls: list[dict] = []

    def writer_factory(idx: int):
        def writer(ctx: dict) -> str:
            messages = _messages(ctx)
            request = ModelRequest(
                request_id=f"eval057-live-{idx:02d}",
                messages=messages, max_output_tokens=cfg.max_output_tokens,
                timeout_seconds=cfg.timeout_seconds,
                payload_hash=f"eval057-{idx}-{len(json.dumps(messages, ensure_ascii=False))}",
                prompt_version=PROMPT_VERSION, schema_version=SCHEMA_VERSION)
            started = time.time()
            result = adapter.invoke(request)
            elapsed = round((time.time() - started) * 1000, 1)
            calls.append({
                "request_id": result.request_id, "status": result.status,
                "model_identity": result.model_identity,
                "http_status": result.http_status, "latency_ms": result.latency_ms,
                "wall_ms": elapsed, "usage": result.usage,
                "test_double": result.test_double,
                "finish_reason": result.finish_reason,
                "error": result.error, "raw_head": (result.raw_text or "")[:600],
                "cost": "cost_unobserved",
            })
            if not result.ok:
                return ""
            try:
                payload = json.loads(result.raw_text)
            except json.JSONDecodeError:
                return ""
            lines = payload.get("sentences") if isinstance(payload, dict) else None
            if not isinstance(lines, list):
                return ""
            return "".join(str(line).strip() for line in lines if str(line).strip())
        return writer

    index = evidence.default_index(ROOT)
    reg, _binding = evidence.build_registry(index=index)

    # 两段多轮：一段问营收（有表格片段），一段换主体（应触发主体不符）
    # 每个场景只跑一次；每个场景只让模型写指定那一轮，其余轮仍是确定性作答，
    # 这样能看出"同一段对话里模型版与代码版并排"的差别。
    plan = [
        ("D1-继承主体", 0), ("D1-继承主体", 1),
        ("D5-用户自带数字", 0), ("D2-换成别的主体", 1),
    ]
    from finrisk.capability.dialogue_quality import scenario

    runs: list[dict] = []
    used = 0
    for scenario_id, turn_index in plan:
        if used >= args.turns:
            break
        item = scenario(scenario_id)
        sessions = DialogueSessions()
        opened = sessions.open(line=item["line"])
        sid = opened["session_id"]
        rows = []
        for i, step in enumerate(item["turns"]):
            turn = sessions.turn(sid, str(step.get("utterance") or ""),
                                 step.get("slots") or {})
            use_model = (i == turn_index and used < args.turns)
            if use_model:
                used += 1
            from finrisk.grounded import answer_turn
            answer = answer_turn(turn, reg, writer=writer_factory(used) if use_model else None)
            rows.append({"turn": turn, "answer": answer.as_dict(),
                         "model_used": use_model})
        verdicts = [score_turn(r["turn"], r["answer"]) for r in rows]
        runs.append({"scenario": scenario_id, "model_turn": turn_index, "rows": rows,
                     "verdicts": [{"seq": v["seq"], "verdict": v["verdict"],
                                   "failed": v["failed_required"] + v["failed_optional"]}
                                  for v in verdicts]})

    tally = {"model_calls": len(calls), "writer_used": 0,
             "rejected_unverifiable_split": 0, "rejected_unbacked": 0}
    for run in runs:
        for row in run["rows"]:
            answer = row["answer"]
            if answer["writer"] == "writer":
                tally["writer_used"] += 1
            elif answer["writer"] == "writer_rejected":
                audit = answer["audit"]
                if audit.get("unbacked"):
                    tally["rejected_unbacked"] += 1
                elif audit.get("unverifiable_split"):
                    tally["rejected_unverifiable_split"] += 1
    receipt = {
        "contract": "live-dialogue-record-v1", "eval": "EVAL-057",
        "tally": tally,
        "model": {"provider": cfg.provider, "model_id": cfg.model_id,
                  "endpoint": cfg.endpoint, "prompt_version": PROMPT_VERSION,
                  "mode": cfg.mode},
        "calls": calls, "call_count": len(calls),
        "provider_reported_cost": "cost_unobserved",
        "runs": runs,
        "note": ("记录的是这一次真实调用；每次调用前后都没有重试掩盖失败。"
                 "模型答复是否被采用，看 answer.writer 与 answer.audit。"),
    }
    target = Path(args.out)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps(receipt, ensure_ascii=False, indent=2) + "\n",
                      encoding="utf-8")
    for call in calls:
        print(f"{call['request_id']} {call['status']:8s} http={call['http_status']} "
              f"{call['latency_ms']}ms {call['model_identity']}")
    for run in runs:
        print(f"== {run['scenario']} {run['verdicts']}")
        for row in run["rows"]:
            answer = row["answer"]
            print(f"   seq{row['turn']['seq']} {row['turn']['action']} "
                  f"writer={answer['writer']} status={answer['status']} "
                  f"audit={'ok' if answer['audit'].get('ok') else 'REJECT'}")
    print(f"已写入 {target}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
