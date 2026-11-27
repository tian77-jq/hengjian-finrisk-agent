"""按场景真跑一段多轮对话，并当场判它。

这一层只做一件事：把「会话裁定 → 按轮作答 → 逐条判据」串成一次可复现的运行。
它不产出分数，也不改任何业务状态；跑完把每轮的裁定、答复与判定原样留下。
"""
from __future__ import annotations

from typing import Mapping

from ..grounded import answer_turn
from .dialogue_quality import evaluate, scenario, summarise
from .session import DialogueSessions

CONTRACT = "dialogue-run-v1"


def run_scenario(item: Mapping[str, object], registry, *, include_web: bool = False,
                  writer=None, sessions: DialogueSessions | None = None) -> dict:
    """跑一段场景。澄清轮不检索——`answer_turn` 自己会拒绝。"""
    runner = sessions or DialogueSessions()
    opened = runner.open(line=str(item.get("line") or "risk_review"))
    sid = opened["session_id"]
    rows: list[dict] = []
    for step in item.get("turns") or ():
        turn = runner.turn(sid, str(step.get("utterance") or ""),
                           step.get("slots") or {})
        answer = answer_turn(turn, registry, include_web=include_web, writer=writer)
        rows.append({"turn": turn, "answer": answer.as_dict()})
    report = evaluate(rows, scenario=str(item.get("id") or ""))
    report["session"] = {"session_id": sid, "line": opened["line"],
                         "workflow": opened["workflow"]}
    report["goal"] = str(item.get("goal") or "")
    report["transcript"] = [
        {"seq": row["turn"].get("seq"), "utterance": row["turn"].get("utterance"),
         "action": row["turn"].get("action"),
         "effective": row["turn"].get("effective"),
         "clarification": (row["turn"].get("clarification") or {}).get("question"),
         "answer_status": (row["answer"] or {}).get("status"),
         "answer_text": " ".join(str(c.get("text")) for c in
                                 ((row["answer"] or {}).get("claims") or [])),
         "gaps": (row["answer"] or {}).get("gaps")}
        for row in rows]
    return report


def run_all(registry, *, include_web: bool = False, writer=None) -> dict:
    """跑全部已登记场景，返回逐段报告与汇总。"""
    reports = [run_scenario(item, registry, include_web=include_web, writer=writer)
               for item in _all_scenarios()]
    summary = summarise(reports)
    return {"contract": CONTRACT, "reports": reports, "summary": summary,
            "note": "计数与逐条判定可复核；不构成对模型回答质量的验收结论"}


def _all_scenarios():
    from .dialogue_quality import SCENARIOS
    return SCENARIOS


def run_one(scenario_id: str, registry, *, include_web: bool = False,
            writer=None) -> dict:
    return run_scenario(scenario(scenario_id), registry, include_web=include_web,
                        writer=writer)
