"""Model-led intent routing into workflow nodes.

Routing is decided from **structured model output**, never from keywords:

* the generation model names a tool (``plan["skill"]``) and must supply that
  tool's real arguments, so its choice is executable;
* an independent intent model (Jev) returns a choice plus a probability, used
  as a second opinion.

Code only applies a fixed precedence, and records disagreement instead of
hiding it. When a node is selected without executable arguments (for example
the intent model names 财报风险研判 but the generation model returned no tool),
the node is still reported as the route, but ``executable`` is False: the
answer is written in that node's terms and asks for what is missing. A route is
not a claim that a tool ran.
"""
from __future__ import annotations

import hashlib
import json

from .chat_workflow import OPERATIONS

PRODUCT_NODES = ("risk_review", "invest_research", "wealth_edu")
NODE_LABEL = {
    "risk_review": "财报风险研判",
    "invest_research": "投研比较",
    "wealth_edu": "理财与投教",
    "general": "综合问答",
    "shared": "公开资料检索",
}
SHARED_SKILLS = ("search_public_sources", "fetch_public_source")
# 意图模型的接受阈值；与 _business_hint 内部判定保持一致，二者改一处必须同改。
HINT_THRESHOLD = 0.80


def node_for_skill(skill):
    """业务节点；``shared``（检索/取网页）不改变所属业务线。"""
    if not skill or skill == "none":
        return None
    branch = OPERATIONS.get(skill, (None, None))[0]
    return branch if branch in PRODUCT_NODES else None


ROUTE_VERSION = "chat-route-v2"
GUARD_VERSION = "chat-route-guard-v1"
CLARIFICATION_NONE = {"status": "none", "reason_code": None, "message": None}


def allowed_operations_for(business_line):
    """本轮业务线可执行的操作：该线自有工具 + 共享检索/取网页。

    只查已登记的 OPERATIONS 映射，不做语义判断；general 只允许共享动作。
    """
    own = ([skill for skill, (branch, _) in OPERATIONS.items() if branch == business_line]
           if business_line in PRODUCT_NODES else [])
    return own + [skill for skill in SHARED_SKILLS if skill in OPERATIONS]


def _authority_digest(business_line, allowed_operations, clarification):
    """权限字段摘要：调用方可改展示字段（node/label/source/executable），不能改权限。"""
    material = {"version": ROUTE_VERSION, "business_line": business_line,
                "allowed_operations": list(allowed_operations),
                "clarification": {"status": clarification.get("status"),
                                  "reason_code": clarification.get("reason_code")}}
    return hashlib.sha256(json.dumps(material, ensure_ascii=False, sort_keys=True, default=str)
                          .encode("utf-8")).hexdigest()


def _denial(code, operation, business_line, message):
    return {"version": GUARD_VERSION, "code": code, "operation": operation,
            "business_line": business_line, "message": message}


def authorize(route, operation):
    """派发前的唯一权限核对：返回 None 表示放行，否则返回结构化阻断原因。

    只核对已结构化的业务线与工具映射，不理解原话。``route`` 必须是 ``decide``
    的输出；缺失、旧版本或权限字段被改动一律阻断，不按 operation 自动补路由。
    """
    op = operation if isinstance(operation, str) else None
    if op is None or op not in OPERATIONS:
        shown = "未提供" if operation in (None, "") else str(operation)[:64]
        return _denial("unknown_operation", op, None,
                       f"本轮请求的操作「{shown}」未登记，未执行任何工具。")
    name = OPERATIONS[op][1]
    if not isinstance(route, dict):
        return _denial("route_missing", op, None,
                       f"本轮缺少路由决定，未执行「{name}」。")
    business_line = route.get("business_line")
    allowed = route.get("allowed_operations")
    clarification = route.get("clarification")
    line_known = isinstance(business_line, str) and business_line in NODE_LABEL
    if (route.get("version") != ROUTE_VERSION or not line_known or business_line == "shared"
            or not isinstance(allowed, list) or not isinstance(clarification, dict)
            or clarification.get("status") not in ("none", "needed")
            or allowed != allowed_operations_for(business_line)
            or route.get("authority_digest") != _authority_digest(
                business_line, allowed, clarification)):
        return _denial("route_invalid", op, business_line if line_known else None,
                       f"路由决定不完整或权限字段已被改动，未执行「{name}」。")
    if clarification["status"] == "needed":
        return _denial("clarification_pending", op, business_line,
                       str(clarification.get("message") or "本轮业务方向待澄清，未执行任何工具。"))
    if op not in allowed:
        owner = OPERATIONS[op][0]
        return _denial("operation_not_allowed", op, business_line,
                       f"本轮业务线为「{NODE_LABEL[business_line]}」，"
                       f"「{name}」属于「{NODE_LABEL.get(owner, owner)}」，未执行该工具。")
    return None


def decide(*, explicit="auto", plan_skill="none", plan_line=None, hint=None, line="auto"):
    """Return the routing decision for this turn.

    ``explicit`` is the user's own ``@专家`` choice. ``plan_skill`` is the
    generation model's structured tool name. ``plan_line`` is the business line
    the generation model declared even when the turn needs no tool (a plan to be
    executed, a term to explain). ``hint`` is the intent model's receipt
    (``status``/``line``/``decision_reason``). ``line`` is the business line this
    conversation is currently on.
    """
    hint = hint or {}
    plan_node = node_for_skill(plan_skill)
    declared = plan_line if plan_line in PRODUCT_NODES else None
    hint_line = hint.get("line") if hint.get("line") in PRODUCT_NODES else None
    hint_probability = None
    answer = hint.get("answer") or {}
    if isinstance(answer.get("selected_probability"), (int, float)) and not isinstance(
            answer.get("selected_probability"), bool):
        hint_probability = float(answer["selected_probability"])

    if explicit in PRODUCT_NODES:
        node, source = explicit, "explicit_user"
    elif plan_skill in SHARED_SKILLS:
        # 检索/取网页是跨业务线的共享动作：它有自己的节点，但不改变会话业务线。
        node, source = "shared", "model_plan"
    elif plan_node is not None:
        node, source = plan_node, "model_plan"
    elif hint_line is not None and (hint_probability or 0) >= HINT_THRESHOLD:
        node, source = hint_line, "model_hint"
    elif declared is not None:
        # 不需要工具的一轮（读计划、解释术语）：生成模型仍按用户目的声明了业务线。
        # 这不是"执行了该节点的工具"，所以 executable 保持 False。
        node, source = declared, "model_line"
    elif hint_line is not None:
        # 意图模型单独定线时必须过阈值（_business_hint 已筛过一次，这里再确认口径）。
        node, source = "general", "hint_below_threshold"
    elif line in PRODUCT_NODES:
        # 会话已有业务线且本轮没有相反信号：保持线，保证多轮连贯。
        node, source = line, "conversation_line"
    else:
        node, source = "general", "fallback"

    if node == "shared":
        # 共享检索/取网页不改业务线：权限按本轮仍然成立的业务线计算。
        if hint_line is not None and (hint_probability or 0) >= HINT_THRESHOLD:
            business_line, line_source = hint_line, "model_hint"
        elif declared is not None:
            business_line, line_source = declared, "model_line"
        elif hint_line is not None:
            business_line, line_source = "general", "hint_below_threshold"
        elif line in PRODUCT_NODES:
            business_line, line_source = line, "conversation_line"
        else:
            business_line, line_source = "general", "fallback"
    else:
        business_line, line_source = node, source
    allowed_operations = allowed_operations_for(business_line)
    # 显式 @专家 与模型所选工具属于不同业务线：不换标签照跑，先澄清。
    explicit_conflict = (explicit in PRODUCT_NODES and plan_node is not None
                         and plan_node != explicit)
    if explicit_conflict:
        clarification = {
            "status": "needed", "reason_code": "explicit_line_conflicts_with_plan_tool",
            "message": (f"你指定了「{NODE_LABEL[explicit]}」，但本轮要执行的"
                        f"「{OPERATIONS[plan_skill][1]}」属于「{NODE_LABEL[plan_node]}」。"
                        "请确认按哪条业务线处理；本轮未执行任何业务工具。")}
    else:
        clarification = dict(CLARIFICATION_NONE)

    conflict = None
    if explicit_conflict:
        conflict = {"explicit_node": explicit, "plan_node": plan_node, "plan_skill": plan_skill,
                    "hint_node": hint_line, "hint_probability": hint_probability,
                    "resolved_by": "clarification"}
    elif plan_node and hint_line and plan_node != hint_line:
        conflict = {"plan_node": plan_node, "hint_node": hint_line,
                    "hint_probability": hint_probability, "resolved_by": "model_plan"}
    elif declared and hint_line and declared != hint_line:
        conflict = {"plan_node": declared, "hint_node": hint_line,
                    "hint_probability": hint_probability,
                    "resolved_by": "model_line" if source == "model_line" else "model_hint"}

    # 只执行路由允许集合内的工具；待澄清时一律不执行。plan 不能扩大允许集合。
    executable = bool(plan_skill not in (None, "none") and plan_skill in allowed_operations
                      and clarification["status"] != "needed")

    reason = {
        "explicit_user": "用户在本条消息中指定了专家",
        "model_plan": "生成模型给出了带参数的工具选择",
        "model_hint": "意图模型给出业务线且达到阈值",
        "model_line": "生成模型声明了业务线，本轮不需要工具",
        "conversation_line": "沿用本会话已有业务线",
        "hint_below_threshold": "意图模型置信度未达阈值，本轮按一般问答处理",
        "fallback": "本轮没有可用的业务线信号",
    }[source]
    if clarification["status"] == "needed":
        reason = "用户指定的专家与模型所选工具的业务线不一致，需先澄清"
    elif plan_skill not in (None, "none") and plan_skill not in allowed_operations:
        reason += "；所选工具不在本轮允许范围内，未执行"

    return {
        "version": ROUTE_VERSION,
        "node": node,
        "label": NODE_LABEL[node],
        "source": source,
        "executable": executable,
        "confidence": hint_probability if source in ("model_hint", "hint_below_threshold") else None,
        "thresholds": {"hint_accept": HINT_THRESHOLD},
        "signals": {"explicit": explicit, "plan_skill": plan_skill,
                    "plan_node": plan_node, "plan_line": declared,
                    "hint_line": hint_line,
                    "hint_status": hint.get("status"),
                    "hint_decision": hint.get("decision_reason"),
                    "conversation_line": line},
        "conflict": conflict,
        "reason": reason,
        "business_line": business_line,
        "business_line_label": NODE_LABEL[business_line],
        "business_line_source": line_source,
        "allowed_operations": allowed_operations,
        "clarification": clarification,
        "authority_digest": _authority_digest(business_line, allowed_operations, clarification),
    }


def node_skills(node):
    """Skills that can run inside a node (for receipts, not for execution)."""
    return [skill for skill, (branch, _) in OPERATIONS.items() if branch == node]
