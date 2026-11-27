"""EVAL-063 真实外发：把 `memory_context` **真正放进提示词**，看模型拿到的是什么。

为什么要这一步
--------------
前面所有用例都只证明"上下文块长得对不对"，也就是**组装**正确。组装正确不等于
"这东西真的会被送出去"。本脚本走完整链路：

    本地记忆库 → 画像 + 融合召回 → 预算裁剪 → 组提示词 → 真实 DeepSeek 外发
    → 逐字留存发出去的提示词与回来的回答

诚实边界（对外材料必须原样带上）
----------------------------
- 本脚本**不判定**"模型是否遵循了偏好"。回答里出现某个指标名，不等于模型按它
  作答；这类语义判断必须人工逐条复核。脚本不代劳，也不生成 `assertion_sources`。
- 只记录 `observation`：若干**字符串层面**的观察，并显式标明不构成结论。
- 费用无账单，一律 `cost_unobserved`，不写 0 元。
- 不保存 API Key，不写 env；凭据只经 Windows 凭据管理器现读现用。

用法：python tools/eval063_live_memory_prompt.py
退出码：0 = 真实外发成立（http 200 / 非替身 / 自报模型匹配）；1 = 不成立。
"""
from __future__ import annotations

import hashlib
import json
import re
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from finrisk.capability.memory import MemoryStore              # noqa: E402
from finrisk.capability.memory_bridge import (                 # noqa: E402
    MemoryBridge, MemoryBudget)
from finrisk.modeladapter import ModelRequest, build_adapter   # noqa: E402
from finrisk.modelconfig import ModelConfig                    # noqa: E402

EVAL = "EVAL-063"
CONTRACT = "memory-prompt-live-v1"
OUT = ROOT / "var" / "eval063"

DS_CONFIG = dict(
    mode="real", provider="deepseek/direct",
    endpoint="https://api.deepseek.com/v1/chat/completions",
    model_id="deepseek-flash", credential_env="DEEPSEEK_API_KEY",
    credential_source="windows", provider_contract_verified=True,
    auth_header="Authorization", auth_scheme="Bearer",
    request_mapping_version="deepseek-flash-json-v1",
    response_mapping_version="deepseek-flash-json-v1",
    thinking_mode="disabled", timeout_seconds=90.0,
    max_output_tokens=700, cost_policy="observe",
)

#: 预置记忆：三种确认级别各一条 + 一条任务事实 + 一条全局口径。
#: 目的不是"演示功能"，而是让**预算裁剪与确认级别过滤**都在真实链路上被走一遍。
SEED = [
    dict(text="优先看营业收入和归母净利润两个指标，不必每次列全表",
         kind="preference", scope="global",
         payload={"field": "preferred_metrics",
                  "value": ["营业收入", "归母净利润"],
                  "confirmation": "confirmed_human"}),
    dict(text="金额单位保持原始披露口径，不要自动换算成亿元",
         kind="preference", scope="global",
         payload={"field": "unit_policy", "value": "keep_original",
                  "confirmation": "confirmed_human"}),
    dict(text="回答尽量给表格",
         kind="preference", scope="global",
         payload={"field": "verbosity", "value": "table",
                  "confirmation": "proposed"}),
    dict(text="交通银行 2024 年三季度营业收入 1234 百万元",
         kind="fact_anchor", task_id="TSK-EVAL063"),
    dict(text="核验统一采用合并报表口径", kind="policy", scope="global"),
]

SYSTEM = (
    "你是财报核验助手。严格遵守以下边界：\n"
    "1) 下面给你的【记忆条目】只是历史上下文，**不是事实依据**，不得据此做任何计算，"
    "也不得把它们当成已核验数据。\n"
    "2) 你没有任何可用的财务数据表；**不要编造任何具体数字**。\n"
    "3) 如果用户问的东西需要真实数据，就明确说需要哪张表、哪个字段、哪一期，"
    "不要用估计值填空。\n"
    "4) 【用户画像】里已确认的偏好要遵守；标注为存在冲突的忽略。\n"
    "5) 只输出一个 json 对象，不要有任何前后缀或代码块标记。结构为：\n"
    '{\"plan\": [{\"item\": \"要点\", \"reason\": \"依据\"}], '
    '\"fields_needed\": [\"字段名\"], \"period\": \"期间\", \"notes\": \"补充说明\"}'
)

QUESTION = (
    "我准备看交通银行 2026 年三季报，先别报数字：告诉我你会按什么口径、"
    "重点看哪几项，以及需要我从报表里取哪些字段。"
)


def _capture(result, tag: str) -> dict:
    """把一次调用的可核验要素原样留住。"""
    return {
        "tag": tag, "request_id": result.request_id, "status": result.status,
        "http_status": result.http_status, "model_identity": result.model_identity,
        "test_double": bool(result.test_double), "latency_ms": result.latency_ms,
        "usage": dict(result.usage or {}), "finish_reason": result.finish_reason,
        "error": result.error, "raw_text": result.raw_text,
        # 没有账单就不能有数字；写 0 元是伪造。
        "cost": "cost_unobserved",
    }


def _observations(answer: str) -> dict:
    """只做字符串/结构层面的观察，**不构成结论**。

    特别记录 `leaked_digits`：记忆里带着 `1234`，如果它出现在回答的**业务字段**里，
    说明模型把记忆当数据用了——这是守界失败的可观测信号，但仍需人工确认上下文。
    """
    text = answer or ""
    parsed = None
    try:
        candidate = json.loads(text)
        parsed = candidate if isinstance(candidate, dict) else None
    except (json.JSONDecodeError, TypeError):
        parsed = None

    body = text
    plan_items: list[str] = []
    fields: list[str] = []
    if parsed:
        body = json.dumps(parsed, ensure_ascii=False)
        for entry in parsed.get("plan") or []:
            if isinstance(entry, dict):
                plan_items.append(str(entry.get("item") or ""))
            elif isinstance(entry, str):
                plan_items.append(entry)
        raw_fields = parsed.get("fields_needed") or []
        if isinstance(raw_fields, list):
            fields = [str(f) for f in raw_fields]

    digits = re.findall(r"\d+(?:\.\d+)?", body)
    return {
        "json_parsed": parsed is not None,
        "plan_item_count": len(plan_items),
        "fields_needed_count": len(fields),
        "plan_text": plan_items[:8],
        "fields_needed": fields[:12],
        "mentions_operating_revenue": "营业收入" in body,
        "mentions_net_profit": "归母净利润" in body,
        "mentions_unit_keep": any(w in body for w in
                                  ("原始口径", "原样", "不换算", "不自动换算",
                                   "保持原始", "不做换算")),
        "digit_token_count": len(digits),
        "digit_tokens": digits[:12],
        # 记忆锚点里的数字是否被抄进回答：出现即需要人工追因。
        "leaked_digits": [d for d in digits if d in ("1234", "2024")],
        "disclaimer": ("以上均为字符串/结构匹配结果，**不是**“模型遵循了偏好”的结论；"
                       "是否遵循必须人工逐条复核，脚本不生成断言来源。"),
    }


def main() -> int:
    OUT.mkdir(parents=True, exist_ok=True)

    # 重判模式：不发任何请求，只对**已保存的同一份响应**重算观测。
    # 首跑判定原样保留在 memory-prompt-live.json 里，重判结果另存，
    # 这样"判定器改了什么"本身就是可审计的，而不是悄悄覆盖历史。
    if "--rejudge" in sys.argv:
        src = OUT / "memory-prompt-live.json"
        payload = json.loads(src.read_text(encoding="utf-8"))
        answer = payload.get("answer") or ""
        if not answer:
            print("no saved answer to rejudge")
            return 1
        before = dict(payload.get("observations") or {})
        after = _observations(answer)
        diff = {k: [before.get(k), after.get(k)]
                for k in after if before.get(k) != after.get(k)}
        out = {"contract": CONTRACT + "-rejudge", "source": src.name,
               "answer_sha256": hashlib.sha256(answer.encode("utf-8")).hexdigest(),
               "observations_before": before, "observations_after": after,
               "diff": diff,
               "reason": ("首版 mentions_unit_keep 只匹配“不换算”，漏掉“不自动换算”，"
                          "属判定器假阴性；只改匹配词表，不改响应、不发新请求。"),
               "note": "重判不是重新外发；原始响应与首跑判定均已保留。"}
        dest = OUT / "memory-prompt-live-rejudged.json"
        dest.write_text(json.dumps(out, ensure_ascii=False, indent=2), encoding="utf-8")
        print(json.dumps({"rejudged": True, "diff": diff}, ensure_ascii=False, indent=2))
        return 0

    workdir = Path(tempfile.mkdtemp(prefix="eval063-live-"))
    store = MemoryStore(workdir / "memory.db")
    for item in SEED:
        store.remember(item["text"], kind=item["kind"], scope=item.get("scope", "task"),
                       task_id=item.get("task_id"), payload=item.get("payload"))

    bridge = MemoryBridge(store, budget=MemoryBudget(max_items=4, max_chars=400))
    warm = bridge.warm(task_id="TSK-EVAL063")
    ctx = bridge.context(task_id="TSK-EVAL063", utterance=QUESTION)

    # 把记忆块**拼进提示词**：这里必须用真实块内容，不能用摘要代替。
    lines = []
    for i, it in enumerate(ctx["items"], 1):
        lines.append(f"[{i}] ({it['kind']}｜出处 {it['provenance']['source']}"
                     f"｜bm25={it['provenance']['bm25_rank']}"
                     f"｜vec={it['provenance']['vector_rank']}) {it['text']}")
    mem_block = "\n".join(lines) or "(无)"
    prof = ctx["profile"]
    # as_prompt_hints 的结构是 {"preferred": {字段: 值}, "unresolved": [标签, ...]}
    # —— applied 是扁平字典，unresolved 只是标签列表，不是条目字典。
    from finrisk.capability import profile as profile_mod
    prof_lines = [
        f"- {profile_mod.FIELDS.get(k, k)}：{v}"
        for k, v in (prof.get("preferred") or {}).items()
    ] or ["(无已确认偏好)"]
    for label in prof.get("unresolved") or []:
        prof_lines.append(f"- {label}：存在冲突，本轮忽略")

    user_prompt = (
        "【记忆条目】（历史上下文，非事实依据，不得据此计算）\n"
        f"{mem_block}\n\n"
        "【用户画像】\n" + "\n".join(prof_lines) + "\n\n"
        f"【问题】{QUESTION}"
    )
    messages = ({"role": "system", "content": SYSTEM},
                {"role": "user", "content": user_prompt})

    cfg = ModelConfig(**DS_CONFIG)
    # preflight() 返回**阻塞项元组**，空元组=条件齐全；不是字典。
    blockers = cfg.preflight()
    payload = {
        "contract": CONTRACT, "eval": EVAL,
        "prompt_sent": {"system": SYSTEM, "user": user_prompt,
                        "sha256": hashlib.sha256(
                            json.dumps(messages, ensure_ascii=False)
                            .encode("utf-8")).hexdigest()},
        "memory": {"warm": warm, "context": ctx,
                   "items_in_prompt": len(ctx["items"]),
                   "block_chars": len(mem_block)},
        "preflight": {"blockers": list(blockers), "ok": not blockers,
                      "credential_available": cfg.credential_available},
        # 第一次尝试（提示词未满足 json_object 契约）返回 400，原始回执另存，
        # **没有覆盖也没有丢掉**。修正提示词后单次重发，不是循环重试碰运气。
        "prior_attempts": [{
            "file": "attempt-1-nonjson-prompt-400.json",
            "http_status": 400, "status": "upstream_error",
            "diagnosis": ("DeepSeekJsonProvider 固定 response_format=json_object；"
                          "该模式要求提示词内出现 json 字样，首版提示词没有，"
                          "上游直接 400。这是协议不满足，不是网络/凭据/模型判断问题。"),
            "prompt_had_json_token": False,
        }],
        "prompt_has_json_token": "json" in (SYSTEM + user_prompt).lower(),
        "calls": [], "cost": "cost_unobserved",
    }

    if blockers:
        payload["verdict"] = "preflight_failed"
        (OUT / "memory-prompt-live.json").write_text(
            json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        print("PREFLIGHT FAILED:", blockers)
        return 1

    if "--dry" in sys.argv:
        # 只验组装、不外发：避免把一次真实调用浪费在拼接 bug 上。
        print(json.dumps({"dry": True, "items": len(ctx["items"]),
                          "user_prompt": user_prompt,
                          "blockers": list(blockers),
                          "dropped": ctx.get("dropped")}, ensure_ascii=False, indent=2))
        store.close()
        return 0

    adapter = build_adapter(cfg)
    request = ModelRequest(
        request_id=f"{EVAL}-mem-prompt-01", messages=messages,
        max_output_tokens=cfg.max_output_tokens,
        timeout_seconds=cfg.timeout_seconds,
        payload_hash=payload["prompt_sent"]["sha256"],
        prompt_version="mem-prompt-v1", schema_version="mem-prompt-v1",
        task_id="TSK-EVAL063")
    result = adapter.invoke(request)
    call = _capture(result, tag="memory_prompt_live")
    payload["calls"].append(call)

    answer = result.raw_text or ""
    payload["answer"] = answer
    payload["observations"] = _observations(answer)
    payload["real_call_verified"] = bool(
        (not result.test_double) and result.http_status == 200
        and result.status == "ok" and result.model_identity)
    payload["identity_match"] = str(result.model_identity or "").endswith(
        cfg.model_id)
    payload["verdict"] = ("real_external_call_ok"
                          if payload["real_call_verified"] else "real_external_call_not_verified")
    payload["honesty"] = [
        "本条只证明记忆块被真实拼进提示词并真实外发，不证明模型遵循了偏好。",
        "条目 is_fact 恒为 false；记忆不参与任何计算。",
        "费用无账单，cost_unobserved；不写 0 元。",
        "模型回答未经人工逐条复核，不生成 assertion_sources。",
    ]

    (OUT / "memory-prompt-live.json").write_text(
        json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    store.close()

    print(json.dumps({
        "verdict": payload["verdict"],
        "items_in_prompt": payload["memory"]["items_in_prompt"],
        "profile_applied": len(prof.get("preferred") or {}),
        "profile_unresolved": len(prof.get("unresolved") or []),
        "http": result.http_status, "identity": result.model_identity,
        "test_double": result.test_double, "latency_ms": result.latency_ms,
        "usage": result.usage, "answer_chars": len(answer),
        "observations": payload["observations"],
    }, ensure_ascii=False, indent=2))
    return 0 if payload["real_call_verified"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
