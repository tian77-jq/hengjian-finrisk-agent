"""会话内上下文（短记忆）与多轮槽位解析。

与 `memory.py` 的分工
--------------------
- `memory.py`：**跨会话长记忆**，SQLite 落盘，词法检索，内容寻址去重；
- 本模块：**会话内短记忆**，只活在当前这几轮对话里，不落盘、不检索，
  负责"这一轮没说的槽，该继承上一轮的哪一个值"。

为什么要单独一层
----------------
多轮对话里最容易出的两类错，都不是模型"不懂"，而是**代码没管上下文**：

1. **该继承的不继承**：用户第一轮说"看 601328 的 2026 三季报营业收入"，
   第二轮问"同比增长多少"，如果代码每次从零开始，第二轮就丢了主体与期间，
   只能回一句"请 specify 主体"——用户会觉得产品木。
2. **该覆盖的没覆盖**：用户说"不是这个，换成归母净利润"，如果代码把新值
   当补充、旧值继续生效，产品就会用错指标算完还理直气壮。

本模块的立场：**槽位由模型理解，继承与覆盖由代码裁定**。模型只输出"这一轮
用户明确提到了什么"，代码决定"这一轮实际生效的是什么"，并把每次变更
（`changed`）记进审计。指代词（它/这个/上述/同样）不参与数值计算，只触发
"沿用上一轮生效值"这一条确定性规则。

边界（对外材料必须原样带上）
------------------------------
- 指代消解是**规则**（指代词表 + 上轮生效槽），不是模型语义理解；
  长距离指代、跨话题回指仍会失败，失败时走澄清而不是猜。
- 不判断用户情绪、不做话术润色；它只保证"这一轮到底在问什么"是可审计的。
- 会话状态不落盘：进程结束即丢，跨会话延续必须显式写入 `memory`。
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Iterable, Mapping

from ..ontology.terms import find_ambiguous, find_metrics
from ..ontology.terms import metric as metric_by_code

CONTRACT = "dialogue-context-v1"

#: 指代词：出现即表示"这一轮在指上一轮的东西"，触发沿用生效槽。
ANAPHORA: tuple[str, ...] = (
    "它", "这个", "那个", "该", "上述", "刚才", "前面", "上面",
    "这两个", "这几个", "同一", "同样", "继续", "还有", "再看", "它的",
)

#: 变更词：出现即表示"要换掉某个槽"。若这一轮没给出替换值，必须澄清，
#: **不能**静默沿用旧值——那是"答了另一件事还说自己完成了"。
CHANGE_MARKERS: tuple[str, ...] = (
    "换成", "换为", "不是这个", "不是它", "改成", "改为", "不看",
    "重新看", "切换到", "更正为", "排除", "去掉",
)

#: 会话语境里受管的槽（顺序即澄清优先级）。
SLOTS: tuple[str, ...] = ("task_id", "entity", "period", "metrics", "basis", "unit")

_SLOT_LABEL = {"task_id": "任务", "entity": "主体", "period": "期间",
               "metrics": "指标", "basis": "合并口径", "unit": "计量单位"}


@dataclass(frozen=True, slots=True)
class Slots:
    """一轮对话里**用户明确给出**的槽；没给就是 None/空，不代表"没有"。"""

    task_id: str | None = None
    entity: str | None = None
    period: str | None = None
    metrics: tuple[str, ...] = ()
    basis: str | None = None
    unit: str | None = None

    def get(self, name: str):
        return getattr(self, name)

    def non_empty(self) -> dict:
        out = {}
        for name in SLOTS:
            val = self.get(name)
            if val not in (None, "", ()):
                out[name] = list(val) if isinstance(val, tuple) else val
        return out

    def overlay(self, other: "Slots") -> "Slots":
        """以 self 为底、用 other 里**非空**的槽覆盖。"""
        data = {name: self.get(name) for name in SLOTS}
        for name in SLOTS:
            val = other.get(name)
            if val not in (None, "", ()):
                data[name] = val
        return Slots(**data)

    def as_dict(self) -> dict:
        return {name: (list(self.get(name)) if isinstance(self.get(name), tuple)
                       else self.get(name)) for name in SLOTS}


@dataclass(frozen=True, slots=True)
class Turn:
    """一轮的裁定结果：生效槽 + 动作 + 变更项 + 待澄清。"""

    seq: int
    utterance: str
    given: Slots
    effective: Slots
    action: str            # inherit | override | clarify | switch_task | empty_input
    changed: tuple[str, ...] = ()
    clarification: dict | None = None
    anaphora_hits: tuple[str, ...] = ()
    change_markers: tuple[str, ...] = ()
    metric_hits: tuple[str, ...] = ()
    ambiguous_hits: tuple[dict, ...] = ()

    @property
    def ok(self) -> bool:
        """这一轮能否继续往下走。

        `empty_input` 与 `clarify` 一样都是"必须先问清楚"——把它算成 ok
        会让下游拿着空语境去出结果，这正是要防的那类静默失败。
        """
        return self.action not in ("clarify", "empty_input")

    def as_dict(self) -> dict:
        return {"contract": CONTRACT, "seq": self.seq, "utterance": self.utterance,
                "given": self.given.non_empty(),
                "effective": self.effective.as_dict(),
                "action": self.action, "changed": list(self.changed),
                "clarification": self.clarification,
                "anaphora_hits": list(self.anaphora_hits),
                "change_markers": list(self.change_markers),
                "metric_hits": list(self.metric_hits),
                "ambiguous_hits": [dict(a) for a in self.ambiguous_hits]}


def _hits(text: str, table: Iterable[str]) -> tuple[str, ...]:
    return tuple(word for word in table if word in (text or ""))


def _clarify(slot: str, reason: str, *, candidates: Iterable[str] = (),
             question: str = "") -> dict:
    return {"slot": slot, "slot_label": _SLOT_LABEL.get(slot, slot),
            "reason": reason, "candidates": list(candidates),
            "question": question or f"请指定{_SLOT_LABEL.get(slot, slot)}。"}


class Dialogue:
    """一次会话的上下文状态机（纯内存，不落盘）。"""

    def __init__(self, *, task_id: str | None = None, max_turns: int = 40,
                 prior_turns: int = 0) -> None:
        self._task_id = task_id
        self._effective = Slots(task_id=task_id)
        self._turns: list[Turn] = []
        self._max_turns = max_turns
        #: 从归档恢复时，之前已经聊过几轮。它只影响序号，不伪造历史内容。
        self._prior = max(0, int(prior_turns))

    # ------------------------------------------------------------------ 读
    @property
    def seq(self) -> int:
        return self._prior + len(self._turns)

    @property
    def effective(self) -> Slots:
        return self._effective

    @property
    def turns(self) -> tuple[Turn, ...]:
        return tuple(self._turns)

    def last_ok(self) -> Turn | None:
        for t in reversed(self._turns):
            if t.ok:
                return t
        return None

    # ------------------------------------------------------------------ 写
    def turn(self, utterance: str, given: Slots | None = None) -> Turn:
        """裁定一轮。`given` 是模型/入口提取到的"本轮明确给出的槽"。"""
        given = given or Slots()
        text = (utterance or "").strip()
        seq = self.seq + 1

        # 空输入必须澄清：既不能当"沿用上一轮"直接出结果，也不能猜。
        if not text and not given.non_empty():
            turn = Turn(seq=seq, utterance=utterance, given=given,
                        effective=self._effective, action="empty_input",
                        clarification=_clarify(
                            "metrics", "输入为空，无法判断要核验什么",
                            question="这条消息是空的：你是想继续上一轮的核验，还是换一个问题？"))
            self._push(turn)
            return turn

        ana = _hits(text, ANAPHORA)
        chg = _hits(text, CHANGE_MARKERS)
        mhits = find_metrics(text)
        ambs = find_ambiguous(text)

        # 任务切换：清掉任务级槽，避免把上一个任务的主体/期间带过来。
        switched = bool(given.task_id and self._task_id and given.task_id != self._task_id)
        if switched:
            base = Slots(task_id=given.task_id)
            effective = base.overlay(Slots(
                entity=given.entity, period=given.period, metrics=given.metrics,
                basis=given.basis, unit=given.unit))
            self._task_id = given.task_id
            changed = tuple(n for n in SLOTS if effective.get(n) not in (None, "", ()))
            turn = Turn(seq=seq, utterance=utterance, given=given, effective=effective,
                        action="switch_task", changed=changed, anaphora_hits=ana,
                        change_markers=chg,
                        metric_hits=tuple(h.metric.label for h in mhits),
                        ambiguous_hits=tuple(a.as_dict() for a in ambs))
            self._apply(effective, turn)
            return turn

        # 指标歧义且本轮没给明确指标：不猜，问一句。
        if ambs and not given.metrics:
            cands = [c for a in ambs for c in a.candidates]
            labels = [metric_by_code(c).label if metric_by_code(c) else c for c in cands]
            turn = Turn(seq=seq, utterance=utterance, given=given,
                        effective=self._effective, action="clarify",
                        anaphora_hits=ana, change_markers=chg,
                        metric_hits=tuple(h.metric.label for h in mhits),
                        ambiguous_hits=tuple(a.as_dict() for a in ambs),
                        clarification=_clarify(
                            "metrics", f"「{ambs[0].surface}」可能指多个指标，不能替你选",
                            candidates=cands,
                            question=f"「{ambs[0].surface}」具体指哪一个？"
                                     + "、".join(labels)))
            self._push(turn)
            return turn

        # 变更词出现了但没给替换值：必须澄清，不能沉默沿用旧值。
        if chg and not given.non_empty():
            slot = "metrics" if self._effective.metrics else "entity"
            turn = Turn(seq=seq, utterance=utterance, given=given,
                        effective=self._effective, action="clarify",
                        anaphora_hits=ana, change_markers=chg,
                        metric_hits=tuple(h.metric.label for h in mhits),
                        ambiguous_hits=tuple(a.as_dict() for a in ambs),
                        clarification=_clarify(
                            slot, "原话表示要换掉当前对象，但没给出换成什么",
                            question="你要换成什么？请说明新的"
                                     f"{_SLOT_LABEL.get(slot, slot)}。"))
            self._push(turn)
            return turn

        # 常规：非空槽覆盖，空槽沿用。
        effective = self._effective.overlay(given)
        changed = tuple(n for n in SLOTS
                        if given.get(n) not in (None, "", ())
                        and given.get(n) != self._effective.get(n))
        if changed:
            action = "override"
        elif ana:
            action = "inherit"
        elif given.non_empty():
            action = "override"
        else:
            action = "inherit"

        # 指代但没有任何可继承的槽：这是"它"没有指代对象，必须澄清。
        if ana and not self._effective.non_empty() and not given.non_empty():
            turn = Turn(seq=seq, utterance=utterance, given=given,
                        effective=self._effective, action="clarify",
                        anaphora_hits=ana, change_markers=chg,
                        clarification=_clarify(
                            "entity", "原话用了指代，但这里没有可指代的上一轮对象",
                            question="你说的「它」是指哪个主体/哪个指标？"))
            self._push(turn)
            return turn

        turn = Turn(seq=seq, utterance=utterance, given=given, effective=effective,
                    action=action, changed=changed, anaphora_hits=ana,
                    change_markers=chg,
                    metric_hits=tuple(h.metric.label for h in mhits),
                    ambiguous_hits=tuple(a.as_dict() for a in ambs))
        self._apply(effective, turn)
        return turn

    def seed(self, effective: Slots) -> None:
        """从归档恢复**生效槽**（不恢复对话原文，也不伪造历史轮次）。

        为什么只恢复槽：对话原文一旦落盘就多了一份没人审批的敏感副本。
        恢复"现在确定的对象是什么"已经足够让下一轮接得上；至于"刚才说过什么"，
        恢复后如实显示"历史不在本地"，比编一段更诚实。
        """
        self._effective = effective
        self._task_id = effective.task_id

    def reset(self, *, task_id: str | None = None) -> None:
        self._task_id = task_id
        self._effective = Slots(task_id=task_id)
        self._turns.clear()
        self._prior = 0

    # ------------------------------------------------------------------ 输出
    def _push(self, turn: Turn) -> None:
        """澄清轮不改变生效槽，但要进历史（用户看得到自己说过什么）。"""
        self._turns.append(turn)
        if len(self._turns) > self._max_turns:
            self._turns = self._turns[-self._max_turns:]

    def _apply(self, effective: Slots, turn: Turn) -> None:
        self._effective = effective
        self._push(turn)

    def prompt_state(self) -> dict:
        """给模型看的**当前生效语境**（不含历史全文，避免上下文污染）。

        只给结构化槽，不给自然语言段落：模型拿到的是"现在确定的对象是什么"，
        而不是"刚才聊了哪些有的没的"。
        """
        return {"contract": CONTRACT,
                "effective": self._effective.non_empty(),
                "turn_index": self.seq,
                "last_action": self._turns[-1].action if self._turns else None,
                "explain": "只含当前生效槽；未出现的槽表示尚未确定，不得自行补全"}

    def short_memory(self, *, n: int = 3) -> tuple[dict, ...]:
        """短记忆摘要：最近 n 轮的动作与变更，供"我们刚才说到哪了"。"""
        return tuple({"seq": t.seq, "utterance": t.utterance, "action": t.action,
                      "changed": list(t.changed)} for t in self._turns[-n:])

    def carry_over(self) -> dict | None:
        """会话结束时把已确定语境打包成可写入长记忆的锚点。

        只有**完整到能独立成立**的语境才产出：任务 + 主体 + 指标。
        残缺语境写进长记忆，下次就会被当成已知事实——本项目明确要防这个。
        """
        e = self._effective
        if not (e.task_id and e.entity and e.metrics):
            return None
        text = (f"任务 {e.task_id} 主体 {e.entity} 期间 {e.period or '未指定'} "
                f"核验指标 {'、'.join(e.metrics)}")
        return {"text": text, "kind": "dialogue_anchor", "scope": "task",
                "task_id": e.task_id,
                "payload": {"entity": e.entity, "period": e.period,
                            "metrics": list(e.metrics), "basis": e.basis,
                            "unit": e.unit, "turns": self.seq}}

    def stats(self) -> dict:
        actions: dict[str, int] = {}
        for t in self._turns:
            actions[t.action] = actions.get(t.action, 0) + 1
        return {"contract": CONTRACT, "turns": self.seq,
                "actions": dict(sorted(actions.items())),
                "effective": self._effective.non_empty(),
                "clarifications": sum(1 for t in self._turns if not t.ok)}


def replay(script: Iterable[Mapping], *, task_id: str | None = None) -> dict:
    """按脚本重放一段多轮对话（供基准与回归测试用）。

    `script` 每项：`{"utterance": str, "slots": {...}}`。
    返回每轮裁定 + 最终短记忆，便于逐轮断言。
    """
    d = Dialogue(task_id=task_id)
    rows: list[dict] = []
    for item in script:
        slots = Slots(**(item.get("slots") or {}))
        t = d.turn(str(item.get("utterance") or ""), slots)
        rows.append(t.as_dict())
    return {"contract": CONTRACT, "turns": rows, "stats": d.stats(),
            "carry_over": d.carry_over()}
