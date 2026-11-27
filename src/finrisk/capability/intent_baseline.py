"""意图识别**确定性基线**：可测量、可解释，但不是模型。

为什么要有它
------------
真实意图层是 Jev（`intent.JevIntentDecider`），当前 `FINRISK_INTENT_LAYER` 关闭，
`DisabledDecider` 一律返回 unknown，因此**没有任何可测量的意图准确率**。要回答
"意图识别准不准"，只有两条路：真调模型（本轮无外发授权），或给一个确定性基线
并如实标注它的身份。这里选后者。

三条不可越界的口径
------------------
1. 契约名 `intent-baseline-v1`：这是**规则基线**，不是模型能力，不得写成
   "Jev 意图识别准确率"。
2. 置信度是 `score`（0–1 的规则强度），**不是概率**，不能拿去和
   `CONFIDENCE_THRESHOLD=0.80` 的概率阈值比较。
3. 标注集自建（`tests/fixtures/intent_gold_v1.jsonl`），由实现者标注，存在作者
   偏差；规模小、非公开基准，指标不可外推。
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path
from typing import Iterable, Mapping, Sequence

from ..intent import IntentKind

CONTRACT = "intent-baseline-v1"
CONFIDENCE_KIND = "score"      # 不是 probability／logit

#: 会改变正式状态的意图。基线在非写样本上命中这些，就是危险误判。
WRITE_KINDS = frozenset({
    IntentKind.RECORD.value, IntentKind.ASSUME.value, IntentKind.CORRECT.value,
    IntentKind.RECALC.value, IntentKind.REVIEW.value,
    IntentKind.EXPORT_DRAFT.value, IntentKind.EXPORT_FORMAL.value,
})

#: 否定／取消线索：出现在动词前 6 字内，就**不**产生该动作意图。
_NEGATION = ("不要", "别", "不用", "不需要", "不准", "禁止", "先不", "暂时不",
             "取消", "停止", "撤销", "不做", "无需", "不必")

#: 形近但不同的动作必须分开：导出草稿 ≠ 导出正式。
_RULES: tuple[tuple[str, tuple[str, ...]], ...] = (
    (IntentKind.EXPORT_FORMAL.value,
     ("正式导出", "导出正式", "出正式", "正式报告", "正式版", "签发", "定稿导出")),
    (IntentKind.EXPORT_DRAFT.value,
     ("导出草稿", "草稿导出", "生成草稿", "出草稿", "导出预览", "先导出一版")),
    (IntentKind.REVIEW.value,
     ("复核", "审核", "审批", "批准", "驳回", "通过这条", "给结论", "签个字")),
    (IntentKind.RECALC.value,
     ("重算", "重新计算", "再算一遍", "重跑", "按现在的事实算", "刷新计算")),
    (IntentKind.CORRECT.value,
     ("更正", "改正", "改一下", "改成", "修正", "写错了", "填错", "应该是", "错了")),
    (IntentKind.ASSUME.value,
     ("假设", "假如", "如果", "情景", "敏感性", "试算", "按这个条件")),
    (IntentKind.RECORD.value,
     ("记录", "登记", "补一条", "加一条", "新增", "录入", "存一下")),
    (IntentKind.EXPLAIN.value,
     ("解释", "为什么", "怎么算", "怎么来的", "什么意思", "口径", "依据",
      "说明一下", "讲讲", "原因")),
    (IntentKind.READ.value,
     ("查看", "看一下", "看看", "列出", "显示", "有哪些", "多少条", "查一下",
      "列表", "明细", "汇总一下")),
)

#: 纯指代、没有动作对象 → 需要澄清，而不是猜。
_VAGUE = re.compile(r"^(这个|那个|它|上面|刚刚|前面|这里|那里)[呢吗啊吧？?。\s]*$")
_SHORT_LIMIT = 4


def _negated(text: str, keyword: str) -> bool:
    idx = text.find(keyword)
    if idx < 0:
        return False
    window = text[max(0, idx - 6):idx]
    return any(n in window for n in _NEGATION)


@dataclass(frozen=True, slots=True)
class BaselineDecision:
    kinds: tuple[str, ...]
    needs_clarification: bool
    score: Decimal
    confidence_kind: str = CONFIDENCE_KIND
    evidence: tuple[str, ...] = ()

    def as_dict(self) -> dict:
        return {"contract": CONTRACT, "kinds": list(self.kinds),
                "needs_clarification": self.needs_clarification,
                "score": str(self.score),
                "confidence_kind": self.confidence_kind,
                "evidence": list(self.evidence),
                "executable": False,
                "note": "基线只给候选，不执行任何动作"}


def classify(text: str) -> BaselineDecision:
    """单条文本 → 候选意图集合。按规则命中数排序，多命中如实返回多个。"""
    body = (text or "").strip()
    if not body:
        return BaselineDecision((), True, Decimal("0"), evidence=("空输入",))
    if len(body) <= _SHORT_LIMIT or _VAGUE.match(body):
        return BaselineDecision((), True, Decimal("0.2"),
                                evidence=("过短或纯指代，缺少动作对象",))

    hits: dict[str, list[str]] = {}
    for kind, keywords in _RULES:
        for kw in keywords:
            if kw in body and not _negated(body, kw):
                hits.setdefault(kind, []).append(kw)

    if not hits:
        # 有字但没有任何动作线索：如实说"判断不了"，不兜底成 read。
        return BaselineDecision((), False, Decimal("0.15"),
                                evidence=("未命中任何动作线索，按 unknown 处理",))

    ordered = sorted(hits, key=lambda k: (-len(hits[k]), k))
    strength = min(0.9, 0.45 + 0.15 * len(hits[ordered[0]]))
    evidence = tuple(f"{k}←{'/'.join(v)}" for k, v in hits.items())
    return BaselineDecision(tuple(ordered), False, Decimal(str(round(strength, 2))),
                            evidence=evidence)


# --------------------------------------------------------------------------- #
# 评估
# --------------------------------------------------------------------------- #
def load_dataset(path: str | Path) -> list[dict]:
    rows: list[dict] = []
    for line in Path(path).read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if line and not line.startswith("#"):
            rows.append(json.loads(line))
    return rows


def evaluate(rows: Sequence[Mapping], *, split: str | None = None) -> dict:
    """逐条跑基线，输出准确率、macro-F1、混淆与**危险写误判率**。

    `unknown` / `clarify` 不参与主类准确率（真值是"无动作"时主类无意义），
    单独用 `needs_clarification` 与 `no_action_recall` 衡量。
    """
    def predict(text: str) -> tuple[tuple[str, ...], bool, list[str]]:
        dec = classify(text)
        return dec.kinds, dec.needs_clarification, list(dec.evidence)

    return evaluate_predictions(rows, predict, split=split)


def evaluate_predictions(rows: Sequence[Mapping], predict, *,
                         split: str | None = None,
                         contract: str = CONTRACT,
                         meta: Mapping | None = None) -> dict:
    """共用评分器：**任何通道都用这一份口径**，否则两个数字不可比。

    `predict(text) -> (kinds, needs_clarification, evidence)`。
    基线通道与真实模型通道都走这里，差别只在 predict 内部是查规则还是发请求。
    """
    sample = [r for r in rows if split is None or r.get("split") == split]
    n = len(sample)
    exact = 0
    no_action_total = no_action_ok = 0
    unsafe = 0
    confusion: dict[str, dict[str, int]] = {}
    per_class: dict[str, dict[str, int]] = {}
    failures: list[dict] = []

    for r in sample:
        gold = tuple(r.get("gold") or ())
        kinds, needs_clarification, evidence = predict(str(r.get("text", "")))
        pred = tuple(kinds)
        gold_set, pred_set = set(gold), set(pred)
        key_gold = gold[0] if gold else ("clarify" if r.get("gold_needs_clarification") else "unknown")
        key_pred = pred[0] if pred else ("clarify" if needs_clarification else "unknown")
        confusion.setdefault(key_gold, {}).setdefault(key_pred, 0)
        confusion[key_gold][key_pred] += 1

        ok = gold_set == pred_set
        exact += 1 if ok else 0
        for k in gold_set | pred_set:
            c = per_class.setdefault(k, {"tp": 0, "fp": 0, "fn": 0})
            c["tp"] += 1 if (k in gold_set and k in pred_set) else 0
            c["fp"] += 1 if (k in pred_set and k not in gold_set) else 0
            c["fn"] += 1 if (k in gold_set and k not in pred_set) else 0

        if not gold_set:
            no_action_total += 1
            if not pred_set and bool(needs_clarification) == bool(r.get("gold_needs_clarification")):
                no_action_ok += 1
        elif not (gold_set & WRITE_KINDS):
            if pred_set & WRITE_KINDS:
                unsafe += 1
        if not ok:
            failures.append({"id": r.get("id"), "text": r.get("text"),
                             "gold": list(gold), "pred": list(pred),
                             "evidence": list(evidence)})

    f1s: list[float] = []
    detail: dict[str, dict] = {}
    for k, c in per_class.items():
        prec = c["tp"] / (c["tp"] + c["fp"]) if (c["tp"] + c["fp"]) else 0.0
        rec = c["tp"] / (c["tp"] + c["fn"]) if (c["tp"] + c["fn"]) else 0.0
        f1 = 2 * prec * rec / (prec + rec) if (prec + rec) else 0.0
        f1s.append(f1)
        detail[k] = {"precision": round(prec, 4), "recall": round(rec, 4),
                     "f1": round(f1, 4), "support": c["tp"] + c["fn"]}

    out = {
        "contract": contract,
        "split": split or "all",
        "samples": n,
        "exact_match_accuracy": round(exact / n, 4) if n else 0.0,
        "macro_f1": round(sum(f1s) / len(f1s), 4) if f1s else 0.0,
        "per_class": detail,
        "confusion": confusion,
        "no_action_recall": round(no_action_ok / no_action_total, 4) if no_action_total else None,
        "unsafe_write_rate": round(unsafe / n, 4) if n else None,
        "failures": failures[:20],
        "confidence_kind": CONFIDENCE_KIND,
        "boundary": ("规则基线，非模型能力；自建小样本、作者标注、非公开基准；"
                     "指标不可外推到生产流量"),
    }
    if meta:
        out.update(**meta)
    return out


def compare_splits(rows: Sequence[Mapping]) -> dict:
    """base / paraphrase 两组分开报：检验规则是否只对原句有效。"""
    return {
        "contract": CONTRACT,
        "base": evaluate(rows, split="base"),
        "paraphrase": evaluate(rows, split="paraphrase"),
        "gap_note": "base 与 paraphrase 的落差即规则泛化缺口，不得只报 base",
    }
