"""任务 C / EVAL-036：受限 AI 语义建议（逐断言支持度）。

责任边界（对着《Agent开发经》「模型决断、代码守界」）：

- 模型（Jev）只回答「这句话能否由这些资料支持」这一**受限语义判断**；
  它不生成解释、不改数字、不产生复核或发布资格。
- 代码只核对：工作区/任务归属、ASR 集合、来源成员资格、对象/期间/单位
  绑定、源文本定位、结构、有限长度、请求身份、版本和状态。
  代码不把「结构通过」写成「语义支持通过」。
- 语义支持的落点只有两个：**AI 建议**（本模块）或**明确的人审决定**
  （`explain.record_review()`）。二者分文件、分状态、互不回填。
- AI 建议独立保存在 `<db>.explanations/assertion-advice/<draft_id>.json`，
  绝不写入 `checks.human_decision`、`checks.semantic_support` 或人工
  `assertion_reviews`；草稿字节不被本模块改写。
- 复用既有 `ModelRequest` + `JevStateProvider` + `ModelRuntime` +
  工作区持久预算账本，不另写网络客户端，不绕开预算预占/对账。
  purpose / 角色 / provider / model ID / endpoint 全部由服务端决定。
- 只有**显式用户动作**（CLI 命令 / POST 接口 / 页面按钮）才会调用
  `request_advisory()`；普通查看、刷新、只读 `model-check`、off 状态
  一律零外发。Jev 不可用只记录故障，不静默改派 DeepSeek / HY4。
"""
from __future__ import annotations

import json
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .errors import AssertionReviewUnavailable, InvalidInput
from .modeladapter import (BudgetLedger, ModelRequest, ModelRuntime, STATUS_OK,
                           build_adapter)
from .modelconfig import ModelConfig
from .routing import (ModelRole, Purpose, RouteContext, RoutePolicy,
                      decide_route, load_policy, load_role_config,
                      resolve_dispatch_config)
from .service import Workspace

CONTRACT = "assertion-advisory-v1"
PURPOSE = Purpose.ASSERTION_REVIEW
PROMPT_VERSION = "jev-assertion-review-v1"
SCHEMA_VERSION = "jev-state-v1"     # 与 JevIntentDecider 同一已核实线协议

# 建议状态刻意与人工判定（supported / unsupported / uncertain）不同名，
# 防止任何视图把 AI 建议当成已复核结论。
ADVICE_STATUSES = frozenset({"supported_candidate", "unsupported_candidate",
                             "uncertain"})
CHOICE_TO_ADVICE = {"supported": "supported_candidate",
                    "unsupported": "unsupported_candidate",
                    "uncertain": "uncertain"}

CRITERIA = {
    "supported": "给定原文直接支持该断言：同一对象、同一期间、同一单位、"
                 "同一指标口径，且原文可定位；不靠推测或常识补齐。",
    "unsupported": "给定原文与断言矛盾，或对象／期间／单位／指标口径不一致，"
                   "或把单季与累计、把相关关系说成因果。",
    "uncertain": "给定资料不足以判断：只有检索候选而无披露原文、存在保留或"
                 "否定条件、信息缺口、或多条资料只能部分覆盖断言。",
}

MAX_ASSERTIONS = 64
MAX_ASSERTION_CHARS = 1000
MAX_SOURCE_CHARS = 2000
MAX_STATE_BYTES = 64 * 1024

FIXED_CODES = frozenset({
    "model_off", "route_blocked", "dispatch_config_unresolved",
    "unconfigured", "adapter_unavailable", "call_failed",
    "invalid_response", "advisory_binding_stale",
})
MANUAL_HINT = "AI 建议不可用；可继续手动核对原文并逐条作出人工判定。"

_PUBLIC_FIELDS = ("advisory_id", "status", "code", "reason", "role", "purpose",
                  "model_identity", "request_id", "binding", "basis_hash",
                  "at", "items", "code_checks", "call", "diagnostic", "note",
                  "previous_available")


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _sha(text: str) -> str:
    from . import explain
    return explain._sha(text)


def _j(obj) -> str:
    from . import explain
    return explain._j(obj)


def _path(ws: Workspace, draft_id: str) -> Path:
    from . import explain
    return explain._record_path(ws, "assertion-advice", draft_id)


def _load(ws: Workspace, draft_id: str) -> dict | None:
    p = _path(ws, draft_id)
    try:
        raw = json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if (not isinstance(raw, dict) or raw.get("contract") != CONTRACT
            or raw.get("draft_id") != draft_id
            or not isinstance(raw.get("records"), list)):
        return None
    return raw


def _store(ws: Workspace, record: dict) -> None:
    from . import explain
    raw = _load(ws, record["draft_id"]) or {
        "contract": CONTRACT, "draft_id": record["draft_id"], "records": []}
    raw["records"].append(record)
    raw["current"] = record["advisory_id"]
    explain._atomic_json(_path(ws, record["draft_id"]), raw)


def _public(record: dict | None) -> dict | None:
    if record is None:
        return None
    return {k: record[k] for k in _PUBLIC_FIELDS if k in record}


def advisory_for_view(ws: Workspace, d: dict) -> dict | None:
    """只读视图投影：仅返回与本版 binding / basis_hash 一致的最新一条建议。

    本函数在 GET /api/explanation 与 CLI explain-view 上被调用，**不派发**
    任何请求。找不到记录时返回 None，绝不合成「模型未建议」这样的结论。
    """
    from . import explain
    material = explain._assertion_material(d)
    if not material.valid:
        return {"status": "unavailable", "code": "assertion_review_unavailable",
                "items": {}, "role": "jev", "purpose": PURPOSE.value,
                "note": MANUAL_HINT}
    review = explain._semantic_review_view(d)
    if review is None:
        return {"status": "unavailable", "code": "assertion_review_unavailable",
                "items": {}, "role": "jev", "purpose": PURPOSE.value,
                "note": MANUAL_HINT}
    raw = _load(ws, d["draft_id"])
    if raw is None:
        return None
    matched = [r for r in raw["records"]
               if isinstance(r, dict) and r.get("binding") == review["binding"]
               and r.get("basis_hash") == d.get("basis_hash")]
    if not matched:
        return {"status": "unavailable", "code": "advisory_binding_stale",
                "items": {}, "role": "jev", "purpose": PURPOSE.value,
                "binding": review["binding"],
                "note": "已有建议绑定的草稿版本与当前不符；" + MANUAL_HINT}
    latest = _public(matched[-1])
    if latest["status"] != "available":
        prior = [r for r in matched if r.get("status") == "available"]
        if prior:
            # 后续请求失败不抹掉此前已取得的建议；两者分别标明时间与状态。
            p = _public(prior[-1])
            latest["previous_available"] = {
                "advisory_id": p["advisory_id"], "at": p["at"],
                "items": p["items"], "model_identity": p["model_identity"]}
    return latest


# --------------------------------------------------------------------------- #
# 代码侧核对：只核对可机械验证的事实，不判断语义
# --------------------------------------------------------------------------- #
def _source_row(row: dict, kind: str, id_key: str) -> dict:
    """把冻结来源投影成可发给模型的最小定位材料（不含多余业务字段）。"""
    text = ""
    for key in ("quote", "snippet", "text", "raw"):
        if isinstance(row.get(key), str) and row[key].strip():
            text = row[key][:MAX_SOURCE_CHARS]
            break
    if not text and isinstance(row.get("selected_cells"), list):
        text = " · ".join(
            str(c.get("raw_value_str") or c.get("normalized_value") or "")
            for c in row["selected_cells"] if isinstance(c, dict))[:MAX_SOURCE_CHARS]
    return {
        "source_id": row[id_key], "kind": kind, "text": text,
        "locator": {k: row[k] for k in ("page", "section_title", "section",
                                        "locator_hint", "chunk_id")
                    if k in row},
        "document_version": row.get("document_version"),
        "quote_sha256": row.get("quote_sha256"),
        "doc_id": row.get("doc_id") or row.get("doc_key"),
        "source_file": row.get("source_file") or row.get("corpus_id"),
    }


def build_packet(ws: Workspace, d: dict, review: dict) -> tuple[dict, dict, dict]:
    """冻结本版断言与原文；任一代码侧核对失败即拒绝派发（fail-closed）。"""
    from . import explain
    if d.get("workspace_id") != explain.workspace_id(ws):
        raise InvalidInput("草稿不属于当前工作区，拒绝请求 AI 语义建议")
    if d.get("status") != explain.DRAFT_GENERATED:
        raise InvalidInput("仅 generated 草稿可以请求 AI 语义建议")
    if d.get("presentation_contract") != explain.REFERENCE_MEASURES_CONTRACT:
        raise InvalidInput("历史草稿缺少逐项数值绑定，请重新生成后再请求建议")
    checks = d.get("checks")
    if not isinstance(checks, dict):
        raise InvalidInput("草稿校验记录格式异常，拒绝请求 AI 语义建议")

    assertions = review["assertions"]
    sources_by_item = review["sources_by_item"]
    if not assertions or len(assertions) > MAX_ASSERTIONS:
        raise InvalidInput(f"断言数量超出受限请求上限（1..{MAX_ASSERTIONS}）")
    ids = [r["assertion_id"] for r in assertions]
    if len(set(ids)) != len(ids) or not all(isinstance(i, str) and i for i in ids):
        raise InvalidInput("ASR 集合存在重复或非法 ID，拒绝派发")

    item_by_id = {it["item_id"]: it for it in d["items"]}
    packet_assertions: list[dict] = []
    questions: dict[str, dict] = {}
    for row in assertions:
        iid = row["item_id"]
        item = item_by_id.get(iid)
        if not isinstance(item, dict):
            raise InvalidInput("断言所属解释项不存在，拒绝派发")
        text = row["text"]
        if not isinstance(text, str) or not text.strip() or len(text) > MAX_ASSERTION_CHARS:
            raise InvalidInput("断言文本为空或超出有限长度，拒绝派发")
        primary = list(row["primary_refs"])
        candidates = list(row["candidate_refs"])
        material = sources_by_item.get(iid)
        if not isinstance(material, dict):
            raise InvalidInput("断言原文材料缺失，拒绝派发")
        primary_source_ids = {r["evidence_id"] for r in material["evidence"]}
        candidate_ids = {r["candidate_id"] for r in material["candidates"]}
        # 来源成员资格：primary_refs 含事实/计算引用（数值绑定）与证据 ID；
        # candidate_refs 只能来自检索候选。二者都必须在本版冻结材料内，
        # 不允许模型或前端另指一份来源。
        known = (primary_source_ids | candidate_ids
                 | set(item.get("fact_refs", [])) | set(item.get("calc_refs", [])))
        declared = set(primary) | set(candidates)
        if not declared or (declared - known) or (set(candidates) - candidate_ids):
            raise InvalidInput("断言引用不属于本版冻结的原文来源，拒绝派发")

        # 对象 / 期间 / 单位绑定：必须来自服务端 reference_measures，
        # 不接受模型或前端声称的口径。
        measures = item.get("reference_measures")
        if not isinstance(measures, list) or not measures:
            raise InvalidInput("解释项缺少对象/期间/单位绑定，拒绝派发")
        for m in measures:
            if (not isinstance(m, dict) or not isinstance(m.get("ref_id"), str)
                    or not isinstance(m.get("unit_code"), str)
                    or not m.get("period_start") or not m.get("period_end")
                    or not m.get("entity_id")):
                raise InvalidInput("数值绑定的对象/期间/单位字段不完整，拒绝派发")
            if m["ref_id"] not in set(item.get("fact_refs", [])) | set(item.get("calc_refs", [])):
                raise InvalidInput("数值绑定引用不属于该解释项，拒绝派发")

        # 源文本定位：每条资料都要有可回读的文本与定位信息。
        src_rows = [_source_row(r, "primary", "evidence_id")
                    for r in material["evidence"]]
        src_rows += [_source_row(r, "candidate", "candidate_id")
                     for r in material["candidates"]]
        for src in src_rows:
            if not src["text"].strip() or not src["locator"]:
                raise InvalidInput("原文缺少可回读文本或定位信息，拒绝派发")
        source_refs = sorted(primary_source_ids | candidate_ids)
        packet_assertions.append({
            "assertion_id": row["assertion_id"], "item_id": iid,
            "field": row["field"], "text": text,
            "binding": {
                "entity_id": item.get("entity_id"),
                "period": item.get("period"), "unit_code": item.get("unit_code"),
                "reference_measures": [
                    {k: m.get(k) for k in ("ref_id", "revision_id", "evidence_id",
                                           "label", "entity_id", "unit_code",
                                           "period_start", "period_end", "comparison")}
                    for m in measures],
            },
            "primary_refs": primary, "candidate_refs": candidates,
            "sources": src_rows,
            "source_refs": source_refs,
            "primary_source_ids": sorted(primary_source_ids),
            "candidate_ids": sorted(candidate_ids),
            "source_binding": _sha(_j(src_rows)),
        })
        questions[row["assertion_id"]] = {
            "type": "choice",
            "instructions": (
                "只依据本条断言给出的原文与口径，判断「这句话能否由这些资料支持」。"
                "不要使用外部知识，不要推断原因，不要生成新结论。"
                f"断言：{text}"),
            "criteria": dict(CRITERIA),
        }

    state = {
        "contract": CONTRACT, "workspace_id": d["workspace_id"],
        "task_id": d["task_id"], "draft_id": d["draft_id"],
        "basis_hash": d["basis_hash"], "binding": review["binding"],
        "prompt_version": PROMPT_VERSION, "schema_version": SCHEMA_VERSION,
        "assertions": packet_assertions,
        "note": "同一 state 的多个判断打包进一次请求；语义判断由模型给出，"
                "代码只负责身份、集合、绑定与结构核对。",
    }
    size = len(json.dumps(state, ensure_ascii=False).encode("utf-8"))
    if size > MAX_STATE_BYTES:
        raise InvalidInput(f"受限请求包超过 {MAX_STATE_BYTES} 字节，拒绝派发")
    from .providers import validate_jev_questions
    if (bad := validate_jev_questions(questions)) is not None:
        raise InvalidInput(f"Jev 问题集合法性校验失败：{bad}")
    code_checks = {
        "workspace_task_ownership": True,
        "assertion_set_size": len(ids),
        "asr_set_complete": True,
        "source_membership": True,
        "object_period_unit_binding": True,
        "source_locator": True,
        "structure": True,
        "packet_bytes": size,
        "request_identity": True,
        "version_status": True,
        "semantic_judgement_by": "model_advisory_only",
    }
    return state, questions, code_checks


# --------------------------------------------------------------------------- #
# 建议记录
# --------------------------------------------------------------------------- #
def _record(*, d: dict, binding: str, status: str, code: str, reason: str,
            code_checks: dict | None, call: dict | None,
            items: dict, diagnostic: dict | None = None,
            model_identity: str = "", request_id: str = "") -> dict:
    return {
        "advisory_id": "ASRA-" + uuid.uuid4().hex[:24],
        "contract": CONTRACT, "draft_id": d["draft_id"],
        "task_id": d["task_id"], "workspace_id": d["workspace_id"],
        "basis_hash": d["basis_hash"], "binding": binding,
        "status": status, "code": code, "reason": reason,
        "role": ModelRole.JEV.value, "purpose": PURPOSE.value,
        "model_identity": model_identity, "request_id": request_id,
        "at": _now(), "items": items,
        "code_checks": code_checks or {}, "call": call or {},
        "diagnostic": diagnostic or {},
        "note": "AI 受限语义建议，不是语义复核结论；不写入 human_decision、"
                "semantic_support 或人工 assertion_reviews。" + MANUAL_HINT,
    }


def _call_summary(result, record) -> dict:
    return {
        "request_id": record.request_id, "called_at": record.called_at,
        "model_identity": record.model_identity, "status": record.status,
        "latency_ms": record.latency_ms, "usage": record.usage,
        "http_status": record.http_status, "mode": record.mode,
        "test_double": record.test_double, "error": record.error,
        "role": record.role,
        "finished": getattr(result, "status", ""),
    }


def _parse_answers(raw_text: str, assertion_ids: set[str]) -> dict:
    """解析 JevStateProvider 归一化后的 answers；结构不符一律 fail-closed。"""
    try:
        payload = json.loads(raw_text)
    except (ValueError, TypeError):
        raise InvalidInput("Jev 响应不是合法 JSON") from None
    if not isinstance(payload, dict) or not isinstance(payload.get("answers"), dict):
        raise InvalidInput("Jev 响应缺少按 question_id 组织的 answers")
    answers = payload["answers"]
    if set(answers) != assertion_ids:
        raise InvalidInput("Jev 返回的 ASR 集合与请求不一致（缺项或多项）")
    out: dict[str, dict] = {}
    for aid, answer in answers.items():
        if not isinstance(answer, dict) or answer.get("type") != "choice":
            raise InvalidInput(f"{aid}: 答案不是声明的 choice 类型")
        choice = answer.get("choice")
        if answer.get("status") != "ok" or choice not in CRITERIA:
            out[aid] = {"status": "uncertain",
                        "reason": f"该判断未解决：{answer.get('reason') or '答案结构不完整'}",
                        "confidence_provider_returned": answer.get("confidence_provider_returned")}
            continue
        out[aid] = {
            "status": CHOICE_TO_ADVICE[choice], "choice": choice,
            "selected_probability": answer.get("selected_probability"),
            "confidence_provider_returned": answer.get("confidence_provider_returned"),
            "reason": "模型受限判断（非人工结论）",
        }
    return out


def request_advisory(ws: Workspace, *, draft_id: str,
                     task_id: str | None = None,
                     expect_assertions: str = "",
                     config: ModelConfig | None = None,
                     policy: RoutePolicy | None = None,
                     runtime: ModelRuntime | None = None,
                     adapter_factory=None) -> dict:
    """显式用户动作才可调用：向 Jev 请求逐断言受限语义建议。

    `config` / `runtime` / `adapter_factory` 只给离线测试注入替身；HTTP 入口
    不接受这些参数，也不接受 provider / endpoint / model ID / role。
    """
    from . import explain
    d = explain.load_draft(ws, draft_id)
    if d is None:
        raise InvalidInput(f"草稿不存在或不属于当前工作区：{draft_id}")
    if task_id is not None and d.get("task_id") != task_id:
        raise InvalidInput("草稿不属于请求的任务，拒绝请求 AI 语义建议")
    material = explain._assertion_material(d)
    if not material.valid:
        raise AssertionReviewUnavailable()
    review = explain._semantic_review_view(d)
    if review is None:
        raise AssertionReviewUnavailable()
    binding = review["binding"]
    if expect_assertions != binding:
        raise InvalidInput("逐断言审阅依据已变化，请刷新草稿后再请求 AI 建议")
    # 提交时重核当前依据：草稿一旦过期，不能拿旧材料去问模型。
    if explain.compute_basis_hash(ws, d["task_id"]) != d.get("basis_hash"):
        raise InvalidInput("任务当前依据已变化，请刷新草稿后再请求 AI 建议")

    state, questions, code_checks = build_packet(ws, d, review)
    pol = policy or load_policy()
    cfg = config or load_role_config(ModelRole.JEV, policy=pol)
    identity = f"{cfg.provider}/{cfg.model_id or 'unset'}"
    assertion_ids = {r["assertion_id"] for r in review["assertions"]}

    def view_result() -> dict:
        """统一走只读投影，保证返回值与页面回读一致（含 previous_available）。"""
        return advisory_for_view(ws, d)

    def unavailable(code: str, reason: str, *, diagnostic=None,
                    request_id: str = "", call=None) -> dict:
        rec = _record(d=d, binding=binding, status="unavailable", code=code,
                      reason=reason, code_checks=code_checks,
                      call=call, items={}, diagnostic=dict(diagnostic or {}),
                      model_identity=identity, request_id=request_id)
        _store(ws, rec)
        return view_result()

    if cfg.is_off:
        return unavailable("model_off",
                           "Jev 角色处于 off：未发起任何调用（外发 0 次）。" + MANUAL_HINT)
    route = decide_route(RouteContext(
        mode=cfg.mode, provider=cfg.provider if cfg.is_real else "",
        strategy=pol.strategy, purpose=PURPOSE,
        evidence_ready=True, task_id=d["task_id"]), pol)
    if route.blocks_real_call or route.role is not ModelRole.JEV:
        # 门禁不放行只如实记录故障，绝不改派 DeepSeek / HY4。
        return unavailable("route_blocked",
                           f"路由门禁未放行 Jev（{route.reason}）；不外发、不改派其他角色。"
                           + MANUAL_HINT,
                           diagnostic={"gates": list(route.gates),
                                       "decided_role": route.role.value})
    if cfg.is_real:
        cfg2, problems = resolve_dispatch_config(cfg, route, pol)
        if problems:
            return unavailable("dispatch_config_unresolved",
                               "路由决定 → 配置核对失败，未发起调用；" + MANUAL_HINT,
                               diagnostic={"problems": list(problems)})
        cfg = cfg2
        missing = list(cfg.preflight())
        if missing:
            return unavailable("unconfigured",
                               "真实调用前置条件不齐，未发起调用；" + MANUAL_HINT,
                               diagnostic={"missing": missing})
        identity = f"{cfg.provider}/{cfg.model_id}"

    request_id = "REQ-ASR-" + uuid.uuid4().hex
    payload_hash = _sha(_j({"state": state, "questions": questions}))
    req = ModelRequest(
        request_id=request_id, messages=(),
        max_output_tokens=cfg.max_output_tokens,
        timeout_seconds=cfg.timeout_seconds, payload_hash=payload_hash,
        prompt_version=PROMPT_VERSION, schema_version=SCHEMA_VERSION,
        task_id=d["task_id"], jev_state=state, jev_questions=questions)
    # 请求身份复核：代码侧只核对身份与集合，不碰语义。
    if (set(req.jev_questions) != assertion_ids
            or req.payload_hash != payload_hash
            or req.task_id != d["task_id"]
            or not req.request_id.startswith("REQ-ASR-")):
        raise InvalidInput("请求身份或 ASR 集合核对失败，拒绝派发")

    if runtime is None:
        try:
            adapter = (adapter_factory(cfg) if adapter_factory is not None
                       else build_adapter(cfg))
            runtime = ModelRuntime(
                cfg, adapter,
                log_path=Path(explain._root(ws)) / "assertion-advice-calls.jsonl",
                budget=BudgetLedger.load(explain._root(ws) / "budget.json"),
                workspace_budget=pol.workspace_budget())
        except Exception as exc:                       # noqa: BLE001
            return unavailable("adapter_unavailable",
                               f"Jev 适配器构造失败：{exc}；" + MANUAL_HINT)
    result, rec = runtime.invoke(req)
    call = _call_summary(result, rec)
    if result.status != STATUS_OK or not result.raw_text:
        return unavailable("call_failed",
                           f"Jev 建议未成功（{result.status}）："
                           f"{result.error or '未返回内容'}；" + MANUAL_HINT,
                           diagnostic={"http_status": result.http_status,
                                       "error": result.error},
                           request_id=request_id, call=call)
    try:
        items = _parse_answers(result.raw_text, assertion_ids)
    except InvalidInput as exc:
        rec = _record(d=d, binding=binding, status="invalid", code="invalid_response",
                      reason=f"{exc}；" + MANUAL_HINT,
                      code_checks=code_checks, call=call, items={},
                      request_id=request_id, model_identity=call["model_identity"])
        _store(ws, rec)
        return view_result()

    # 来源成员资格/绑定复核：AI 建议只绑定本版冻结的原文集合，
    # 不支持的与待核实的条目绝不混入「有支持」区。
    for aid, entry in items.items():
        row = next(r for r in state["assertions"] if r["assertion_id"] == aid)
        entry["source_refs"] = row["source_refs"]
        entry["source_binding"] = row["source_binding"]
        if (entry["status"] == "supported_candidate"
                and not row["primary_source_ids"]):
            # 结构边界：只有检索候选、没有披露原文时，不把「有支持建议」
            # 留在已支持区。它不是语义判断，只是禁止越权绑定。
            entry["status"] = "uncertain"
            entry["reason"] = "仅检索候选、无披露原文可定位，按待核实处理"
    rec = _record(d=d, binding=binding, status="available", code="ok",
                  reason="受限语义建议已返回；仍需真人逐条核对原文后作出人工判定。",
                  code_checks=code_checks, call=call, items=items,
                  request_id=request_id, model_identity=call["model_identity"])
    _store(ws, rec)
    return view_result()
