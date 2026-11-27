"""N1–N7 节点覆盖：把「已提交的七步骨架」和「代码里真正的节点」对上。

为什么单独一层
--------------
工作流图回答"谁依赖谁"，但评审和用户问的是**"提交时说好的七步，现在哪几步
真的有执行体"**。这两件事在代码里没有自动对应关系：一条链可能有 8 个节点却
只覆盖 4 个 N 编号，也可能一个 N 都没覆盖却看起来"跑通了"。

本层只做映射与统计，**不改变任何工作流行为**：

- `MAPPING` 是人工登记表，键是 `(workflow_id, skill_id)`，值是 N 编号。
  登记错了会被 `check()` 抓到（同一个 N 在一条链里出现两次、N 编号越界）。
- `NOT_APPLICABLE` 显式记录"这条线这个 N 不适用"及其理由。提交材料要求
  「N 节点不适用时显式标注理由及覆盖，不悄悄降低门禁」——所以它是必填项，
  不是可以省略的注释。
- `coverage()` 按线输出：每个 N 对应哪些节点、这些节点能不能跑、缺哪个。

`status` 的三种值必须分清：
- `covered`   —— 有节点，且该节点当前可执行；
- `declared`  —— 有节点，但节点未绑定执行体（契约先行）；
- `missing`   —— 这条线根本没有对应节点，且未声明不适用。**这是真缺口。**
"""
from __future__ import annotations

from typing import Iterable, Mapping

CONTRACT = "n-lineage-v1"

#: 已提交的七步骨架（编号与含义来自 SUBMISSION_BASELINE §4，不改写）。
N_NODES: tuple[tuple[str, str, str], ...] = (
    ("N1", "输入解析与任务单", "校验代码/期间/报告类型，缺失或歧义就回问"),
    ("N2", "取得披露文件与来源", "文件字节身份 + 来源 URL/公告编号/披露日期"),
    ("N3", "逐字段核对口径", "代码/单位/币种/期间/审计状态/缺失值"),
    ("N4", "确定性计算", "金额、比例、同比、差额走注册 CalcSpec"),
    ("N5", "解释草稿", "只写话不写值；模型版与模板版必须分开标"),
    ("N6", "三方核验", "报告数字、计算结果、披露原文分别取证"),
    ("N7", "人工采纳与导出", "逐条采纳/存疑/驳回后才可导出正式报告"),
)

N_IDS: tuple[str, ...] = tuple(n[0] for n in N_NODES)

#: (workflow_id, skill_id) → N 编号。一个节点只归一个 N。
MAPPING: dict[tuple[str, str], str] = {
    ("wf.fin.verify", "task.intake"): "N1",
    ("wf.fin.verify", "source.acquire"): "N2",
    ("wf.fin.verify", "fin.fact.extract"): "N3",
    ("wf.fin.verify", "calc.run"): "N4",
    ("wf.fin.verify", "fin.explain.draft"): "N5",
    ("wf.fin.verify", "fin.claim.verify"): "N6",
    ("wf.fin.verify", "deliver.report"): "N7",
    ("wf.research.crosscheck", "task.intake"): "N1",
    ("wf.research.crosscheck", "source.acquire"): "N2",
    ("wf.research.crosscheck", "research.pair.compare"): "N4",
    ("wf.research.crosscheck", "deliver.report"): "N7",
    ("wf.wealth.review", "wealth.identity.check"): "N1",
    ("wf.wealth.review", "wealth.element.check"): "N3",
    ("wf.wealth.review", "wealth.product.review"): "N5",
    ("wf.wealth.review", "deliver.report"): "N7",
}

#: 这条线这个 N 不适用，以及**为什么**。理由不能是"暂时没做"。
NOT_APPLICABLE: dict[str, dict[str, str]] = {
    "wf.wealth.review": {
        "N2": "理财线核对的是产品要素表，不取得定期报告 PDF；"
              "产品说明书原文比对明确未实现",
        "N4": "理财线不做财报计算（无金额/比例/同比），核对对象是费率与适当性",
        "N6": "理财线**不做**原文三方核验：没有披露 PDF 与逐句引用，"
              "只有要素自洽；这是已知缺口，不是已完成的核验",
    },
    "wf.research.crosscheck": {
        "N3": "两期核对只比同一字段的披露值，字段级口径核对在 N2 的来源身份与 "
              "N4 的可比性判定里做，不另设字段核对节点",
        "N5": "投研线的解释由共用 grounded 答复承担，不在本条链上生成财报解释草稿",
        "N6": "两期的绑定核验由可比性判定承担（单位/币种/口径/期间），"
              "不重复做三方核验",
    },
}

#: 共用链不承担任何业务线的七步骨架，整条汇总为不适用。
#: 写在这里而不是留空，是因为「没有节点」和「不需要节点」是两件事。
NOT_APPLICABLE["wf.answer.grounded"] = {
    n: "共用「取证→有据作答」链：服务于任意业务线的作答出口，本身不是某条业务线的 N1–N7 实施"
    for n in N_IDS}

#: 共用辅助节点：不归 N1–N7，单独标注而不是硬塞进某个 N。
AUXILIARY: dict[str, str] = {
    "risk.signal.scan": "数值异常扫描：N4 之后的共用线索提示，不属于 N1–N7 的任何一步",
    "market.brief": "公开资料速览：取证辅助，出网需显式开启",
    "fin.answer.grounded": "带引用的答复：共用出口，不承担七步骨架中的某一步",
    "wealth.suitability.match": ("适当性硬约束判定：理财线特有，"
                                 "不对应 N1–N7 中的任何一步（不是三方核验）"),
}


def check() -> dict:
    """映射表自洽性。任何一条不成立就 ok=False，逐条给理由。"""
    problems: list[str] = []
    by_wf: dict[str, list[str]] = {}
    for (wf, skill), n in MAPPING.items():
        if n not in N_IDS:
            problems.append(f"{wf}/{skill} 映射到不存在的 N 编号 {n}")
        by_wf.setdefault(wf, []).append(n)
    for wf, ns in by_wf.items():
        dupes = sorted({x for x in ns if ns.count(x) > 1})
        if dupes:
            problems.append(f"{wf} 有 N 编号被两个节点同时占用：{dupes}")
    for wf, na in NOT_APPLICABLE.items():
        for n in na:
            if n not in N_IDS:
                problems.append(f"{wf} 声明了不存在的 N {n} 不适用")
            if n in by_wf.get(wf, ()):
                problems.append(f"{wf} 的 {n} 既登记了节点又声明不适用，自相矛盾")
    return {"contract": CONTRACT, "ok": not problems, "problems": problems,
            "mapped_nodes": len(MAPPING), "workflows": sorted(by_wf)}


def coverage(workflows: Iterable, skills, plans: Mapping[str, object] | None = None) -> dict:
    """按业务线输出每个 N 的覆盖状态。

    `plans` 可传入 `{wf_id: Plan}`（由调用方先算），避免本层重复编排；
    不传时按节点是否绑定执行体判断，不看整体 blocked（整体被别的节点拖住
    不代表这一步没实现）。
    """
    lines: list[dict] = []
    for wf in workflows:
        step_status = {}
        plan = (plans or {}).get(wf.wf_id) if plans else None
        if plan is not None:
            step_status = {s.skill_id: s.status for s in plan.steps}
        nodes = [n.skill_id for n in wf.nodes]
        rows: list[dict] = []
        for nid, title, intent in N_NODES:
            owners = [s for s in nodes if MAPPING.get((wf.wf_id, s)) == nid]
            if not owners:
                reason = (NOT_APPLICABLE.get(wf.wf_id) or {}).get(nid)
                rows.append({"n": nid, "title": title, "intent": intent,
                             "nodes": [], "status": ("not_applicable" if reason
                                                     else "missing"),
                             "reason": reason or "这条线没有对应节点，也未声明不适用"})
                continue
            detail = []
            for sid in owners:
                spec = skills.get(sid)
                run_status = step_status.get(sid)
                detail.append({
                    "skill_id": sid,
                    "name": spec.name if spec else sid,
                    "implemented": bool(spec and spec.implemented),
                    "step_status": run_status,
                    "side_effect": spec.side_effect if spec else None,
                })
            # `needs_confirmation` 不表示"没实现"，只表示"写节点等人点确认"。
            # 把它算成缺口会让"每条链都少一步"变成假象；但也不能当绿灯，
            # 所以在 reason 里单独写出来。
            ok = all(d["implemented"] and d["step_status"] in
                     (None, "ready", "ok", "needs_confirmation") for d in detail)
            pending = [d["skill_id"] for d in detail
                       if d["step_status"] == "needs_confirmation"]
            rows.append({"n": nid, "title": title, "intent": intent,
                         "nodes": detail,
                         "status": "covered" if ok else "declared",
                         "reason": "" if ok and not pending else (
                             "写节点待人工确认后才会执行" if pending
                             else "节点已登记但当前不可执行")})
        aux = [{"skill_id": s, "why": AUXILIARY[s]} for s in nodes if s in AUXILIARY]
        covered = sum(1 for r in rows if r["status"] == "covered")
        lines.append({
            "workflow_id": wf.wf_id, "name": wf.name, "line": wf.line,
            "entry": wf.entry, "nodes": rows, "auxiliary": aux,
            "counts": {
                "covered": covered,
                "declared": sum(1 for r in rows if r["status"] == "declared"),
                "missing": sum(1 for r in rows if r["status"] == "missing"),
                "not_applicable": sum(1 for r in rows if r["status"] == "not_applicable"),
            },
            "note": ("missing 表示这条线该补节点；declared 表示有契约无执行体；"
                     "not_applicable 必须在 NOT_APPLICABLE 里写明理由"),
        })
    return {"contract": CONTRACT, "n_nodes": [{"n": n, "title": t, "intent": i}
                                             for n, t, i in N_NODES],
            "lines": lines, "mapping_check": check(),
            "note": "覆盖统计只看节点本身是否有执行体，不把整条链 blocked 算作缺口"}


__all__ = ["CONTRACT", "N_NODES", "N_IDS", "MAPPING", "NOT_APPLICABLE",
           "AUXILIARY", "check", "coverage"]
