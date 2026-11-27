"""缺口 5：计算输入持久化回读丢失口径。

现状（修复前）：
`CalcRepo._row` 把 currency、entity_id 还原为空串，period_start/period_end 还原成 date.min，
period_type 固定 INSTANT —— 回读出来的输入与计算时用的不是同一个东西。
"""
import sqlite3

import pytest

from finrisk.errors import SnapshotIncomplete
from finrisk.service import FactRef

from _helpers import fact, version


def test_snapshot_roundtrip_after_reopen(tmp_path):
    from finrisk.service import Workspace

    db = tmp_path / "finrisk.db"
    ws = Workspace(db)
    try:
        task = ws.new_task(seed="snap")
        doc = ws.import_document(task, file_sha256="b" * 64, page_count=24).document
        ocf = fact(ws, task, doc, field_code="ocf", value="212631")
        profit = fact(ws, task, doc, field_code="profit", value="74262")
        calc = ws.run_calc(task, "SPEC-001", {"ocf": FactRef.of(ocf),
                                              "profit": FactRef.of(profit)})
        calc_id = calc.calc_id
    finally:
        ws.close()

    ws2 = Workspace(db)
    try:
        loaded = ws2.store.calcs.get(task.task_id, calc_id)
        assert loaded.input_snapshot == "complete"
        by_role = {i.role: i for i in loaded.inputs}
        assert set(by_role) == {"ocf", "profit"}
        for inp in loaded.inputs:
            assert inp.currency == "CNY"
            assert inp.entity_id == ws2.entity(task)
            assert inp.period_start == task.period_start
            assert inp.period_end == task.period_end
            assert inp.period_type is task.period_type
            assert inp.unit_code.value == "CNY_MM"
            assert inp.kind.value == "fact"
            assert inp.revision_no == 1
            assert inp.ref_id in (ocf.fact_id, profit.fact_id)
        assert by_role["ocf"].value == 212631
        assert by_role["profit"].value == 74262
    finally:
        ws2.close()


def test_unit_conversion_keeps_source_value(ws, task, doc):
    """一个输入是「元」、另一个是「百万元」时，标准化值与原始值都要能追溯。"""
    ocf = fact(ws, task, doc, field_code="ocf", value="212631000000",
               unit=__import__("finrisk.enums", fromlist=["UnitCode"]).UnitCode.CNY)
    profit = fact(ws, task, doc, field_code="profit", value="74262")
    calc = ws.run_calc(task, "SPEC-001", {"ocf": FactRef.of(ocf),
                                          "profit": FactRef.of(profit)})
    by_role = {i.role: i for i in ws.store.calcs.get(task.task_id, calc.calc_id).inputs}
    assert by_role["profit"].value == 74262000000          # 标准化到「元」
    assert by_role["profit"].source_value == 74262         # 原始披露值
    assert by_role["profit"].source_unit_code.value == "CNY_MM"
    assert by_role["profit"].unit_code.value == "CNY"
    assert str(calc.result) == "2.8633"


def test_legacy_row_is_flagged_not_silently_defaulted(ws, task, doc):
    """v1 库里的旧行缺口径列：读取时必须显式标记为不完整，而不是填 date.min。"""
    ocf = fact(ws, task, doc, field_code="ocf", value="212631")
    profit = fact(ws, task, doc, field_code="profit", value="74262")
    calc = ws.run_calc(task, "SPEC-001", {"ocf": FactRef.of(ocf),
                                          "profit": FactRef.of(profit)})
    # 模拟 v1 写入：把新增列清空
    ws.store.conn.execute(
        "UPDATE calc_input SET currency=NULL, entity_id=NULL, period_start=NULL,"
        " period_end=NULL, period_type=NULL, source_value=NULL, source_unit_code=NULL,"
        " snapshot_complete=0 WHERE calc_id=?", (calc.calc_id,))

    loaded = ws.store.calcs.get(task.task_id, calc.calc_id)
    assert loaded.input_snapshot == "legacy_incomplete"
    assert loaded.inputs == ()
    with pytest.raises(SnapshotIncomplete):
        ws.store.calcs.get(task.task_id, calc.calc_id, strict_snapshot=True)
