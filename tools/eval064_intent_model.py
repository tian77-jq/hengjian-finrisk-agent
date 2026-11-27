"""EVAL-064 真实外发：意图识别接真实模型通道，与规则基线在同一份 gold 上对照。

为什么要跑这一步
----------------
"意图识别率"此前只有规则基线的两个数字（base 0.9074 / paraphrase 0.2500），
而真实意图层（Jev）的合规出口没接通。用户问"意图识别率到底是什么"，如果只报
规则基线，等于把**关键词匹配率**说成**意图理解率**。

本脚本做三件事：
1. 用已跑通的外发通道（DeepSeek）逐条分类 78 条标注样本；
2. 与规则基线用**同一个评分器**对照，base / paraphrase 分开报；
3. 把每次调用的 http 状态、模型自报身份、耗时、用量、原始输出全部留档。

诚实边界
--------
- 只证明"这条通道能测出数字"，不证明"意图能力已达生产水平"。
- 样本自建、作者标注、非公开基准；指标不可外推。
- 模型输出非法时判 invalid 并计入，**不重试到成功**（那会把失败率洗掉）。
- 费用无账单：`cost_unobserved`，不写 0 元。

用法
----
    python tools/eval064_intent_model.py --dry          # 只验组装，不外发
    python tools/eval064_intent_model.py --limit 8      # 先跑 8 条探路
    python tools/eval064_intent_model.py                # 全量 78 条
退出码：0 = 全部调用成立且无非法输出；1 = 有失败/非法/未验证。
"""
from __future__ import annotations

import json
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from finrisk.capability import intent_baseline, intent_model   # noqa: E402
from finrisk.modeladapter import build_adapter                  # noqa: E402
from finrisk.modelconfig import ModelConfig                     # noqa: E402

EVAL = "EVAL-064"
OUT = ROOT / "var" / "eval064"
GOLD = ROOT / "tests" / "fixtures" / "intent_gold_v1.jsonl"

DS_CONFIG = dict(
    mode="real", provider="deepseek/direct",
    endpoint="https://api.deepseek.com/v1/chat/completions",
    model_id="deepseek-flash", credential_env="DEEPSEEK_API_KEY",
    credential_source="windows", provider_contract_verified=True,
    auth_header="Authorization", auth_scheme="Bearer",
    request_mapping_version="deepseek-flash-json-v1",
    response_mapping_version="deepseek-flash-json-v1",
    thinking_mode="disabled", timeout_seconds=60.0,
    max_output_tokens=400, cost_policy="observe",
)


def _has_json_token() -> bool:
    """DeepSeek 的 json_object 模式要求提示词里出现 json 字样。"""
    return "json" in intent_model.SYSTEM.lower()


def main() -> int:
    OUT.mkdir(parents=True, exist_ok=True)
    rows = intent_baseline.load_dataset(GOLD)
    limit = None
    if "--limit" in sys.argv:
        limit = int(sys.argv[sys.argv.index("--limit") + 1])
        rows = rows[:limit]

    baseline = {
        "base": intent_baseline.evaluate(rows, split="base"),
        "paraphrase": intent_baseline.evaluate(rows, split="paraphrase"),
    }
    payload: dict = {
        "contract": intent_model.CONTRACT, "eval": EVAL,
        "gold": {"path": str(GOLD.relative_to(ROOT)), "rows": len(rows),
                 "splits": {s: sum(1 for r in rows if r.get("split") == s)
                            for s in ("base", "paraphrase")}},
        "prompt": {"system": intent_model.SYSTEM,
                   "has_json_token": _has_json_token(),
                   "output_space": list(intent_model.KINDS)},
        "baseline": baseline,
        "cost": "cost_unobserved",
    }

    if not _has_json_token():
        payload["verdict"] = "prompt_contract_broken"
        (OUT / "intent-model-live.json").write_text(
            json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        print("SYSTEM prompt has no json token; DeepSeek json_object will 400.")
        return 1

    cfg = ModelConfig(**DS_CONFIG)
    blockers = cfg.preflight()
    payload["preflight"] = {"blockers": list(blockers), "ok": not blockers,
                            "credential_available": cfg.credential_available}

    if "--dry" in sys.argv:
        msgs = intent_model.build_messages(rows[0]["text"])
        parsed = intent_model.parse_answer(
            '{"kinds": ["read"], "needs_clarification": false, "reason": "x"}')
        payload["dry"] = {"messages": msgs, "parse_ok": parsed.valid,
                          "kinds": list(parsed.kinds),
                          "blockers": list(blockers)}
        (OUT / "intent-model-dry.json").write_text(
            json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        print(json.dumps(payload["dry"], ensure_ascii=False, indent=2))
        return 0

    if blockers:
        payload["verdict"] = "preflight_failed"
        (OUT / "intent-model-live.json").write_text(
            json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        print("PREFLIGHT FAILED:", blockers)
        return 1

    adapter = build_adapter(cfg)
    classifier = intent_model.ModelIntentClassifier(adapter, cfg)

    started = time.time()
    comparison = intent_model.compare(rows, classifier)
    elapsed = round(time.time() - started, 2)

    payload["comparison"] = comparison
    payload["calls"] = classifier.calls
    payload["elapsed_s"] = elapsed
    stats = classifier.stats()
    payload["stats"] = stats

    real_ok = stats["real_external"] > 0 and stats["real_external"] == stats["http_200"]
    payload["real_call_verified"] = bool(real_ok and stats["invalid_outputs"] == 0)
    payload["verdict"] = ("real_channel_measured"
                          if payload["real_call_verified"]
                          else "real_channel_not_verified")
    payload["honesty"] = [
        "只证明这条通道能测出数字；不证明意图能力达到生产水平。",
        "样本自建、作者标注、非公开基准，指标不可外推。",
        "模型输出非法时判 invalid 并计入，没有重试到成功。",
        "费用无账单，cost_unobserved；不写 0 元。",
        "与规则基线共用同一评分器；两个数字可比，但仍不是同一能力。",
    ]

    (OUT / "intent-model-live.json").write_text(
        json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")

    print(json.dumps({
        "verdict": payload["verdict"],
        "calls": stats["calls"], "real": stats["real_external"],
        "invalid": stats["invalid_outputs"], "identities": stats["identities"],
        "elapsed_s": elapsed,
        "base": {"baseline": baseline["base"]["exact_match_accuracy"],
                 "model": comparison["compare"]["base"]["model"]["exact_match_accuracy"]},
        "paraphrase": {
            "baseline": baseline["paraphrase"]["exact_match_accuracy"],
            "model": comparison["compare"]["paraphrase"]["model"]["exact_match_accuracy"]},
        "all": {"baseline": baseline and comparison["compare"]["all"]["baseline"]["exact_match_accuracy"],
                "model": comparison["compare"]["all"]["model"]["exact_match_accuracy"]},
        "unsafe_write": {
            "baseline": comparison["compare"]["all"]["baseline"]["unsafe_write_rate"],
            "model": comparison["compare"]["all"]["model"]["unsafe_write_rate"]},
    }, ensure_ascii=False, indent=2))
    return 0 if payload["real_call_verified"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
