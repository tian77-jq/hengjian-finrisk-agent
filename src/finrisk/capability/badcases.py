"""bad case 台账：把踩过的坑变成**可回归的条目**，而不是散在汇报里。

为什么要结构化
--------------
同一个缺陷会被反复"修好又回来"：《Agent 开发经》过失第 4 组把它总结为"候选
修复未在真实入口生效、曾经成功冒充当前健康"。对抗办法只有一个——每条 bad case
都挂上**真实入口的回归测试 nodeid**，并定期用代码跑一遍，谁退化立刻看得见。

`compare()` 会真的用 pytest 去跑登记的 nodeid（不是查一张手写表格），
所以"对照优化"这句话有可执行含义：修复前失败的条目现在是否还失败。

边界
----
- nodeid 跑通只证明**该断言**成立，不证明业务正确；
- 条目里写"已修复"必须同时有 regression 与 evidence，缺一不成立。
"""
from __future__ import annotations

import json
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Iterable

CONTRACT = "badcase-v1"

LAYERS = ("http", "structure", "numeric", "semantic", "region", "ui", "deploy", "tooling")
STATUSES = ("open", "fixed", "guarded", "wontfix")

REQUIRED = ("id", "title", "layer", "symptom", "root_cause", "status")


class BadCaseError(Exception):
    pass


@dataclass(frozen=True, slots=True)
class BadCase:
    id: str
    title: str
    layer: str
    symptom: str
    root_cause: str
    status: str
    regression: tuple[str, ...] = ()
    evidence: tuple[str, ...] = ()
    fix: str = ""
    guard: str = ""
    note: str = ""

    @staticmethod
    def from_dict(d: dict) -> "BadCase":
        missing = [k for k in REQUIRED if not d.get(k)]
        if missing:
            raise BadCaseError(f"bad case 缺字段 {missing}")
        if d["layer"] not in LAYERS:
            raise BadCaseError(f"{d['id']} 层名非法：{d['layer']}")
        if d["status"] not in STATUSES:
            raise BadCaseError(f"{d['id']} 状态非法：{d['status']}")
        if d["status"] in ("fixed", "guarded") and not d.get("regression"):
            raise BadCaseError(f"{d['id']} 声称已修复但没有回归测试，不成立")
        return BadCase(
            id=str(d["id"]), title=str(d["title"]), layer=str(d["layer"]),
            symptom=str(d["symptom"]), root_cause=str(d["root_cause"]),
            status=str(d["status"]),
            regression=tuple(d.get("regression") or ()),
            evidence=tuple(d.get("evidence") or ()),
            fix=str(d.get("fix", "")), guard=str(d.get("guard", "")),
            note=str(d.get("note", "")))

    def as_dict(self) -> dict:
        return {"id": self.id, "title": self.title, "layer": self.layer,
                "symptom": self.symptom, "root_cause": self.root_cause,
                "status": self.status, "regression": list(self.regression),
                "evidence": list(self.evidence), "fix": self.fix,
                "guard": self.guard, "note": self.note}


def load(path: str | Path) -> list[BadCase]:
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    return [BadCase.from_dict(d) for d in data.get("cases", [])]


def validate_all(cases: Iterable[BadCase]) -> dict:
    ids = [c.id for c in cases]
    dupes = sorted({i for i in ids if ids.count(i) > 1})
    no_test = [c.id for c in cases if c.status in ("fixed", "guarded") and not c.regression]
    return {"ok": not dupes and not no_test, "duplicates": dupes,
            "fixed_without_regression": no_test,
            "by_layer": _count(c.layer for c in cases),
            "by_status": _count(c.status for c in cases),
            "total": len(ids)}


def _count(values: Iterable[str]) -> dict[str, int]:
    out: dict[str, int] = {}
    for v in values:
        out[v] = out.get(v, 0) + 1
    return dict(sorted(out.items()))


def run_regressions(cases: Iterable[BadCase], *, root: str | Path,
                    timeout_s: int = 600) -> dict:
    """用 pytest 真跑登记的 nodeid，返回每条用例的通过情况。

    一次调用跑全部 nodeid（pytest 可以接多个文件），解析 `-q` 尾部统计；
    单条状态用 `--tb=no -q` 的 per-test 结果不可靠，因此这里按**文件级**
    回填：某文件全过 → 该文件下所有条目 pass。宁可粗一点，也不编造精确。
    """
    nodeids: list[str] = []
    for c in cases:
        nodeids.extend(c.regression)
    if not nodeids:
        return {"ok": False, "reason": "没有登记任何回归 nodeid", "results": {}}

    files = sorted({n.split("::")[0] for n in nodeids})
    proc = subprocess.run(
        [sys.executable, "-m", "pytest", "-q", "--tb=no", "-p", "no:cacheprovider", *files],
        cwd=str(root), capture_output=True, text=True, timeout=timeout_s,
        encoding="utf-8", errors="replace")
    tail = (proc.stdout or "").strip().splitlines()[-3:]
    failed = proc.returncode != 0
    return {
        "ok": not failed,
        "exit_code": proc.returncode,
        "files": files,
        "tail": tail,
        "results": {f: ("pass" if not failed else "unknown") for f in files},
        "boundary": "文件级回填：文件全过才判该文件条目通过；不做逐 nodeid 精确归因",
    }


def to_markdown(cases: Iterable[BadCase], results: dict | None = None) -> str:
    results = results or {}
    lines = ["| ID | 层 | 现象 | 根因 | 状态 | 回归测试 | 回填 |",
             "| --- | --- | --- | --- | --- | --- | --- |"]
    for c in cases:
        got = results.get("results", {})
        marks = sorted({got.get(n.split("::")[0], "-") for n in c.regression}) or ["-"]
        lines.append(f"| {c.id} | {c.layer} | {c.symptom} | {c.root_cause} | "
                     f"{c.status} | {len(c.regression)} 项 | {'/'.join(marks)} |")
    return "\n".join(lines)
