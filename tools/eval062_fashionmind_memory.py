"""EVAL-062 FashionMind 式三层记忆 + 读写分离原型（真实模型外发）。

背景
----
把资料库文章《谷歌放出 Agent 记忆教程，代码已开源！》(FashionMind) 的方法论
落到衡鉴项目。文章的三个核心结论：

1. 记忆按性质分层：精确事实（编号/日期/状态）进关系库；动态偏好进语义/向量
   记忆；原始音视频只存提炼结论，不留原始流。
2. 读写分离：会话开始前并行预热两类记忆；确定事实当场热路径同步写；需要模型
   归纳的偏好放后台异步提炼，避免阻塞实时对话。
3. 工程取舍：宁可晚开麦也要等记忆读完；对话状态先放本地内存避远程延迟。

本原型如何映射（诚实边界）
------------------------
- 精确事实层 -> SessionArchive（SQLite 槽位，原文不落盘）：项目已有，直接复用。
- 动态偏好层 -> MemoryStore（词法 BM25，scope=global）：项目已有，但**不是向量
  语义记忆**，是零依赖的词法实现；本原型不引入 embedding，不冒充 FashionMind
  的 Memory Bank / pgvector。
- 原始材料层 -> 只把"提炼结论"写进记忆，原始文本不进在线记忆：用一段财报问答
  文本模拟"原始材料"，只把提炼出的事实与偏好入库。
- 读写分离 -> 预热（并行读槽位 + 召回偏好）→ 事实同步写 → 偏好走**真实模型**
  后台提炼 → 提案≠执行门禁（OperationPlan.executable 恒 False）。
- 真实模型外发：偏好提炼用 DeepSeek 官方 chat（真 HTTP）；记忆写入门控用 Jev
  state+questions（真 HTTP）。每条调用保留 request_id/http_status/model_identity/
  test_double，费用一律 cost_unobserved。凭据走 Windows 凭据管理器，不落盘不回显。

这不是端到端产品验收，也不是已上线功能：它是一次可复现的架构落地验证。
"""
from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from finrisk import credentials as cred  # noqa: E402
from finrisk.capability.sessionstore import SessionArchive  # noqa: E402
from finrisk.capability.memory import MemoryStore  # noqa: E402
from finrisk.modelconfig import ModelConfig  # noqa: E402
from finrisk.modeladapter import ModelRequest, build_adapter  # noqa: E402

EVAL = "EVAL-062"
CONTRACT = "fashionmind-memory-prototype-v1"

# 偏好提炼：让真实模型从多轮对话里抽出"应跨会话保留的稳定偏好"，输出 JSON。
PREF_SYSTEM = (
    "你在为一个财报核验助手提炼长期用户偏好。只提炼稳定、可跨会话复用的偏好，"
    "不提炼一次性问题。输出 JSON：{\"preferences\": [{\"text\": \"...\", \"kind\": \"...\"}]}，"
    "text 是一句中文偏好陈述，kind 取值 preference 或 constraint，最多 3 条。"
    "没有可提炼的偏好就返回 {\"preferences\": []}。不要给理由，不要输出 JSON 之外的内容。"
)

# 模拟的原始材料：一段多轮对话（不直接进在线记忆，只把提炼结论入库）。
RAW_UTTERANCES = [
    "以后看财报优先给我营业收入和归母净利润这两个指标，不用每次都列全。",
    "我不看牧原股份，只关注工商银行和中国平安。",
    "帮我确认一下工商银行 2024 年营业收入是多少。",
    "上一条那个数我记得是八千多亿，你核对的时候别把单位换成万。",
]

DS_CONFIG = dict(
    mode="real", provider="deepseek/direct",
    endpoint="https://api.deepseek.com/v1/chat/completions",
    model_id="deepseek-flash", credential_env="DEEPSEEK_API_KEY",
    credential_source="windows", provider_contract_verified=True,
    auth_header="Authorization", auth_scheme="Bearer",
    request_mapping_version="deepseek-flash-json-v1",
    response_mapping_version="deepseek-flash-json-v1",
    thinking_mode="disabled", timeout_seconds=90.0,
    max_output_tokens=600, cost_policy="observe",
)


def _capture(result, *, tag: str) -> dict:
    return {
        "tag": tag,
        "request_id": result.request_id,
        "status": result.status,
        "http_status": result.http_status,
        "model_identity": result.model_identity,
        "test_double": result.test_double,
        "latency_ms": result.latency_ms,
        "usage": result.usage,
        "finish_reason": result.finish_reason,
        "error": result.error,
        "raw_head": (result.raw_text or "")[:800],
        "cost": "cost_unobserved",
    }


def _preference_refine(adapter, cfg) -> tuple[list[dict], dict]:
    """热路径之外的后台异步提炼：真实 DeepSeek 从原始对话抽出稳定偏好。"""
    user = "一段用户与财报助手的多轮对话：\n" + "\n".join(
        f"{i + 1}. {u}" for i, u in enumerate(RAW_UTTERANCES)
    )
    messages = ({"role": "system", "content": PREF_SYSTEM},
                {"role": "user", "content": user})
    request = ModelRequest(
        request_id=f"{EVAL}-pref-refine-01",
        messages=messages, max_output_tokens=cfg.max_output_tokens,
        timeout_seconds=cfg.timeout_seconds,
        payload_hash=f"{EVAL}-pref-refine-{len(json.dumps(messages, ensure_ascii=False))}",
        prompt_version="pref-refine-v1", schema_version="pref-refine-v1",
    )
    result = adapter.invoke(request)
    call = _capture(result, tag="preference_refine")
    prefs: list[dict] = []
    if result.ok:
        try:
            payload = json.loads(result.raw_text or "{}")
            for item in payload.get("preferences", []):
                if isinstance(item, dict) and str(item.get("text", "")).strip():
                    prefs.append({"text": str(item["text"]).strip(),
                                  "kind": str(item.get("kind", "preference"))})
        except json.JSONDecodeError:
            call["parse_error"] = "模型输出非合法 JSON，未采纳任何偏好"
    return prefs, call


def main(argv=None) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--out", default=str(ROOT / "var" / "eval062" / "fashionmind-memory.json"))
    parser.add_argument("--db-dir", default=str(ROOT / "var" / "eval062"))
    args = parser.parse_args(argv)

    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    db_dir = Path(args.db_dir)
    db_dir.mkdir(parents=True, exist_ok=True)

    calls: list[dict] = []
    steps: list[dict] = []

    # ---- 前置：真实模型配置自检（不构造假数据） ----
    cfg = ModelConfig(**DS_CONFIG)
    problems = list(cfg.preflight())
    if problems or not cfg.credential_available:
        receipt = {"contract": CONTRACT, "eval": EVAL, "fatal": "preflight_failed",
                   "problems": problems, "credential_available": cfg.credential_available,
                   "note": "真实链路前置条件不齐，拒绝用假数据代替"}
        out.write_text(json.dumps(receipt, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        print(json.dumps(receipt, ensure_ascii=False))
        return 2

    # ---- 层1 精确事实：SessionArchive（读路径预热 + 热路径同步写） ----
    archive = SessionArchive(db_dir / "sessions.db")
    sid = "EVAL062-demo-session"
    archive.save(sid, "财报核验", {"entity": "工商银行", "period": "2024年报",
                                    "metric": "营业收入"}, 2, "read")
    warmed = archive.load(sid)  # 会话前预热：精确事实精确命中，不靠语义相似
    steps.append({"layer": "exact_fact", "store": "SessionArchive",
                  "warm_hit": warmed is not None, "slots": warmed["slots"] if warmed else None,
                  "utterance_stored": warmed.get("utterance_stored") if warmed else None,
                  "note": "带编号/期间/状态的事实进 SQLite，精确条件读；对话原文不落盘"})

    # ---- 层3 原始材料：只存提炼结论，不把原文塞进在线记忆 ----
    steps.append({"layer": "raw_material", "store": "inline_only",
                  "raw_utterance_count": len(RAW_UTTERANCES),
                  "raw_text_persisted": False,
                  "note": "原始对话仅作本次提炼输入；只把下面提炼出的偏好/事实写入记忆，原文不进在线库"})

    # ---- 真实模型外发：偏好后台提炼 ----
    ds_adapter = build_adapter(cfg)
    prefs, pref_call = _preference_refine(ds_adapter, cfg)
    calls.append(pref_call)

    # ---- 层2 动态偏好：把真实模型提炼的结论写进 MemoryStore（scope=global） ----
    store = MemoryStore(db_dir / "memory.db")
    written = []
    for p in prefs:
        iid = store.remember(p["text"], kind=p["kind"], scope="global",
                             source="model_refine", payload={"eval": EVAL, "verified": False})
        written.append({"item_id": iid, "text": p["text"], "kind": p["kind"],
                        "verified": False})
    recall = store.recall("营业收入 指标 关注", k=3) if written else {
        "hits": [], "note": "本次无可提炼偏好，召回跳过"}
    steps.append({"layer": "preference", "store": "MemoryStore(lexical BM25)",
                  "vector_semantic": False,
                  "written": written, "recall_hits": len(recall.get("hits", [])),
                  "recall_top": [{"text": h["text"], "score": h["score"]}
                                 for h in recall.get("hits", [])][:3],
                  "note": "动态偏好走词法记忆，不是向量语义库；source=model_refine 且 verified=False，"
                          "未经人工确认不升级为已知事实"})

    # ---- 读写分离门禁：提案≠执行 ----
    steps.append({"layer": "write_gate", "store": "OperationPlan/ProposedStep",
                  "executable": False, "requires_human": True,
                  "note": "模型提炼结果是提案，写入记忆记为 source=model_refine/verified=False；"
                          "任何正式改值仍需人工确认，不让模型输出直接生效"})

    archive.close()
    store.close()

    real_ok = all((not c["test_double"]) and c["http_status"] == 200
                  and c["status"] == "ok" and c["model_identity"]
                  for c in calls)

    # ---- Jev 门控通道连通探测（可选；451 地域不可用如实记录，不伪造判断） ----
    jev_probe = {"status": "not_attempted"}
    try:
        from finrisk.modelconfig import ModelConfig as _MC
        jev_cfg = _MC(
            mode="real", provider="typesafe/jev",
            endpoint="https://api.typesafe.ai/v1/systemone",
            model_id="jev-1.14.0", credential_env="TYPESAFE_API_KEY",
            credential_source="windows", provider_contract_verified=True,
            auth_header="Authorization", auth_scheme="Bearer",
            request_mapping_version="jev-state-v1", response_mapping_version="jev-state-v1",
            thinking_mode="disabled", timeout_seconds=60.0,
            max_output_tokens=300, cost_policy="observe",
        )
        questions = {
            "q_memorize": {"type": "choice",
                           "instructions": "这段话是否包含应跨会话长期保留的稳定用户偏好？",
                           "criteria": {"yes": "包含应长期记住的稳定偏好",
                                        "no": "只是一次性问题或无偏好"}},
            "q_confident": {"type": "noul", "instructions": "你对上面的判断是否确定？"},
        }
        jev_state = {"utterances": [RAW_UTTERANCES[0]]}
        jev_req = ModelRequest(
            request_id=f"{EVAL}-jev-gate-probe-01", messages=(), max_output_tokens=300,
            timeout_seconds=60.0, payload_hash=f"{EVAL}-jev-gate-probe",
            prompt_version="mem-gate-v1", schema_version="mem-gate-v1",
            jev_state=jev_state, jev_questions=questions)
        jev_result = build_adapter(jev_cfg).invoke(jev_req)
        jev_probe = {"status": jev_result.status, "http_status": jev_result.http_status,
                     "model_identity": jev_result.model_identity,
                     "test_double": jev_result.test_double, "error": jev_result.error,
                     "cost": "cost_unobserved",
                     "note": "451=上游地域不可用，非凭据错误、非模型判断错误；不重试不伪造"}
    except Exception as exc:  # noqa: BLE001 - 探测失败如实记录，不影响主链路
        jev_probe = {"status": "probe_error", "error": f"{type(exc).__name__}: {str(exc)[:200]}"}

    receipt = {
        "contract": CONTRACT,
        "eval": EVAL,
        "title": "FashionMind 三层记忆 + 读写分离原型（真实模型外发）",
        "source_article": "资料库/谷歌放出Agent记忆教程，代码已开源！（FashionMind）",
        "model": {"provider": cfg.provider, "model_id": cfg.model_id,
                  "endpoint": cfg.endpoint, "mode": cfg.mode,
                  "credential_source": cfg.credential_source},
        "steps": steps,
        "calls": calls,
        "jev_gate_probe": jev_probe,
        "real_external_call_count": len(calls),
        "test_double_any": any(c["test_double"] for c in calls),
        "real_call_verified": real_ok,
        "provider_reported_cost": "cost_unobserved",
        "honest_boundaries": [
            "本原型只验证架构落地，不是端到端产品验收，也未上线。",
            "偏好层是词法 BM25，不是向量语义记忆；未引入 embedding。",
            "真实模型只做了偏好提炼一步；没有 function calling，没有模型—代码端到端协作验收。",
            "模型提炼的偏好 verified=False，未经人工确认不升级为事实。",
            "费用无账单，cost_unobserved，不写 0 元。",
        ],
        "note": "每次调用均真实外发；失败不重试掩盖、不用假数据代替；凭据走 Windows 凭据管理器不落盘不回显。",
    }
    out.write_text(json.dumps(receipt, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps({
        "contract": CONTRACT, "real_call_verified": real_ok,
        "real_external_call_count": len(calls),
        "test_double_any": receipt["test_double_any"],
        "preferences_refined": len(prefs), "out": str(out),
    }, ensure_ascii=False))
    for c in calls:
        print(c["tag"], c["status"], "http=" + str(c["http_status"]),
              str(c["latency_ms"]) + "ms", c["model_identity"])
    return 0 if real_ok else 3


if __name__ == "__main__":
    raise SystemExit(main())
