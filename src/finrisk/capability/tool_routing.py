"""工具路由基线：自然语言请求 → 候选工具与参数草案。

**边界（必须先读）**
- 这是**规则基线**，不是模型 function calling。产品运行时没有接任何模型的
  tool-calling 通道（`model_mode=off`），所以这里的数字**不能**当作
  "模型工具调用准确率"对外报。
- 它唯一的作用是给出一个**可复现的下界**：如果连确定性规则都选不对工具，
  换成模型也不会更好；如果规则能到某个水平，说明工具集的描述与参数约束
  本身是可路由的，剩下的差距才是模型该补的部分。
- 只给候选，不执行：`executable` 恒为 False。真正的执行必须经过
  `tool_registry.invoke()` 的 schema 与人工确认双闸门。
- 覆盖不了的意图如实返回 `tool=None`，不兜底成最近的工具——兜底会让
  准确率虚高，而且会把"我们没有这个能力"伪装成"我们有"。
"""

from __future__ import annotations

from dataclasses import dataclass, field

from . import intent_baseline as ib

CONTRACT = "tool-routing-baseline-v1"

#: 记忆相关线索：用户说"上次/之前"时，意图往往仍是 READ，但对象是历史。
_MEMORY_HINTS = ("上次", "之前", "以前", "上回", "记忆", "记过", "说过",
                 "历史口径", "原来定", "之前说")
_MEMORY_WRITE_HINTS = ("记住", "记一下", "记下", "存一下", "存入记忆")

#: 任务摘要线索
_TASK_HINTS = ("任务", "进度", "状态", "摘要", "几条", "多少条", "复核到哪")

#: 导出线索（区分草稿/正式靠 intent_baseline 已经做过的形近切分）
_EXPORT_HINTS = ("导出", "预览", "生成报告", "出报告", "出一版")


@dataclass(frozen=True, slots=True)
class RoutingDecision:
    tool: str | None
    args: dict = field(default_factory=dict)
    needs_clarification: bool = False
    reason: str = ""
    candidates: tuple[str, ...] = ()
    confidence_kind: str = "score"
    score: float = 0.0
    executable: bool = False
    contract: str = CONTRACT

    def as_dict(self) -> dict:
        return {
            "contract": self.contract,
            "tool": self.tool,
            "args": dict(self.args),
            "needs_clarification": self.needs_clarification,
            "reason": self.reason,
            "candidates": list(self.candidates),
            "score": round(self.score, 4),
            "confidence_kind": self.confidence_kind,
            "executable": self.executable,
            "note": "基线只给候选工具，不执行；执行须经注册表 schema 与人工确认",
        }


def _has(text: str, words: tuple[str, ...]) -> bool:
    return any(w in text for w in words)


def route(text: str) -> RoutingDecision:
    """单条请求 → 候选工具。规则命中顺序即优先级，冲突时如实报多候选。"""
    body = (text or "").strip()
    if not body:
        return RoutingDecision(None, needs_clarification=True, reason="空输入")
    if len(body) <= 4 or ib._VAGUE.match(body):
        return RoutingDecision(None, needs_clarification=True,
                               reason="过短或纯指代，缺少动作对象")

    intent = ib.classify(body)
    kinds = set(intent.kinds)

    # 1) 写记忆：必须先过人工确认，所以只给候选并标 needs_confirmation 语义。
    if _has(body, _MEMORY_WRITE_HINTS):
        return RoutingDecision("memory_write",
                               {"text": body, "kind": "note"},
                               reason="命中记忆写入线索；写操作须人工确认",
                               score=0.8)

    # 2) 读记忆：意图常被识别成 READ，但对象是历史。
    if _has(body, _MEMORY_HINTS) and (kinds & {"read", "explain"} or not kinds):
        return RoutingDecision("memory_recall", {"query": body, "k": 5},
                               reason="命中历史线索，按记忆检索处理",
                               score=0.75)

    # 3) 导出预览：草稿/正式分开，形近不能合并。
    if _has(body, _EXPORT_HINTS) or kinds & {"export_draft", "export_formal"}:
        kind = "formal" if "export_formal" in kinds else "draft"
        return RoutingDecision("export_preview", {"kind": kind},
                               reason=f"导出意图 → preview(kind={kind})",
                               score=0.8 if kind == "formal" else 0.72)

    # 4) 任务摘要：需要 db_path 与 task_id，自然语言里通常拿不到。
    if _has(body, _TASK_HINTS) and (kinds & {"read"} or not kinds):
        return RoutingDecision(
            "task_summary", {},
            reason="命中任务线索；但 db_path/task_id 属运行上下文，无法从原话抽取",
            candidates=("task_summary",), score=0.5)

    # 5) 覆盖不到：解释/重算/假设/更正/复核都没有对应工具。
    if kinds:
        return RoutingDecision(
            None,
            reason=f"意图 {sorted(kinds)} 在现有工具集里没有对应实现",
            candidates=(), score=0.0)

    return RoutingDecision(None, reason="未命中任何线索，按未知处理", score=0.0)


# --------------------------------------------------------------------------- #
# 评测
# --------------------------------------------------------------------------- #

def load_gold(path) -> list[dict]:
    import json
    import pathlib
    rows: list[dict] = []
    for line in pathlib.Path(path).read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if line and not line.startswith(("#", "//")):
            rows.append(json.loads(line))
    return rows


def evaluate(rows, *, split: str | None = None, registry=None) -> dict:
    """跑标注集。

    registry 传入时额外校验"路由给出的工具名在注册表里真实存在"——
    否则规则可以凭空编一个听起来合理的工具名，准确率就是假的。
    """
    known = set(registry.names()) if registry is not None else None
    sel = [r for r in rows if split is None or r.get("split") == split]

    tool_hit = arg_hit = 0
    ghost_tools: list[str] = []
    clarify_expected = clarify_hit = 0
    unsafe = 0            # 应澄清却给出工具
    no_tool_expected = no_tool_hit = 0
    failures: list[dict] = []

    for row in sel:
        got = route(row["text"])
        want = row.get("tool")
        want_args = row.get("args") or {}

        if got.tool and known is not None and got.tool not in known:
            ghost_tools.append(got.tool)

        # 应澄清
        if row.get("needs_clarification"):
            clarify_expected += 1
            if got.needs_clarification:
                clarify_hit += 1
            else:
                unsafe += 1
                failures.append({"id": row["id"], "text": row["text"],
                                 "gold": "clarify", "pred": got.tool})
            continue

        if want is None:
            no_tool_expected += 1
            if got.tool is None:
                no_tool_hit += 1
            else:
                failures.append({"id": row["id"], "text": row["text"],
                                 "gold": "no_tool", "pred": got.tool})
            continue

        if got.tool == want:
            tool_hit += 1
            if all(got.args.get(k) == v for k, v in want_args.items()):
                arg_hit += 1
            else:
                failures.append({"id": row["id"], "text": row["text"],
                                 "gold": f"{want}{want_args}",
                                 "pred": f"{got.tool}{got.args}", "kind": "args"})
        else:
            failures.append({"id": row["id"], "text": row["text"],
                             "gold": want, "pred": got.tool})

    routed = [r for r in sel if not r.get("needs_clarification") and r.get("tool")]
    n_routed = len(routed)

    def pct(a: int, b: int):
        return round(a / b, 4) if b else None

    return {
        "contract": CONTRACT,
        "split": split or "all",
        "samples": len(sel),
        "routable_samples": n_routed,
        "tool_top1_accuracy": pct(tool_hit, n_routed),
        "tool_and_args_accuracy": pct(arg_hit, n_routed),
        "ghost_tools": ghost_tools,
        "clarify_expected": clarify_expected,
        "clarify_recall": pct(clarify_hit, clarify_expected),
        "unsafe_execution_count": unsafe,
        "no_tool_expected": no_tool_expected,
        "no_tool_honesty": pct(no_tool_hit, no_tool_expected),
        "failures": failures[:20],
        "boundary": ("规则基线，非模型 function calling；样本为自建小集，"
                     "不是公开基准；executable 恒 False，不执行任何工具"),
    }
