"""EVAL-047：三份真实财报的报告期推断与字段覆盖（真实 CLI 入口）。

这条用例存在的理由：EVAL-046 测出"完整抽取 1/3"，根因不是版式不支持，
而是任务期间被硬编码成 2026Q3。修完后必须有一条**真实产品入口**的用例
把这个结论钉住，否则下次改解析又会悄悄退回去。

样本放在 `var/e2e-samples/`（工作区数据，不进 source_hash）；缺失时跳过，
不静默通过。
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
from datetime import date
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
SAMPLES = ROOT / "var" / "e2e-samples"

# 实测基线（2026-11-15，EVAL-047）。改动导致数字下降时必须解释，不能直接改期望。
EXPECTED = {
    "601328_2026Q3.pdf": {"sha256": "442abf9f", "end": "2026-09-30",
                          "label": "第三季度", "ok_fields": 11, "claims": 3},
    "601328_2026H1.pdf": {"sha256": "480ad771", "end": "2026-06-30",
                          "label": "半年度", "ok_fields": 8, "claims": 3},
    "601328_2025Q3.pdf": {"sha256": "4aeaa726", "end": "2025-09-30",
                          "label": "第三季度", "ok_fields": 10, "claims": 3},
}

ENV = {**os.environ, "PYTHONPATH": str(ROOT / "src"),
       "PYTHONIOENCODING": "utf-8", "PYTHONUTF8": "1"}
ENV.pop("FINRISK_ROLE_JEV_PROXY", None)


def _run_extract(pdf: Path, db: Path, out: Path, seed: str) -> dict:
    proc = subprocess.run(
        [sys.executable, "-m", "finrisk.cli", "extract", str(pdf),
         "--db", str(db), "--seed", seed, "--out", str(out), "--json"],
        cwd=str(ROOT), capture_output=True, text=True,
        encoding="utf-8", errors="replace", env=ENV, timeout=600)
    assert proc.returncode == 0, f"抽取失败 rc={proc.returncode}\n{proc.stderr[-2000:]}"
    return json.loads(proc.stdout)


@pytest.fixture(scope="module")
def results(tmp_path_factory):
    if not SAMPLES.exists():
        pytest.skip(f"样本目录不存在：{SAMPLES}")
    base = tmp_path_factory.mktemp("e047")
    db = base / "wb.db"
    out: dict[str, dict] = {}
    for name in EXPECTED:
        pdf = SAMPLES / name
        if not pdf.exists():
            pytest.skip(f"样本缺失：{pdf}")
        out[name] = _run_extract(pdf, db, base / f"out-{name}", f"e047-{name}")
    return out


@pytest.mark.parametrize("name", list(EXPECTED))
def test_report_period_is_inferred_from_title(results, name):
    """期间必须来自文档标题，而不是代码里的常量。"""
    exp = EXPECTED[name]
    got = results[name]["report_period"]
    assert got["end"] == exp["end"], got
    assert got["label"] == exp["label"], got
    assert got["evidence"].startswith("20"), got


@pytest.mark.parametrize("name", list(EXPECTED))
def test_source_identity_matches_sample(results, name):
    assert results[name]["document"]["sha256"].startswith(EXPECTED[name]["sha256"])


@pytest.mark.parametrize("name", list(EXPECTED))
def test_field_coverage_does_not_regress(results, name):
    ok = [f for f in results[name]["fields"] if f["status"] == "ok"]
    assert len(ok) == EXPECTED[name]["ok_fields"], \
        f"{name} 抽取字段数变化：{len(ok)} != {EXPECTED[name]['ok_fields']}，" \
        f"实际 {[f['code'] for f in ok]}"


@pytest.mark.parametrize("name", list(EXPECTED))
def test_every_sample_produces_conclusions(results, name):
    """EVAL-046 时只有 A 有结论（3/0/0）；修完三份都必须出结论。"""
    claims = results[name]["claims"]
    assert len(claims) == EXPECTED[name]["claims"], \
        f"{name} 结论数 {len(claims)}，期望 {EXPECTED[name]['claims']}"


@pytest.mark.parametrize("name", list(EXPECTED))
def test_all_six_specs_are_applied(results, name):
    """六条规格全部可计算——缺输入就不该是 applied。"""
    status = {c["code"]: c["status"] for c in results[name]["calculations"]}
    assert len(status) == 6, status
    not_applied = {k: v for k, v in status.items() if v != "applied"}
    assert not not_applied, f"{name} 仍有规格未 applied：{not_applied}"


def test_conclusions_stay_pending_and_never_self_reviewed(results):
    """抽取层不得自证已复核：结论一律待复核。"""
    for name, payload in results.items():
        for c in payload["claims"]:
            assert c["review_state"] not in ("reviewed", "approved"), \
                f"{name} 出现非待复核结论：{c}"


def test_h1_yoy_column_is_bound_to_current_period_not_prior():
    """半年报主表的"增减(%)"列必须绑定本期（2026H1），不是上期（2025H1）。

    B 的表头把"增减(%)"排在 2025 年列之后，按"左边最近"继承会绑错期间（BC-014）。
    这是结构层断言：端到端取值恰好能被另一张表兜住，看不出差异，但列期间错了。
    """
    from finrisk.pdf.objects import PdfDocument
    from finrisk.pdf.tables import find_tables, normalize_label
    from finrisk.pdf.text import extract_page

    pdf = SAMPLES / "601328_2026H1.pdf"
    if not pdf.exists():
        pytest.skip(f"样本缺失：{pdf}")
    doc = PdfDocument(pdf.read_bytes())
    ends: list[date] = []
    for t in find_tables(extract_page(doc, 8)):       # 第 9 页：主要会计数据
        if not any(normalize_label(r.label).startswith("营业收入") for r in t.rows):
            continue
        for c in t.columns:
            if c.kind == "yoy" and c.period is not None:
                ends.append(c.period.end)
    assert ends, "主要会计数据表没有识别出任何同比列期间"
    assert date(2026, 6, 30) in ends, f"同比列未绑定本期：{ends}"
    assert date(2025, 6, 30) not in ends, f"同比列被绑到上期：{ends}"
