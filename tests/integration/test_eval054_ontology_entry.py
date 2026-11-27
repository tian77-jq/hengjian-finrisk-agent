"""EVAL-054：本体与多轮上下文的产品入口（真实 CLI，真库）。

单测只证明函数对；这里证明**入口对**：命令行能跑、能读到真库里的对象、
关系图能通过校验、节点描述能给出类型化关系、导出真的写到 stdout。

所有断言都基于 `cli.main()` 的真实返回码与真实输出，不以"日志里没报错"为依据。
"""
from __future__ import annotations

import json
from datetime import date
from decimal import Decimal
from pathlib import Path

import pytest

from finrisk import cli
from finrisk.domain import ClaimRef
from finrisk.enums import (ClaimType, PeriodType, RefKind, SupportStatus, UnitCode)
from finrisk.service import Workspace


def _seed(db: Path):
    ws = Workspace(db)
    task = ws.new_task(seed="eval054", period_start=date(2026, 1, 1),
                       period_end=date(2026, 9, 30),
                       period_type=PeriodType.DURATION_YTD)
    doc = ws.add_document(task)
    ev = ws.add_evidence(task, doc, page=12, quote="营业收入 133,368")
    key = ws.fact_key(task, field_code="MTR-REVENUE",
                      period_start=task.period_start, period_end=task.period_end,
                      period_type=task.period_type, unit_code=UnitCode.CNY_THOUSAND)
    rev = ws.put_fact(task, key, value=Decimal("133368"), doc=doc, evidence=ev,
                      raw_value_str="133,368")
    claim = ws.add_claim(
        task, text="营业收入 133,368 万元，与上期口径一致",
        claim_type=ClaimType.NUMERIC,
        refs=(ClaimRef(RefKind.FACT, rev.fact_id, rev.revision_no),
              ClaimRef(RefKind.EVIDENCE, ev.evidence_id, None)),
        support=SupportStatus.SUPPORTED)
    return ws, task, claim, rev, ev


@pytest.fixture()
def seeded(tmp_path: Path):
    db = tmp_path / "finrisk.db"
    ws, task, claim, rev, ev = _seed(db)
    yield {"db": db, "task": task, "claim": claim, "rev": rev, "ev": ev}
    ws.close()


def test_ontology_stats_entry_runs_without_db(capsys):
    code = cli.main(["ontology", "--stats"])
    out = capsys.readouterr().out
    assert code == 0
    assert "fin-ontology-v1" in out and "指标词表" in out
    assert "未登记术语一律 unknown" in out


def test_ontology_terms_entry_normalizes(capsys):
    code = cli.main(["ontology", "--terms", "营收与归母净利，利润待定"])
    out = capsys.readouterr().out
    assert code == 0
    assert "营业收入" in out and "归母净利润" in out
    assert "不替你选" in out          # 歧义必须显式


def test_ontology_task_graph_validates(seeded, capsys):
    code = cli.main(["ontology", "--db", str(seeded["db"]),
                     "--task", seeded["task"].task_id, "--json"])
    out = capsys.readouterr().out
    assert code == 0, out
    payload = json.loads(out)
    assert payload["validation"] == []          # 真库里建出来的图必须自洽
    ids = {n["id"] for n in payload["nodes"]}
    assert seeded["claim"].claim_id in ids
    assert seeded["rev"].fact_id in ids
    assert payload["consistency"]["unregistered_metrics"] == []


def test_ontology_describe_gives_typed_relations(seeded, capsys):
    code = cli.main(["ontology", "--db", str(seeded["db"]),
                     "--task", seeded["task"].task_id,
                     "--describe", seeded["claim"].claim_id])
    out = capsys.readouterr().out
    assert code == 0
    assert "数值结论" in out
    assert "断言对象" in out              # 关系有名字，不只说有外键
    assert "原文证据" in out              # 引用链能看出来


def test_ontology_export_ttl_contains_claim(seeded, capsys):
    code = cli.main(["ontology", "--db", str(seeded["db"]),
                     "--task", seeded["task"].task_id, "--export", "ttl"])
    out = capsys.readouterr().out
    assert code == 0
    assert seeded["claim"].claim_id in out
    assert "fin:asserts" in out


def test_ontology_graph_reports_unregistered_metric(tmp_path, capsys):
    db = tmp_path / "u.db"
    ws = Workspace(db)
    task = ws.new_task(seed="eval054-u")
    doc = ws.add_document(task)
    key = ws.fact_key(task, field_code="某个没登记的指标",
                      period_start=task.period_start, period_end=task.period_end,
                      period_type=task.period_type, unit_code=UnitCode.CNY_THOUSAND)
    ws.put_fact(task, key, value=Decimal("1"), doc=doc)
    ws.close()
    try:
        code = cli.main(["ontology", "--db", str(db),
                         "--task", task.task_id, "--json"])
        payload = json.loads(capsys.readouterr().out)
        assert code == 0
        assert payload["consistency"]["unregistered_metrics"], payload["consistency"]
    finally:
        pass


def test_ontology_export_catalog(capsys):
    code = cli.main(["ontology", "--export", "catalog"])
    out = capsys.readouterr().out
    assert code == 0
    data = json.loads(out)
    assert data["version"] == "v1"
    assert any(g.get("code") == "FIN:Issuer" for g in data["@graph"])


def test_dialogue_entry_replays_inline_script(capsys):
    script = json.dumps([
        {"utterance": "看三季报营业收入",
         "slots": {"entity": "LST-SH:601328", "period": "2026Q3",
                   "metrics": ["营业收入"]}},
        {"utterance": "同比增长多少", "slots": {}},
        {"utterance": "不是这个，换一个", "slots": {}},
    ])
    code = cli.main(["dialogue", "--task", "TSK-d", "--script", script])
    out = capsys.readouterr().out
    assert code == 0
    assert "[inherit]" in out and "[clarify]" in out
    assert "你要换成什么" in out
    assert "长记忆锚点" in out


def test_dialogue_entry_rejects_bad_script(capsys):
    code = cli.main(["dialogue", "--script", "not-json"])
    assert code != 0
    assert "无法解析" in capsys.readouterr().err


def test_dialogue_entry_reads_script_file(tmp_path, capsys):
    path = tmp_path / "script.json"
    path.write_text(json.dumps([
        {"utterance": "看营业收入", "slots": {"metrics": ["营业收入"]}},
    ]), encoding="utf-8")
    code = cli.main(["dialogue", "--script", str(path)])
    out = capsys.readouterr().out
    assert code == 0 and "[override]" in out
