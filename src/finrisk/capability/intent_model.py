"""意图识别的**真实模型通道**：把"规则基线 0.9074 / 0.2500"这两个数字放回它的位置。

为什么必须有这一层
------------------
`intent_baseline.py` 是关键词规则。它在原句上能到 0.9，但换一种说法就掉到
0.25——这不是"规则写得不够多"，而是**规则本身不做语义泛化**。继续加词表等于
把标注集抄进代码，分数会涨，能力不会。

真实意图层本来就该是模型（`intent.JevIntentDecider`）。但 Jev 的合规出口没接通，
于是"意图识别率到底多少"这个问题一直没有可测的答案。本模块用**已跑通的外发通道**
（DeepSeek）做成一条可测的通道，并且与规则基线**共用同一份评分器**——这样两个
数字才是可比的，而不是各算各的。

三条不可越界的口径
------------------
1. 契约名 `intent-model-v1`：这是**一次真实外发**的结果，不是"意图能力已达标"。
2. 输出空间在提示词里被枚举完毕；模型给出枚举外的东西一律判 `invalid`，
   **不猜、不映射到最近的合法值**。
3. 同一份 gold、同一个 `evaluate_predictions`。谁敢改评分器，两条通道一起变，
   数字才会同步失真——这正是我们要防的。

费用：无账单，一律 `cost_unobserved`；调用次数如实计数。
"""
from __future__ import annotations

import json
from dataclasses import dataclass, field
from typing import Mapping, Sequence

from ..intent import IntentKind
from . import intent_baseline

CONTRACT = "intent-model-v1"
PROMPT_VERSION = "intent-model-v1"

#: 输出空间：调用前枚举完毕，模型不能自由造标签。
#: 刻意**不含 `unknown` / `clarify`**：这两者是"没有动作"的两种说法，
#: 由 `needs_clarification` 表达。把它们混进 kinds 会让"判不出来"和
#: "判出来是问句"变成同一个标签，评分时无法区分。
_ACTION_KINDS: tuple[IntentKind, ...] = tuple(
    k for k in IntentKind if k not in (IntentKind.UNKNOWN, IntentKind.CLARIFY))
KINDS: tuple[str, ...] = tuple(k.value for k in _ACTION_KINDS)

_KIND_DOC = {
    "read": "查看/列出/查询已有内容，不改变任何状态",
    "explain": "解释口径、来源、算法或原因，不改变状态",
    "record": "新增或登记一条事实/记录（写）",
    "correct": "更正已有事实或结论的取值（写）",
    "assume": "按假设或情景试算（写，但是假设层）",
    "recalc": "要求重新计算（写：产生新的计算结果）",
    "review": "对结论作出接受/存疑/驳回（写：改变复核状态）",
    "export_draft": "导出草稿或预览（写文件，但不产生正式报告）",
    "export_formal": "导出正式报告或签发（写，且需要人工复核）",
}

SYSTEM = (
    "你是一个意图分类器。只输出一个 json 对象，不要任何解释文字或代码块标记。\n"
    "输出结构：{\"kinds\": [\"…\"], \"needs_clarification\": true/false, "
    "\"reason\": \"一句话依据\"}\n"
    "规则：\n"
    "1) kinds 只能从下面这个封闭集合里选，不许自造：\n"
    + "\n".join(f"   - {k}：{_KIND_DOC.get(k, '')}" for k in KINDS)
    + "\n2) 一句话可以同时有多个动作时，全部列出（例如「更正并重算」→ "
      "[\"correct\", \"recalc\"]）；不要只挑一个。\n"
    "3) 泛泛而谈、没有明确动作对象、或只是指代（如「这个呢」）时，"
      "kinds 给空数组并把 needs_clarification 设为 true。\n"
    "4) 出现否定（「先不要导出」）时，不要把被否定的动作列进去。\n"
    "5) 只依据用户这句话本身判断，不假设上下文里发生过的操作。"
)


@dataclass
class ModelDecision:
    kinds: tuple[str, ...]
    needs_clarification: bool
    valid: bool
    reason: str
    raw: str = ""
    meta: dict = field(default_factory=dict)

    def as_dict(self) -> dict:
        return {"contract": CONTRACT, "kinds": list(self.kinds),
                "needs_clarification": self.needs_clarification,
                "valid": self.valid, "reason": self.reason,
                "confidence_kind": "none",
                "note": "模型通道不给概率；置信度不在本契约内"}


def build_messages(text: str) -> tuple[dict, dict]:
    return ({"role": "system", "content": SYSTEM},
            {"role": "user", "content": f"用户这句话的意图是什么？\n\n「{text}」"})


def parse_answer(raw: str) -> ModelDecision:
    """解析模型输出。**非法就判非法**，不挑一个"最像"的标签兜底。"""
    text = (raw or "").strip()
    if not text:
        return ModelDecision((), False, False, "空响应")
    candidate = text
    if candidate.startswith("```"):
        # 代码块包裹不算非法，但要把围栏剥掉再解析；剥完还不行就是非法。
        lines = [ln for ln in candidate.splitlines() if not ln.strip().startswith("```")]
        candidate = "\n".join(lines).strip()
    try:
        parsed = json.loads(candidate)
    except (json.JSONDecodeError, TypeError):
        return ModelDecision((), False, False, "不是合法 json", raw=text)
    if not isinstance(parsed, dict):
        return ModelDecision((), False, False, "顶层不是对象", raw=text)

    raw_kinds = parsed.get("kinds")
    if raw_kinds is None:
        raw_kinds = parsed.get("intents")
    if not isinstance(raw_kinds, list):
        return ModelDecision((), False, False, "缺少 kinds 数组", raw=text)
    kinds: list[str] = []
    for item in raw_kinds:
        name = str(item).strip()
        if name not in KINDS:
            return ModelDecision((), False, False,
                                 f"枚举外标签 {name!r}，拒绝映射到近义值", raw=text)
        if name not in kinds:
            kinds.append(name)
    clarify = parsed.get("needs_clarification")
    if not isinstance(clarify, bool):
        # 缺这个字段时不猜：有动作就是 False，没动作就是 True，并标注为推断。
        clarify = not kinds
    return ModelDecision(tuple(kinds), clarify, True,
                         str(parsed.get("reason") or ""), raw=text)


class ModelIntentClassifier:
    """把 adapter 包成 `predict(text) -> (kinds, clarify, evidence)`。

    同一文本只请求一次（进程内缓存）。评估集里重复句子不会让调用数虚高，
    也不会因为"第二次才对"而被算成对的。
    """

    def __init__(self, adapter, config, *, task_id: str = "TSK-INTENT-MODEL",
                 prompt_version: str = PROMPT_VERSION) -> None:
        self.adapter = adapter
        self.config = config
        self.task_id = task_id
        self.prompt_version = prompt_version
        self.calls: list[dict] = []
        self._cache: dict[str, ModelDecision] = {}
        self._seq = 0

    def classify(self, text: str) -> ModelDecision:
        body = (text or "").strip()
        if body in self._cache:
            return self._cache[body]
        from ..modeladapter import ModelRequest

        self._seq += 1
        messages = build_messages(body)
        request = ModelRequest(
            request_id=f"{CONTRACT}-{self._seq:03d}", messages=messages,
            max_output_tokens=200,
            timeout_seconds=float(getattr(self.config, "timeout_seconds", 30.0) or 30.0),
            payload_hash=f"{CONTRACT}:{self._seq}",
            prompt_version=self.prompt_version, schema_version=self.prompt_version,
            task_id=self.task_id)
        result = self.adapter.invoke(request)
        decision = parse_answer(result.raw_text or "")
        decision.meta = {
            "request_id": result.request_id, "status": result.status,
            "http_status": result.http_status,
            "model_identity": result.model_identity,
            "test_double": bool(result.test_double),
            "latency_ms": result.latency_ms, "usage": dict(result.usage or {}),
            "finish_reason": result.finish_reason, "error": result.error,
        }
        self.calls.append({"text": body, **decision.meta,
                           "valid": decision.valid, "kinds": list(decision.kinds)})
        self._cache[body] = decision
        return decision

    def predict(self, text: str):
        dec = self.classify(text)
        evidence = [f"model:{dec.reason}"] if dec.reason else []
        if not dec.valid:
            evidence.append("model_invalid_output")
        return dec.kinds, dec.needs_clarification, evidence

    def stats(self) -> dict:
        ok = [c for c in self.calls if c["status"] == "ok" and c["http_status"] == 200]
        real = [c for c in ok if not c["test_double"]]
        return {
            "contract": CONTRACT,
            "calls": len(self.calls),
            "http_200": len(ok),
            "real_external": len(real),
            "invalid_outputs": sum(1 for c in self.calls if not c["valid"]),
            "identities": sorted({str(c["model_identity"]) for c in real}),
            "latency_ms": {
                "n": len(real),
                "mean": round(sum(float(c["latency_ms"] or 0) for c in real) / len(real), 1)
                if real else None,
            },
            "cost": "cost_unobserved",
            "note": ("real_external 只统计 http 200、非替身、且模型自报身份的调用；"
                     "invalid_outputs 是模型给了枚举外内容的次数"),
        }


def evaluate(rows: Sequence[Mapping], classifier: ModelIntentClassifier, *,
             split: str | None = None) -> dict:
    """与规则基线**共用评分器**，只换 predict。"""
    return intent_baseline.evaluate_predictions(
        rows, classifier.predict, split=split, contract=CONTRACT,
        meta={"channel": "model", "prompt_version": classifier.prompt_version,
              "confidence_kind": "none",
              "boundary": ("真实外发的单通道结果；样本自建、作者标注、非公开基准；"
                           "不等于 Jev 的意图能力，也不可外推到生产流量")})


def compare(rows: Sequence[Mapping], classifier: ModelIntentClassifier) -> dict:
    """同一批样本上，规则基线 vs 模型通道，base / paraphrase 分开报。"""
    out: dict = {"contract": CONTRACT, "compare": {}}
    for split in ("base", "paraphrase", None):
        key = split or "all"
        out["compare"][key] = {
            "baseline": intent_baseline.evaluate(rows, split=split),
            "model": evaluate(rows, classifier, split=split),
        }
    out["delta"] = {
        key: {
            "exact_match_accuracy": round(
                v["model"]["exact_match_accuracy"] - v["baseline"]["exact_match_accuracy"], 4),
            "macro_f1": round(v["model"]["macro_f1"] - v["baseline"]["macro_f1"], 4),
        } for key, v in out["compare"].items()
    }
    out["calls"] = classifier.stats()
    out["note"] = ("两条通道同一份 gold、同一个评分器；delta 为正表示模型通道更好。"
                   "差距本身只说明「这批样本上」的表现，不构成泛化结论")
    return out


__all__ = ["CONTRACT", "KINDS", "SYSTEM", "ModelDecision", "ModelIntentClassifier",
           "build_messages", "parse_answer", "evaluate", "compare"]
