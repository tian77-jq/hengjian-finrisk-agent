"""EVAL-051 关键指标的唯一计算入口（可复算；不手工填表）。

口径全部写进输出，便于逐项复核：

- **N_cases**：本轮用例总数，含被正确拒绝的用例（分母不挑好看的）。
- **R1 平均响应率**：返回 HTTP 200 的用例数 / N_cases。另给一个
  `usable_rate`（有可用结构化结果：status=generated）——两者不同，不能混用。
- **R2 平均延迟**：HTTP 提交→完整回执的毫秒算术平均；`provider_mean_ms`
  是模型自身耗时（来自 model_latency_ms），两者分开报。
- **R3 尾延迟**：p95。N<200 时只作探索值，不给正式分（协议要求）。
- **R4 任务完成率**：`case_verdict == PASS` 的用例数 / N_cases。oracle 与
  通过线在运行前冻结（见 var/eval050/acceptance-manifest.json）。
- **R5 意图识别准确率**：需要真实语义判定角色。无凭据时写 `null` 并标
  `UNVERIFIED`，同时单列**规则基线**数值（`intent-baseline-v1`，不是模型
  准确率，不得混写）。

用法：
    python tools/eval051_metrics.py            # 汇总 attempt1 + 最新一轮
    python tools/eval051_metrics.py --json     # 只输出 JSON
"""
from __future__ import annotations

import argparse
import json
import math
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "var" / "eval050"

#: 整批超长输入由服务端 400 快速拒绝，属于**正确行为**，不进延迟分母。
REJECTED_BY_DESIGN = frozenset({"S08"})


def _load(path: Path) -> list[dict]:
    if not path.exists():
        return []
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()
            if line.strip()]


def latest_per_case(*paths: Path) -> dict[str, dict]:
    """同一用例多次尝试时取**最新一轮**；不覆盖、不合并首跑原始记录。"""
    merged: dict[str, dict] = {}
    for path in paths:
        for rec in _load(path):
            cid = rec.get("case_id")
            if cid:
                merged[cid] = rec
    return merged


def _pct(values: list[float], q: float) -> float | None:
    if not values:
        return None
    ordered = sorted(values)
    k = max(0, math.ceil(q * len(ordered)) - 1)
    return round(ordered[k], 1)


ROUND_FILES = ("records-A.jsonl", "records-A-attempt2.jsonl",
               "records-A-attempt3-all.jsonl")


def rounds_by_case() -> dict[str, list[dict]]:
    """每条用例**逐轮**的结论，用于稳定性统计；不合并、不择优。"""
    out: dict[str, list[dict]] = {}
    for name in ROUND_FILES:
        path = OUT / name
        if not path.exists():
            continue
        for rec in _load(path):
            cid = rec.get("case_id")
            if not cid:
                continue
            out.setdefault(cid, []).append({
                "round_file": name,
                "status": rec.get("status"),
                "validation_outcome": rec.get("validation_outcome"),
                "verdict": rec.get("case_verdict"),
                "items_retained": rec.get("items_retained"),
                "http_ms": rec.get("http_ms"),
            })
    return out


def compute(records: dict[str, dict]) -> dict:
    cases = sorted(records)
    n = len(cases)
    http_ok = [c for c in cases if records[c].get("http_status") == 200]
    usable = [c for c in cases if records[c].get("status") == "generated"]
    passed = [c for c in cases if records[c].get("case_verdict") == "PASS"]

    timed = [c for c in cases if c not in REJECTED_BY_DESIGN
             and isinstance(records[c].get("http_ms"), (int, float))]
    lat = [float(records[c]["http_ms"]) for c in timed]
    provider = [float(records[c]["model_latency_ms"]) for c in timed
                if isinstance(records[c].get("model_latency_ms"), (int, float))]
    tokens = [records[c]["usage"]["total_tokens"] for c in cases
              if (records[c].get("usage") or {}).get("total_tokens")]

    return {
        "dataset": {
            "cases": n,
            "case_ids": cases,
            "note": "同一用例多轮尝试取最新一轮（S03/S09/S10 为第 3 轮）；首跑与中间轮原始记录全部保留",
            "rejected_by_design": sorted(REJECTED_BY_DESIGN),
        },
        "R1_response_rate": {
            "value": round(len(http_ok) / n, 3) if n else None,
            "numerator": len(http_ok), "denominator": n,
            "definition": "HTTP 200 / 全部用例（含被正确拒绝的 S08）",
            "usable_result_rate": round(len(usable) / n, 3) if n else None,
            "usable_numerator": len(usable),
            "usable_definition": "status=generated（有可用结构化解释）/ 全部用例",
        },
        "R2_latency_ms": {
            "mean": round(sum(lat) / len(lat), 1) if lat else None,
            "p50": _pct(lat, 0.50), "p95": _pct(lat, 0.95),
            "numerator": len(lat), "denominator": n,
            "definition": "HTTP 提交→完整回执；剔除 S08（400 快速拒绝，正确行为）",
            "provider_mean_ms": round(sum(provider) / len(provider), 1) if provider else None,
            "provider_n": len(provider),
            "provider_definition": "模型自身耗时均值（model_latency_ms），不含排队与校验",
        },
        "R3_tail_latency": {
            "p95_ms": _pct(lat, 0.95),
            "formal_score": None,
            "status": "EXPLORATORY_ONLY",
            "reason": "N<200，按验收协议只报探索值，不给正式尾延迟分",
        },
        "R4_task_completion_rate": {
            "value": round(len(passed) / n, 3) if n else None,
            "numerator": len(passed), "denominator": n,
            "definition": "case_verdict=PASS / 全部用例（oracle 运行前冻结）",
            "passing_cases": passed,
            "failing_cases": [c for c in cases if records[c].get("case_verdict") == "FAIL"],
            "unverified_cases": [c for c in cases
                                 if records[c].get("case_verdict") == "UNVERIFIED"],
        },
        "R5_intent_accuracy": {
            "value": None,
            "status": "UNVERIFIED",
            "reason": "意图判定角色（Jev）缺少 TYPESAFE_API_KEY，本轮未产生任何真实意图样本；"
                      "不得用规则基线冒充模型准确率",
            "rule_baseline_not_model": {
                "id": "intent-baseline-v1",
                "base": 0.9074, "paraphrase": 0.2500,
                "source": "EVAL-045 / EVAL-046（规则基线，非 function calling、非模型准确率）",
            },
        },
        "stability": _stability(rounds_by_case()),
        "tokens": {
            "total": sum(tokens), "requests": len(tokens),
            "per_request": round(sum(tokens) / len(tokens), 1) if tokens else None,
            "definition": "只有真实调用的用例计入；S08 零调用",
        },
    }


def _stability(rounds: dict[str, list[dict]]) -> dict:
    multi = {k: v for k, v in rounds.items() if len(v) > 1}
    usable = {k: sum(1 for r in v if r.get("status") == "generated")
              for k, v in multi.items()}
    return {
        "cases_with_multiple_rounds": {k: [r["verdict"] for r in v]
                                       for k, v in multi.items()},
        "usable_rounds": usable,
        "definition": "同一用例同一产品重复发问的逐轮结论；不一致即稳定性缺陷，"
                      "不得用最好一轮代表产品能力",
        "note": "S03/S09/S10 各有 2–3 轮；其余用例 1 轮",
    }


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--json", action="store_true")
    args = ap.parse_args()

    records = latest_per_case(OUT / "records-A.jsonl",
                              OUT / "records-A-attempt2.jsonl",
                              OUT / "records-A-attempt3-all.jsonl")
    report = compute(records)
    (OUT / "metrics-A-final.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    if args.json:
        print(json.dumps(report, ensure_ascii=False, indent=2))
        return 0

    d = report["dataset"]
    print(f"用例 {d['cases']} 条：{' '.join(d['case_ids'])}")
    r1, r2 = report["R1_response_rate"], report["R2_latency_ms"]
    r4 = report["R4_task_completion_rate"]
    print(f"R1 响应率 {r1['value']} ({r1['numerator']}/{r1['denominator']})；"
          f"可用结果率 {r1['usable_result_rate']}")
    print(f"R2 平均延迟 {r2['mean']}ms  p50 {r2['p50']}  p95 {r2['p95']}  "
          f"模型自身 {r2['provider_mean_ms']}ms（n={r2['provider_n']}）")
    print(f"R4 任务完成率 {r4['value']} ({r4['numerator']}/{r4['denominator']})")
    print(f"R5 意图准确率 {report['R5_intent_accuracy']['status']}（无凭据，不出数）")
    print(f"Token 合计 {report['tokens']['total']}，每请求 "
          f"{report['tokens']['per_request']}")
    print(f"→ {OUT / 'metrics-A-final.json'}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
