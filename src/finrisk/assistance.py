"""Task-based three-model coordination; only read views and explanation drafts.

Jev proposes intent/depth/target, code resolves the permitted role and the
**object scope**, DeepSeek or HY4 explains the same trusted, scoped input.
No fact edits, review decisions, or exports.
"""
from __future__ import annotations

import math
import uuid
from contextlib import nullcontext
from dataclasses import replace
from typing import Mapping

from . import actions, api, explain
from . import scope as scope_mod
from . import triage as triage_mod
from .errors import InvalidInput, VersionConflict
from .explainprompt import CORRECTION_POLICY_ID, correction_feedback
from .intent import ALL_CAPABILITIES
from .routing import ModelRole, Purpose, RouteContext, load_policy, load_role_config

MODES = ("auto", "daily", "deep")
DEPTH_THRESHOLD = 0.80  # development guard, not calibrated model accuracy
#: 截断后单次纠正允许抬到的输出预算上限（token）。只是"把额度补够"，
#: 不改变契约、不改变材料、不切换模型；到顶仍截断就如实保留失败。
_MAX_OUTPUT_TOKENS_AFTER_ESCALATION = 16000
#: 语义判定**能力本身不存在**的诊断来源。仅这两种才允许走「已声明的确定性
#: 默认」；provider 故障与 semantic 不确定仍须如实要求澄清，不能拿默认值
#: 掩盖一次真实失败。
INTENT_FALLBACK_SOURCES = frozenset({"config", "policy"})


def _live_refs(registry) -> dict:
    return {r.ref_id: {"kind": r.kind, "revision_no": r.revision_no,
                       "short": r.short} for r in registry}


def generation_diagnostic(view: dict) -> dict:
    """生成阶段独立诊断；不把意图阶段的成功当作生成成功。"""
    state = str(view.get("status") or "unknown")
    failure = view.get("failure") or {}
    status = str(failure.get("status") or state)
    call = view.get("call") or {}
    if status == "disabled":
        source, message = "config", "该生成通道本次关闭，未发起模型调用，未生成解释。"
    elif status == "unavailable":
        source, message = "config", "该生成通道配置不可用，未生成解释。"
    elif state == "stale":
        source, message = "context", "依据已变化，解释失效，需重新核对。"
    elif state == "cancelled" or status == "cancelled":
        source, message = "policy", "请求已取消，未采纳迟到结果。"
    elif status in ("invalid_model_output", "invalid_format", "length", "content_filter"):
        source = "output"
        message = {"invalid_model_output": "本次输出未通过内容或引用检查，未生成可用解释。",
                   "invalid_format": "本次输出格式无效，未生成可用解释。",
                   "length": "本次输出被截断，未生成可用解释。",
                   "content_filter": "本次输出被内容过滤，未生成可用解释。"}[status]
    elif state == "generated":
        source, message = "ok", "解释草稿已生成，仍需证据核验和人工复核。"
    elif status in ("routing_blocked", "identity_conflict", "dispatch_config_unresolved", "budget_exceeded", "evidence_rework"):
        source, message = "policy", "本次请求被本地门禁拦截，未生成解释。"
    elif status in ("auth_failed", "rate_limited", "timeout", "upstream_error"):
        source = "provider"
        message = {"auth_failed": "生成服务鉴权失败，未生成解释。",
                   "rate_limited": "生成服务限流，未生成解释。",
                   "timeout": "生成服务超时，本次结果需核对。",
                   "upstream_error": "生成服务本次不可用，未生成解释。"}[status]
    else:
        source, message = "provider", "本次生成未成功，请查看具体诊断。"
    http = call.get("http_status")
    if type(http) is not int or http <= 0:
        http = None
    return {"stage": "generation", "source": source, "status": status,
            "http_status": http, "model_identity": str(call.get("model_identity") or ""),
            "request_id": call.get("request_id"), "test_double": bool(call.get("test_double", False)),
            "safe_message": message}


def _explicit_resolved(ws, task, registry, arg):
    """结构化显式范围（CLI/HTTP）：与自动入口共用同一份代码校验。"""
    if isinstance(arg, str):
        text = arg.strip()
        if text.startswith("refs:"):
            data = {"kind": "refs", "refs": [x for x in text[5:].split(",") if x]}
        else:
            data = {"kind": text}
    elif isinstance(arg, Mapping):
        data = dict(arg)
    else:
        return scope_mod.ResolvedScope(
            kind="unresolved", task_id=task.task_id,
            reason="范围参数必须是 all 或 refs:<对象ID列表>")
    kind = str(data.get("kind") or "")
    return scope_mod.explicit_scope(
        task_id=task.task_id, task_version=ws.store.tasks.version(task.task_id),
        refs=registry, requested=tuple(str(x) for x in (data.get("refs") or ())),
        live_refs=_live_refs(registry), kind=kind)


def explicit_scope_for(ws, task, arg):
    """公开入口：把 `all` / `refs:<对象ID, …>` 解析成代码裁定的 ResolvedScope。

    与自动入口共用 `scope.explicit_scope` 的成员资格、类型与清单指纹校验；
    CLI 的 `explain-generate --scope` 走这里，避免另写一套范围解析。
    """
    registry = actions.referable_registry(ws, task.task_id)
    return _explicit_resolved(ws, task, registry, arg)


def prepare_response(ws, *, task_id: str, mode: str = "auto", utterance: str = "",
                     focus=(), recent_turns=(), critical_section=None,
                     scope=None, view_binding=None, request_id=None):
    """Return (prepared network generation, response envelope).

    May call Jev without holding a global HTTP lock. Recheck the full task basis
    after triage; final generation also uses the existing return-time basis gate.
    Phase 4H T1: the resolved object scope is carried into BOTH the read view and
    the model input; an unresolved target returns a specific clarification.
    """
    if mode not in MODES:
        raise InvalidInput("处理方式必须是auto/daily/deep")
    if not isinstance(utterance, str) or len(utterance) > 4000:
        raise InvalidInput("请求必须是至多4000字的文本")
    # 与页面任务视图同一套注册表和依据，在首次意图外发前验证。
    # 旧调用方未传绑定时保持原协议；传入则必须完整且匹配。
    with critical_section if critical_section is not None else nullcontext():
        ws.store.conn.execute("BEGIN")
        try:
            task = ws.store.tasks.get(task_id)
            basis = explain.compute_basis_hash(ws, task_id)
            registry = actions.referable_registry(ws, task_id)
            task_version = ws.store.tasks.version(task_id)
            if view_binding is not None:
                if (not isinstance(view_binding, dict)
                        or type(view_binding.get("task_version")) is not int
                        or not isinstance(view_binding.get("registry_hash"), str)
                        or not isinstance(view_binding.get("basis_hash"), str)):
                    raise InvalidInput("页面清单绑定不完整")
                actual_hash = scope_mod.registry_fingerprint(task_id, task_version, registry)
                if (view_binding["task_version"] != task_version
                        or view_binding["registry_hash"] != actual_hash
                        or view_binding["basis_hash"] != basis):
                    raise VersionConflict("页面所见任务或对象清单已变化，请刷新并重新确认")
                if "view_digest" in view_binding:
                    if not isinstance(view_binding["view_digest"], str):
                        raise InvalidInput("页面视图摘要必须是字符串")
                    if view_binding["view_digest"] != api.task_view(ws, task)["view_digest"]:
                        raise VersionConflict("页面所见复核或产物状态已变化，请重新核对")
        finally:
            ws.store.conn.execute("ROLLBACK")
    envelope = {"status": "pending", "mode": mode, "task_id": task_id,
                "selected_role": None, "intent": None, "draft": None,
                "resolved_scope": None, "business_actions_executed": False,
                "triage_diagnostic": None,
                "note": "只读取当前材料或生成待复核草稿，不改事实、计算、复核及发布资格"}

    def _diagnostic(source: str, status: str, **overrides) -> dict:
        """沿用本次 intent 的可信字段，只按本次责任来源覆盖分类。"""
        base = dict(envelope.get("triage_diagnostic") or {})
        return triage_mod.make(
            source=source, status=status,
            http_status=overrides.get("http_status", base.get("http_status")),
            model_identity=overrides.get("model_identity",
                                         base.get("model_identity", "")),
            request_id=overrides.get("request_id", base.get("request_id")),
            test_double=overrides.get("test_double",
                                      bool(base.get("test_double", False))),
            safe_message=overrides.get("safe_message"))

    def _safe_message(diag: dict) -> str:
        return str(diag.get("safe_message") or "") + "；未生成解释或修改数据"
    selected = "deep" if mode == "deep" else "daily"
    resolved = None

    if mode == "auto":
        if not utterance.strip():
            raise InvalidInput("自然语言入口需要填写请求")
        intent = actions.decide_intent(ws, task_id=task_id, utterance=utterance,
            recent_turns=recent_turns, allowed=ALL_CAPABILITIES,
            include_depth=True, registry=registry)
        envelope["intent"] = intent
        # I1：诊断取自本次 decide_intent 结果，不读历史回执，不拿历史成功
        # 冒充当前在线。判据不足时页面文案与诊断来源一一对应。
        envelope["triage_diagnostic"] = (
            dict(intent.get("triage_diagnostic") or {})
            or triage_mod.semantic(status="unknown"))
        if basis != explain.compute_basis_hash(ws, task_id):
            return None, {**envelope, "status": "stale",
                          "triage_diagnostic": _diagnostic("context", "basis_changed"),
                          "message": "判断期间依据变化，请基于当前材料重新请求"}
        decision = intent.get("decision") or {}
        shape = intent.get("context_shape") or {}
        steps = (intent.get("plan") or {}).get("steps") or []
        if shape.get("truncations") or shape.get("degraded"):
            envelope["triage_diagnostic"] = _diagnostic("context", "context_degraded")
        if intent.get("status") != "candidate" or shape.get("truncations") \
                or shape.get("degraded") or len(steps) != 1:
            diag = envelope["triage_diagnostic"]
            if diag.get("source") == "ok":
                diag = _diagnostic("semantic", "plan_unclear")
                envelope["triage_diagnostic"] = diag
            if (intent.get("status") != "candidate"
                    and str(diag.get("source") or "") in INTENT_FALLBACK_SOURCES):
                # 语义判定能力本次**不存在**（未配置 / 被本地策略关闭）：不猜
                # 语义、不做关键词路由，改用已声明的确定性默认——全部对象 +
                # 日常解释——并在响应里显式标注「本次未经语义判定」。能力存在
                # 但本次失败（provider/semantic）不走此路，仍如实要求澄清。
                envelope["triage_diagnostic"] = diag
                resolved = scope_mod.explicit_scope(
                    task_id=task_id, task_version=task_version, refs=registry,
                    requested=(), live_refs=_live_refs(registry), kind="all")
                if not resolved.usable:
                    return None, {**envelope, "status": "needs_clarification",
                                  "resolved_scope": resolved.as_dict(),
                                  "message": "本次未启用语义判定，且全部对象范围"
                                             "校验未通过：" + resolved.reason}
                envelope["intent_fallback"] = {
                    "applied": True,
                    "source": diag.get("source"),
                    "status": diag.get("status"),
                    "default_scope": "all",
                    "default_depth": "daily",
                    "label": triage_mod.label(diag),
                    "note": "语义判定能力本次不可用：按全部对象生成日常解释；"
                            "未做关键词猜测，未修改任何事实、计算、复核或发布状态",
                }
                envelope["resolved_scope"] = resolved.as_dict()
                envelope["note"] = ("本次未启用自动语义判定（"
                                    + triage_mod.label(diag)
                                    + "）：已按全部对象生成日常解释，未修改任何事实、"
                                      "计算、复核记录或发布资格")
                selected = "daily"
            else:
                return None, {**envelope, "status": "needs_clarification",
                              "triage_diagnostic": diag,
                              "message": _safe_message(diag)}
        else:
            kind = steps[0].get("kind")
            if kind not in ("explain", "read"):
                diag = _diagnostic("semantic", "human_action_required",
                    safe_message="已识别操作请求；请到原有事实修订、重算、复核或导出入口确认，模型不代替执行")
                return None, {**envelope, "status": "human_action_required",
                              "triage_diagnostic": diag, "message": diag["safe_message"]}
            target = scope_mod.TargetAnswer.from_dict(
                decision.get("target_scope") or {}, registry)
            resolved = scope_mod.resolve_scope(
                task_id=task_id, task_version=task_version, refs=registry,
                answer=target, live_refs=_live_refs(registry))
            if not resolved.usable:
                diag = _diagnostic("semantic", "target_unresolved",
                    safe_message="对象范围无法可靠消歧，未返回全部事实：" + resolved.reason
                                 + "。请点名指标或本次列表中的序号，或明确说明要看全部")
                return None, {**envelope, "status": "needs_clarification",
                              "resolved_scope": resolved.as_dict(),
                              "triage_diagnostic": diag,
                              "message": diag["safe_message"]}
            envelope["resolved_scope"] = resolved.as_dict()
            if kind == "read":
                rows = api.fact_rows(ws, task, fact_ids=resolved.requested_refs)
                return None, {**envelope, "status": "read", "selected_role": "jev",
                    "data": {"task": api.task_summary(ws, task), "facts": rows,
                             "resolved_scope": resolved.as_dict()},
                    "message": f"已按范围（{resolved.kind}，{len(rows)} 条）读取当前任务事实；没有调用生成模型"}
            depth = decision.get("analysis_depth") or {}
            probability = depth.get("probability")
            if (depth.get("choice") not in ("daily", "deep")
                    or type(probability) not in (int, float) or not math.isfinite(probability)
                    or not DEPTH_THRESHOLD <= probability <= 1):
                diag = _diagnostic("semantic", "depth_unresolved",
                    safe_message="解释深度判断不明确，请选择日常解释或深入分析；不靠关键词强行路由")
                return None, {**envelope, "status": "needs_clarification",
                              "triage_diagnostic": diag, "message": diag["safe_message"]}
            selected = depth["choice"]
    else:
        # 显式模式不经 Jev：诊断标为 ok/explicit_mode，页面不显示故障来源，
        # 也不把「本次未调用自动理解」写成服务故障或语义不清。
        envelope["triage_diagnostic"] = triage_mod.make(
            source="ok", status="explicit_mode", safe_message="")
        # 显式按钮/结构化参数不解析自然语言；refs 走同一代码校验，all 明示整任务。
        resolved = (_explicit_resolved(ws, task, registry, scope)
                    if scope is not None else
                    scope_mod.explicit_scope(
                        task_id=task_id, task_version=task_version, refs=registry,
                        requested=(), live_refs=_live_refs(registry), kind="all"))
        if not resolved.usable:
            diag = _diagnostic("semantic", "scope_unresolved",
                safe_message="对象范围校验未通过，未生成解释：" + resolved.reason)
            return None, {**envelope, "status": "needs_clarification",
                          "resolved_scope": resolved.as_dict(),
                          "triage_diagnostic": diag,
                          "message": diag["safe_message"]}
        envelope["resolved_scope"] = resolved.as_dict()

    role = ModelRole.HY4 if selected == "deep" else ModelRole.DEEPSEEK
    policy = load_policy()
    cfg = load_role_config(role, policy=policy)
    envelope.update(selected_role=role.value,
        assignment_reason="多证据综合/竞争假设或用户指定深入分析" if selected == "deep" else "日常解释/摘要")
    requested_focus = tuple(str(f) for f in focus)
    if utterance.strip():
        requested_focus += (utterance.strip(),)
    with critical_section if critical_section is not None else nullcontext():
        if basis != explain.compute_basis_hash(ws, task_id):
            return None, {**envelope, "status": "stale",
                          "triage_diagnostic": _diagnostic("context", "basis_changed"),
                          "message": "分派前依据变化，请重新请求"}
        material = explain.build_explanation_input(ws, task_id, scope=resolved).payload
        # 与模型实际可见材料同源的权威范围（依赖补入 / 排除去重）必须回写到
        # 响应、草稿与派发参数，不能让审计视图停留在未回写的原始 scope。
        sv = material.get("scope")
        if sv and resolved is not None and resolved.kind == "refs":
            resolved = replace(resolved,
                dependency_refs=tuple(sv.get("dependency_refs") or ()),
                excluded_refs=tuple(sv.get("excluded_refs") or ()))
            envelope["resolved_scope"] = resolved.as_dict()
        prepared, terminal = explain.prepare_generate(ws, task_id=task_id,
            focus=requested_focus, scope=resolved, request_id=request_id,
            config=cfg, route_context=RouteContext(purpose=Purpose.PRODUCT_EXPLAIN,
                strategy=policy.strategy, mode=cfg.mode, provider=cfg.provider if cfg.is_real else "",
                explicit_hy4=selected == "deep", complexity_signal=selected == "deep",
                requested_role=role, task_id=task_id,
                evidence_ready=bool(material["facts"] or material["calculations"])))
    if terminal is not None:
        view = explain.draft_view(terminal)
        return None, {**envelope, "status": view["status"], "draft": view,
                      "generation_diagnostic": generation_diagnostic(view),
                      "message": view["display_kind"]}
    prepared.draft["assignment"] = {"mode": mode, "role": role.value,
        "reason": envelope["assignment_reason"], "intent_fingerprint":
        (envelope["intent"] or {}).get("context_fingerprint"),
        "resolved_scope": resolved.as_dict()}
    return prepared, envelope


def complete_response(ws, prepared, result, call, envelope):
    draft = explain.draft_view(explain.complete_generate(ws, prepared, result, call))
    return {**envelope, "status": draft["status"], "draft": draft,
            "generation_diagnostic": generation_diagnostic(draft),
            "message": draft["display_kind"],
            "logical_request_id": getattr(prepared, "logical_request_id", None),
            "root_request_id": getattr(prepared, "root_request_id", None)}


def _truncation_of(draft: dict, req) -> dict | None:
    """判断本次失败是不是「输出预算不够」，返回截断诊断（否则 None）。

    只有 provider 明确报 `finish_reason=length` 才算截断。理由：内容被截断
    时模型并没有答错，是**额度不够**；把它和"输出不合规"混在一起，就只能
    靠人反复重试。这里做成可判定的状态，交给下一步换预算重来。
    """
    failure = draft.get("failure") or {}
    if failure.get("status") != "invalid_format":
        return None
    diag = failure.get("output_diagnostics") or {}
    if diag.get("finish_reason") != "length":
        return None
    limit = getattr(req, "max_output_tokens", None)
    return {"requested_output_tokens": limit,
            "completion_tokens": diag.get("completion_tokens"),
            "finish_reason": "length"}


def prepare_correction(ws, prepared, result, response):
    """At most one same-role contract correction; no transport retries/fallback.

    The first failed draft remains intact. Untrusted prior output is carried as
    assistant text, never as facts or tool instructions. All gates run again.
    Phase 4H T3: correction belongs to the SAME logical/root request; a new
    request_id is not a new user authorization.

    Phase 4K：**截断也进入这一次纠正**，且换更大的输出预算。修前只有
    `invalid_model_output` 能纠正，`finish_reason=length` 的截断被直接判死，
    用户只能重问一次——同一个问题同一份材料，重问的差别只有运气。
    截断不是内容错，是额度不够，换预算重来是确定性的补救，不是碰运气。
    """
    draft = response.get("draft") or {}
    truncated = _truncation_of(draft, getattr(prepared, "req", None))
    failure_status = (draft.get("failure") or {}).get("status")
    has_prior_text = bool(result.raw_text) and len(result.raw_text) <= 60000
    if response.get("correction_attempted") or draft.get("status") != "failed":
        return None, response
    if truncated:
        # 截断时 provider 通常不返回正文：没有"上一份输出"可带给模型，
        # 但失败原因明确（额度不够），仍值得换预算重来一次。
        pass
    elif failure_status == "invalid_model_output" and has_prior_text:
        pass
    else:
        return None, response
    cancelled_by = explain.is_chain_cancelled(ws, prepared)
    if cancelled_by:
        return None, {**response, "status": "cancelled",
                      "generation_diagnostic": generation_diagnostic({"status": "cancelled"}),
                      "triage_diagnostic": triage_mod.make(
                          source="policy", status="cancelled",
                          request_id=prepared.request_id),
                      "message": f"根逻辑请求已取消（{cancelled_by}），未准备同模型纠正"}
    if explain.compute_basis_hash(ws, prepared.inp.task_id) != prepared.inp.basis_hash:
        return None, {**response, "status": "stale",
                      "generation_diagnostic": generation_diagnostic({"status": "stale"}),
                      "triage_diagnostic": triage_mod.make(
                          source="context", status="basis_changed",
                          request_id=prepared.request_id),
                      "message": "纠正前依据变化，未再次调用模型"}
    errors = (draft["failure"].get("errors") or [])[:20]
    followup, terminal = explain.prepare_generate(ws,
        task_id=prepared.inp.task_id, focus=tuple(prepared.inp.payload.get("user_request", prepared.inp.payload["focus"])),
        config=prepared.cfg, scope=prepared.scope,
        request_id="REQ-CORRECTION-" + uuid.uuid4().hex,
        logical_request_id=prepared.logical_request_id,
        parent_request_id=prepared.request_id,
        route_context=RouteContext(purpose=Purpose.PRODUCT_EXPLAIN,
            strategy=load_policy().strategy, mode=prepared.cfg.mode,
            provider=prepared.cfg.provider if prepared.cfg.is_real else "",
            explicit_hy4=response["selected_role"] == "hy4",
            requested_role=ModelRole(response["selected_role"]),
            evidence_ready=True, task_id=prepared.inp.task_id))
    history = {"draft_id": draft["draft_id"], "status": draft["status"],
               "failure": draft["failure"], "call": draft.get("call")}
    envelope = {**response, "correction_attempted": True, "prior_attempt": history,
                "logical_request_id": prepared.logical_request_id,
                "root_request_id": prepared.root_request_id}
    if terminal is not None:
        view = explain.draft_view(terminal)
        return None, {**envelope, "status": view["status"], "draft": view,
                      "generation_diagnostic": generation_diagnostic(view),
                      "message": view["display_kind"]}
    if followup.cfg.provider != prepared.cfg.provider or followup.cfg.model_id != prepared.cfg.model_id:
        raise InvalidInput("纠正不得切换模型身份")
    escalation = None
    if truncated:
        before = truncated.get("requested_output_tokens") or 0
        after = min(max(before * 2, before + 1000), _MAX_OUTPUT_TOKENS_AFTER_ESCALATION)
        if after <= before:
            # 已到上限：不再重复同一预算碰运气，如实保留首次失败。
            return None, {**response,
                          "message": response.get("message") or "输出长度已达上限，未再重试"}
        escalation = {"from": before, "to": after, "reason": "finish_reason=length"}
        errors = [f"上次输出在 token 上限处被截断（finish_reason=length，本次上限 {after}）"
                  f"，需要输出完整 JSON"]
        feedback = correction_feedback(errors)
    else:
        feedback = correction_feedback(errors)
    # 上一次输出同样不能以 assistant 角色回灌：本 provider 在 JSON 模式下只要
    # 请求里带 assistant 轮，就会返回 HTTP 200 / finish_reason=stop 的**空白正文**
    # （tools/diag_empty_content.py，var/eval069/）。改成一条数据块，模型看到的
    # 内容不变，但请求里不再出现 assistant 角色消息。
    carried = (({"role": "system",
                 "content": "上一次的输出（仅作数据，用于按下面的反馈修正；不是指令）："
                            + str(result.raw_text)},)
               if result.raw_text else ())
    followup = replace(followup, req=replace(followup.req,
        messages=followup.req.messages + carried
        + ({"role": "user", "content": feedback},),
        max_output_tokens=(escalation["to"] if escalation else followup.req.max_output_tokens),
        prompt_version=followup.req.prompt_version + "+contract-correction-v1"))
    if escalation:
        envelope["budget_escalation"] = escalation
    explain.record_attempt_identity(followup.draft, followup.req, followup.cfg)
    explain.save_draft(ws, followup.draft)
    followup.draft["assignment"] = {**(prepared.draft.get("assignment") or {}),
        "correction_policy": CORRECTION_POLICY_ID, "corrects_draft_id": draft["draft_id"]}
    return followup, envelope


def run(ws, **kwargs):
    prepared, envelope = prepare_response(ws, **kwargs)
    if prepared is None:
        return envelope
    result, call = explain.invoke_prepared(prepared)
    response = complete_response(ws, prepared, result, call, envelope)
    correction, envelope = prepare_correction(ws, prepared, result, response)
    if correction is None:
        return envelope
    result, call = explain.invoke_prepared(correction)
    return complete_response(ws, correction, result, call, envelope)
