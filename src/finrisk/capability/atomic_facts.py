"""原子事实分解与归因覆盖：把"一句话里几个数"变成可数的检查。

方法来源（只借鉴思路，未拷贝代码或数据）
--------------------------------------
- FActScore（Min et al., EMNLP 2023）：把长文本拆成**原子事实**再逐条判支持度，
  比整句判分更能定位"哪一句没根据"。
- Attributed QA / RAG 归因评估的常见做法：要求每个断言绑定证据片段，并单独统计
  "有数字但没有出处"的比例。

本模块的差异：**不调模型**。分解用确定性规则（数字+单位+最近的谓语短语），
支持度用证据片段的字面覆盖判定。所以它只能回答"这个数有没有出现在证据里"，
不能回答"这个数用得对不对"——后者的判定属于 D1，仍未闭合。

边界
----
- 覆盖 ≠ 正确：数字在证据里出现，不代表期间/口径/单位都对；
- 只处理阿拉伯数字与常见中文单位，百分比与"个百分点"分开计；
- 输出仅为诊断，不改变任何裁决。
"""
from __future__ import annotations

import re
from dataclasses import dataclass

CONTRACT = "atomic-facts-v1"

_NUM = re.compile(
    r"(?<![0-9.])(-?\d{1,3}(?:,\d{3})*(?:\.\d+)?|-?\d+(?:\.\d+)?)\s*"
    r"(亿元|万元|百万元|千元|元|%|％|个百分点|倍|bp|BP|个基点)?")

#: 取数字前面这段作为"主语线索"，截到最近的标点或 18 字。
_CLAUSE_SPLIT = re.compile(r"[，。；、,.;:：!？?\n]")


@dataclass(frozen=True, slots=True)
class Atom:
    index: int
    number: str
    unit: str
    subject: str
    start: int
    end: int

    def as_dict(self) -> dict:
        return {"index": self.index, "number": self.number, "unit": self.unit,
                "subject": self.subject, "span": [self.start, self.end]}


def _subject_of(text: str, start: int) -> str:
    left = text[:start]
    cut = max((m.end() for m in _CLAUSE_SPLIT.finditer(left)), default=0)
    return left[cut:].strip()[:24]


def split_atomic(text: str) -> list[Atom]:
    atoms: list[Atom] = []
    for i, m in enumerate(_NUM.finditer(text or "")):
        number = m.group(1).replace(",", "")
        unit = m.group(2) or ""
        atoms.append(Atom(index=i, number=number, unit=unit,
                          subject=_subject_of(text, m.start()),
                          start=m.start(), end=m.end()))
    return atoms


def _norm(s: str) -> str:
    return re.sub(r"[\s,，]", "", s or "")


def coverage(atoms: list[Atom], evidence: list[str]) -> dict:
    """每个原子事实在证据片段里的字面覆盖情况。

    只有"数字与其单位同时出现"才算覆盖：单位不同（元 vs 万元）是**不同事实**，
    这是本项目 P2–P4 那类误判的直接来源。
    """
    pool = _norm(" ".join(evidence))
    items = []
    for a in atoms:
        num_hit = _norm(a.number) in pool
        unit_hit = (not a.unit) or _norm(a.unit) in pool
        items.append({**a.as_dict(), "number_in_evidence": num_hit,
                      "unit_in_evidence": unit_hit,
                      "covered": bool(num_hit and unit_hit)})
    covered = sum(1 for i in items if i["covered"])
    return {
        "contract": CONTRACT,
        "atoms": items,
        "atom_count": len(items),
        "covered_count": covered,
        "uncovered_count": len(items) - covered,
        "coverage_rate": round(covered / len(items), 4) if items else None,
        "uncovered_indices": [i["index"] for i in items if not i["covered"]],
        "diagnostic_only": True,
        "boundary": "字面覆盖≠数值正确；期间/口径/单位一致性仍属未闭合的 D1",
    }


def analyze(text: str, evidence: list[str]) -> dict:
    return coverage(split_atomic(text), evidence)
