"""Phase 3A 真实浏览器检查：用本机 Chrome 打开工作台，按 A–R 走一遍。

说明（不要混淆）：
- 这是**脚本驱动的浏览器操作**，不是"真实用户独立验收"；
- 目的是证明页面能打开、按钮真的调用服务端、状态真的变化、产物真的落盘；
- 人审动作在演练工作区发生，产物会被标为演练样例。

用法：`.venv/Scripts/python.exe tools/phase3a_browser_check.py --out docs/screenshots`
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "tools"))

from cdp import CDP                                    # noqa: E402
from finrisk.exportcheck import (ExportRejectCheck, SnapshotIdentityCheck,  # noqa: E402
                                 is_full_digest)
from finrisk.web.server import Sample, Workbench, make_server   # noqa: E402

PDF = Path(r"D:\Financial Agent\ECV2026-财报核验风险线索Agent\data\601328_2026Q3.pdf")

RESULTS: list[tuple[str, bool, str]] = []


def step(code: str, title: str, ok: bool, detail: str = "") -> None:
    RESULTS.append((f"{code} {title}", bool(ok), detail))
    print(f"[{'PASS' if ok else 'FAIL'}] {code} {title}" + (f" —— {detail}" if detail else ""))


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser()
    p.add_argument("--out", default="docs/screenshots")
    p.add_argument("--db", default="var/browser-check/workbench.db")
    p.add_argument("--keep", action="store_true", help="保留库文件（默认保留，便于回看）")
    args = p.parse_args(argv)

    # 每次运行落独立 run 目录（时间戳），失败也保留已完成步骤/异常/失败项。
    # 注意：默认参数 args.out 是字符串 "docs/screenshots"，直接比对原始参数，
    # 不要拿 Path 化后的 str(out)（Windows 下会变成 "docs\\screenshots" 而不匹配）。
    if not args.out or args.out == "docs/screenshots":
        stamp = time.strftime("%Y%m%d-%H%M%S")
        out = ROOT / "var" / "browser-check-runs" / f"run-{stamp}"
    else:
        out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)

    # 每次运行清空上一次遗留的产物目录，避免历史报告行污染"受控快照定位"判定。
    # 快照 ID 由内容幂等决定（同一 task/version/digest 复用同一 ID），遗留的同身份
    # 报告行会让"本次导出行"的定位产生歧义；清空后单次运行内只会有当前快照行。
    _reports_scratch = ROOT / "var" / "browser-check" / "reports"
    if _reports_scratch.is_dir():
        for _f in _reports_scratch.glob("*"):
            try:
                if _f.is_file():
                    _f.unlink()
            except OSError:
                pass
    db = Path(args.db)
    db.parent.mkdir(parents=True, exist_ok=True)
    if db.exists():
        db.unlink()

    app = Workbench(db=db, out_dir=db.parent / "reports",
                    samples=(Sample(PDF, "2026-01-01", "2026-09-30", "样例季报 601328 2026Q3"),),
                    allow_files=(PDF,), requested_mode="drill",
                    reviewer="browser-script", port=0)
    httpd = make_server(app)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{app.port}"
    print(f"工作台：{base}（库 {db}，模式 {app.requested_mode}）")

    cdp = CDP()
    run_exc = None
    try:
        cdp.goto(base + "/")
        cdp.wait_for("document.querySelector('#import-box button') !== null")

        def write_wait(selector: str, text: str, timeout: float = 120) -> None:
            """先清空提示条，再点按钮，避免把上一次的提示当成这一次的结果。"""
            cdp.js("(() => { const t = document.querySelector('#toast');"
                   " t.className = 'toast'; t.innerText = ''; })()")
            cdp.click(selector)
            cdp.wait_for("document.querySelector('#toast').innerText.includes("
                         + json.dumps(text) + ")", timeout=timeout)

        def report_rows() -> list[dict]:
            """读页面产物表的受控行：快照 ID / 版本 / 摘要 / 资格 / 状态 / 文件引用。"""
            rows = cdp.js("""(() => [...document.querySelectorAll('#reports-table tbody tr')]
              .map(tr => {
                const tds = tr.querySelectorAll('td');
                if (tds.length < 5) return null;
                const first = tds[0].childNodes[0];
                const hint = (tds[0].querySelector('.hint')||{innerText:''}).innerText;
                const m = hint.match(/v(\\d+)\\s*·\\s*([0-9a-f]+)/);
                return {snapshot_id: first ? first.textContent.trim() : '',
                        version: m ? m[1] : '',
                        digest8: m ? m[2] : '',
                        kind_qual: tds[1].innerText,
                        status: tds[2].innerText,
                        file: tds[4].innerText.trim()};
              }).filter(Boolean))()""") or []
            return rows

        # ---- A 打开页面、导入样例 --------------------------------------
        title = cdp.text("#task-head h1")
        cdp.shot(out / "01-empty-workspace.png")
        step("A1", "页面可打开（无任务时给出导入入口）",
             "没有打开的任务" in title, title.strip())

        cdp.click("#import-box button")
        cdp.wait_for("document.querySelectorAll('#facts-table tbody tr[data-fact]').length > 0",
                     timeout=120)
        head = cdp.text("#task-head h1")
        meta = cdp.text(".meta-grid")
        task_line = cdp.js("document.querySelector('.task-item .tid').innerText")
        cdp.shot(out / "02-task-imported.png")
        step("A2", "导入后显示真实任务与文档身份",
             "TSK-" in (task_line or "") and "sha256" in meta.lower().replace("文件哈希", "sha256")
             or "sha256" in meta, f"{head.strip()} / {task_line}")
        step("A3", "任务区展示公司、报告期、task_id、版本、文档哈希",
             all(k in meta for k in ("公司", "报告期", "任务 ID", "文件哈希")),
             "元信息齐全")

        n_facts = cdp.js("document.querySelectorAll('#facts-table tbody tr[data-fact]').length")
        step("A4", "事实表列出抽取结果", n_facts >= 10, f"{n_facts} 条事实")

        # ---- B 查看不改状态 -------------------------------------------
        before = cdp.js("document.querySelector('#task-head .meta-grid').innerText")
        cdp.click("#tabs button[data-tab='claims']")
        cdp.wait_for("document.querySelectorAll('#claims-table tbody tr[data-claim]').length > 0")
        cdp.click("#tabs button[data-tab='facts']")
        cdp.click("#facts-table tbody tr[data-fact]")
        cdp.wait_for("document.querySelector('#fact-detail .quote') !== null")
        after = cdp.js("document.querySelector('#task-head .meta-grid').innerText")
        cdp.shot(out / "03-fact-detail.png")
        step("B", "查看事实/结论不改版本与复核计数", before == after,
             "切换标签、打开详情后元信息未变")

        detail = cdp.text("#fact-detail")
        step("B2", "事实详情给出原文片段、页/行/列定位与修订历史",
             "原文片段" in detail and "修订历史" in detail and "证据" in detail)

        # ---- C 确认一条事实 -------------------------------------------
        write_wait("#fact-detail [data-act='confirm']", "已确认")
        conf = cdp.js("document.querySelector('#facts-table tbody tr[data-fact]').innerText")
        cdp.shot(out / "04-fact-confirmed.png")
        step("C", "确认事实后可回读状态（演练库落规则确认，不是人工确认）",
             "规则确认" in conf, conf.replace("\n", " / ")[:80])

        # ---- D 修改一条事实 → 下游失效 --------------------------------
        target = cdp.js("""(() => {
            const rows = [...document.querySelectorAll('#facts-table tbody tr[data-fact]')];
            // 词边界精确匹配：net_profit_parent 不许命中 net_profit_parent_deducted
            const row = rows.find(r => r.dataset.fact && /\\bnet_profit_parent\\b/.test(r.innerText));
            if (!row) return null;
            row.click();
            return row.dataset.fact;
        })()""")
        cdp.wait_for("document.querySelector('#revise-value') !== null")
        cdp.fill("#revise-value", "90000")
        cdp.fill("#revise-reason", "浏览器检查：脚本改写，用于验证原文不一致标记")
        write_wait("#fact-detail [data-act='revise']", "失效计算")
        # 等待条件绑定**对象标识**：是这个 fact 的详情面板出现它的修订号 r2 与
        # raw_mismatch 标记，而不是任何通用 toast 文字（3B.1 执行器修复）。
        for token in ("r2", "raw_mismatch"):
            try:
                cdp.wait_for(
                    "document.querySelector('#fact-detail').innerText.includes("
                    + json.dumps(token) + ")", timeout=20)
            except Exception:                # noqa: BLE001 - 超时就按实际内容断言
                pass
        toast = cdp.text("#toast")
        history = cdp.text("#fact-detail")
        # 行级核对：刚才点击的那条 fact（对象 ID = target）现在确实显示修订
        row_after = cdp.js("""(() => {
            const r = [...document.querySelectorAll('#facts-table tbody tr[data-fact]')]
              .find(x => x.dataset.fact === %s);
            return r ? r.innerText : '';
        })()""" % json.dumps(target))
        cdp.shot(out / "05-fact-revised.png")
        step("D1", "修改事实后追加修订并保留原文（绑定对象 ID：目标行显示改后值）",
             "r2" in history and "使用自然语言" not in history
             and bool(target) and "90000" in row_after and "74,262" in history,
             f"target={target}")
        step("D2", "改写值与原文不一致时给出标记与失效统计",
             "raw_mismatch" in history, toast.replace("\n", " ")[:90])

        # ---- E 无关指标不被误伤 ---------------------------------------
        cdp.click("#tabs button[data-tab='claims']")
        cdp.wait_for("document.querySelectorAll('#claims-table tbody tr[data-claim]').length > 0")
        states = cdp.js("""(() => [...document.querySelectorAll('#claims-table tbody tr[data-claim]')]
            .map(r => r.innerText))()""")
        revenue = next((s for s in states if "M-REVENUE-YOY" in s), "")
        profit = next((s for s in states if "M-OCF-PROFIT" in s), "")
        cdp.shot(out / "06-claims-after-edit.png")
        step("E", "改净利润只作用于相关指标，营业收入结论仍在",
             "M-REVENUE-YOY" in revenue and "M-OCF-PROFIT" in profit,
             "两条结论都在表中")

        # ---- F 重算 → 新结论待复核 ------------------------------------
        cdp.click("#tabs button[data-tab='export']")
        cdp.wait_for("document.querySelector('#btn-recalc') !== null")
        write_wait("#btn-recalc", "已重算")
        cdp.click("#tabs button[data-tab='claims']")
        cdp.wait_for("document.querySelectorAll('#claims-table tbody tr[data-claim]').length > 0")
        pending = cdp.js("""(() => [...document.querySelectorAll('#claims-table tbody tr[data-claim]')]
            .filter(r => r.innerText.includes('待复核')).length)()""")
        cdp.shot(out / "07-after-recalc.png")
        step("F", "重算后新结论回到待复核，不复用旧接受", pending >= 1, f"{pending} 条待复核")

        # ---- G 接受 → 预览纳入；H 驳回 → 纳入消失 ---------------------
        def preview() -> dict:
            """重新取一份预览：先清空旧盒子，避免读到上一次的结果。"""
            cdp.click("#tabs button[data-tab='export']")
            cdp.wait_for("document.querySelector('#btn-preview') !== null")
            cdp.js("document.querySelector('#export-kind').value = 'formal'")
            cdp.js("document.querySelector('#export-preview').innerHTML = ''")
            cdp.click("#btn-preview")
            cdp.wait_for("document.querySelector('#export-preview .box') !== null")
            return cdp.js("""(() => {
                const box = document.querySelector('#export-preview .box');
                const m = box.innerText.match(/纳入 (\\d+) 条/);
                const digest = box.querySelector('.num');
                return {included: m ? Number(m[1]) : -1,
                        digest: digest ? digest.innerText.trim() : '',
                        text: box.innerText};
            })()""")

        def preview_included() -> int:
            return preview()["included"]

        def open_claim(metric: str) -> bool:
            cdp.click("#tabs button[data-tab='claims']")
            cdp.wait_for("document.querySelectorAll('#claims-table tbody tr[data-claim]').length > 0")
            ok = cdp.js("""(() => {
                const rows = [...document.querySelectorAll('#claims-table tbody tr[data-claim]')];
                const hits = rows.filter(r => r.innerText.includes(%s));
                // 同一指标可能同时存在"已被替代"的旧结论：优先选当前有效的
                const row = hits.find(r => !r.innerText.includes('已被')) || hits[0];
                if (!row) return false;
                row.click();
                return true;
            })()""" % json.dumps(metric))
            if ok:
                cdp.wait_for("document.querySelector('#claim-detail .kv') !== null")
            return bool(ok)

        before_included = preview_included()
        assert open_claim("M-REVENUE-YOY"), "找不到营业收入同比结论"
        basis_text = cdp.text("#claim-detail")
        write_wait("#claim-detail [data-act='accept']", "已记录复核决定")
        cdp.shot(out / "08-claim-accepted.png")
        after_included = preview_included()
        cdp.shot(out / "09-export-preview.png")
        step("G", "重新复核后才获得发布资格（纳入数上升）",
             after_included == before_included + 1,
             f"纳入 {before_included} → {after_included}")
        step("G2", "结论详情展示依据摘要，复核请求带的就是它",
             "复核依据" in basis_text
             and len(cdp.js("document.querySelector('#claim-detail .kv').innerText")) > 0)

        assert open_claim("M-REVENUE-YOY")
        write_wait("#claim-detail [data-act='reject']", "已记录复核决定")
        rejected_included = preview_included()
        cdp.shot(out / "10-after-reject.png")
        step("H", "接受后驳回：最新决定控制导出", rejected_included == before_included,
             f"纳入回到 {rejected_included}")

        # ---- N 导出并打开产物（3B.1：取证绑定**本次操作**的快照） --------
        # 重新复核一条，让正式导出有可纳入内容；导出必须用"当前这份预览"的摘要
        assert open_claim("M-REVENUE-YOY")
        write_wait("#claim-detail [data-act='accept']", "已记录复核决定")
        fresh = preview()
        cdp.shot(out / "11-export-preview-final.png")
        step("N0", "导出前有可纳入的结论", fresh["included"] >= 1,
             f"纳入 {fresh['included']} 条，UI 摘要前缀 {fresh['digest']}")
        # Submission v0.3 §三：UI 只展示 digest 前 16 字符（app.js 用 slice(0,16)），
        # 不能拿它冒充完整摘要。完整值取自**本次预览的真实服务响应**。
        preview_api = cdp.js(
            "fetch('/api/export/preview?kind=formal', {headers: {"
            "'X-Finrisk-Token': document.querySelector('meta[name=finrisk-token]').content"
            "}}).then(r => r.json())") or {}
        preview_full_digest = str(preview_api.get("digest") or "")
        step("N0b", "本次预览真实响应含完整摘要（非 UI 前缀）并与 UI 前缀一致",
             is_full_digest(preview_full_digest)
             and preview_full_digest.startswith(fresh["digest"])
             and len(fresh["digest"]) < len(preview_full_digest),
             f"api_len={len(preview_full_digest)} ui_len={len(fresh['digest'])} "
             f"api[:16]={preview_full_digest[:16]}")

        # 干扰样本：另一任务的"诱饵"报告先放进产物目录（稍后把它 touch 成
        # 目录里最新的文件）——取证必须按快照身份定位，绝不按 mtime。
        reports_dir = db.parent / "reports"
        reports_dir.mkdir(parents=True, exist_ok=True)
        decoy = reports_dir / "decoy-other-task.md"
        decoy.write_text("# 另一任务的诱饵报告\n\n- 快照 `SNAP-DECOY-OTHER-TASK`\n"
                         "- 本文件只是取证反例：mtime 会被 touch 成最新。\n",
                         encoding="utf-8")

        # .tid 元素文本形如 "TSK-e4dc3d67d88e9247 · v0"（带版本后缀），必须先抽取出
        # 准确的裸任务 ID 再与报告正文比对，否则后缀会让子串匹配凭空失败。
        m = re.search(r"TSK-[0-9a-fA-F]+", task_line or "")
        task_id_exact = m.group(0) if m else ""

        before_ids = {r["snapshot_id"] for r in report_rows() if r["snapshot_id"]}
        cdp.js("(() => { const t = document.querySelector('#toast');"
               " t.className = 'toast'; t.innerText = ''; })()")
        cdp.js("document.querySelector('#btn-do-export').click()")
        cdp.wait_for("document.querySelector('#toast').innerText.includes('已导出')",
                     timeout=120)
        # 导出后，受控产物表里必然出现/更新本次快照行。快照 ID 由内容决定
        # （同一 task/version/digest 幂等复用同一 ID），因此不再要求"每次都产生新 ID"，
        # 而是要求**按本次预览的身份（task_id + 摘要）在受控引用里定位到它**——
        # 这正是 §五"取证必须按快照身份定位，绝不按 mtime"的意图。
        _want_task = task_id_exact or "TSK-"
        _want_dig = (fresh.get("digest") or "")[:8]
        cdp.wait_for(
            "(() => { const rows = [...document.querySelectorAll('#reports-table tbody tr')];"
            f" const wt = {json.dumps(_want_task)}; const wd = {json.dumps(_want_dig)};"
            " return rows.some(tr => { const file ="
            " (tr.querySelector('td:last-child')||{innerText:''}).innerText;"
            " return file.includes(wt) && file.includes(wd); }); })()", timeout=60)
        now = {r["snapshot_id"]: r for r in report_rows() if r["snapshot_id"]}
        # 受控定位：本次快照 = 文件引用同时含 task_id 与本次摘要的 row（按写入时间取最新）
        controlled = [r for r in now.values()
                      if r.get("file") and _want_task in r["file"] and _want_dig in r["file"]]
        controlled.sort(
            key=lambda r: (Path(r["file"]).stat().st_mtime
                           if r.get("file") and Path(r["file"]).exists() else 0),
            reverse=True)
        row = controlled[0] if controlled else None
        is_new_id = bool(controlled) and all(r["snapshot_id"] not in before_ids
                                            for r in controlled)
        cdp.shot(out / "11b-reports.png")
        step("N-id", "导出后受控产物表按身份（task+摘要）定位到本次快照行（不依赖 mtime）",
             row is not None,
             f"匹配行={len(controlled)} ids={[r['snapshot_id'] for r in controlled]} "
             f"before={len(before_ids)} new_id={is_new_id}")

        # 干扰生效：把诱饵 touch 成产物目录里最新的文件
        future = time.time() + 3600
        os.utime(decoy, (future, future))
        newest_by_mtime = max(reports_dir.glob("*.md"), key=lambda p: p.stat().st_mtime)
        md_path = Path(row["file"]) if row and row["file"] else None
        content = (md_path.read_text(encoding="utf-8")
                   if md_path and md_path.is_file() else "")
        step("N1", "按页面受控产物引用读到本次快照的文件（诱饵 mtime 更新也不改对象）",
             bool(content) and newest_by_mtime == decoy and md_path != decoy,
             f"row={row['file'] if row else None} / 最新mtime={newest_by_mtime.name}")
        step("N2", "演练产物显式标注，不冒充正式报告",
             "演练" in content.split("## 一、")[0] and "不构成真实人工验收" in content)
        # ---- Submission v0.3 §三：完整摘要 + 身份精确核对 ------------------
        # 旧 N3 只查 UI 摘要前缀 + len>=16，"前缀相同后半段不同"会假通过。
        # 现在用两个**完整** 64 字符摘要（本次预览 API 响应 / 受控报告 JSON）
        # 完全相等，并逐项核对 task_id / snapshot_id / 任务版本。
        report_meta = {}
        json_path = md_path.with_suffix(".json") if md_path else None
        if json_path and json_path.is_file():
            try:
                report_meta = json.loads(json_path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                report_meta = {}
        identity = SnapshotIdentityCheck(
            expected_task_id=task_id_exact,
            expected_snapshot_id=(row or {}).get("snapshot_id", ""),
            expected_version=str((row or {}).get("version", "")),
            expected_digest=preview_full_digest,
            observed_task_id=str(report_meta.get("task_id", "")),
            observed_snapshot_id=str(report_meta.get("snapshot_id", "")),
            observed_version=str(report_meta.get("task_version", "")),
            observed_digest=str(report_meta.get("digest", "")),
            ui_digest_prefix=str(fresh.get("digest") or ""),
            report_text=content)
        id_checks = identity.checks()
        step("N3", "报告身份与本次快照精确一致（完整摘要/任务/快照/版本逐项相等）",
             identity.ok(),
             f"task_id={task_id_exact!r} snap={(row or {}).get('snapshot_id')} "
             f"v={(row or {}).get('version')} "
             f"完整摘要长度 exp={len(preview_full_digest)} obs={len(str(report_meta.get('digest','')))} "
             f"checks={json.dumps(id_checks, ensure_ascii=False, sort_keys=True)}")
        # 受控反例：保留前 16 前缀、改写后半段，比较器必须判失败。
        forged = (preview_full_digest[:16] + "a" * 48
                  if len(preview_full_digest) == 64 else "")
        negative = SnapshotIdentityCheck(
            expected_task_id=task_id_exact,
            expected_snapshot_id=str((row or {}).get("snapshot_id", "")),
            expected_version=str((row or {}).get("version", "")),
            expected_digest=preview_full_digest,
            observed_task_id=str(report_meta.get("task_id", "")),
            observed_snapshot_id=str(report_meta.get("snapshot_id", "")),
            observed_version=str(report_meta.get("task_version", "")),
            observed_digest=forged or str(report_meta.get("digest", "")) + "X",
            ui_digest_prefix=str(fresh.get("digest") or ""),
            report_text=content)
        step("N3-neg", "前缀相同后半段不同的受控反例必须失败（完整摘要比较生效）",
             negative.checks()["digest_full_equal"] is False and negative.ok() is False,
             f"forged[:16]={forged[:16]} digest_full_equal="
             f"{negative.checks()['digest_full_equal']}")
        step("N3b", "报告含复核来源与原文引用（内容核对）",
             all(k in content for k in ("快照", "复核来源", "原文片段",
                                        "适用复核", "排除项")))

        # ---- N-fail 导出失败不产生新产物 --------------------------------
        # 产品行为：任何写入后旧预览作废、预览盒清空——页面上根本不存在
        # "拿失效预览点击导出"的按钮（这正是边界一修复的行为）。
        # 因此用**真实跨客户端场景**制造失败：另一个持过期摘要的会话直接
        # 调导出接口（同源+同一 token），服务端必须拒绝，且不产生新产物。
        stale_ids = {r["snapshot_id"] for r in report_rows() if r["snapshot_id"]}
        stale_file = next((Path(r["file"]) for r in report_rows()
                           if r["file"] and Path(r["file"]).is_file()), None)
        stale_bytes = stale_file.read_bytes() if stale_file else b""
        cdp.js("""
          window.__xf = {};
          fetch('/api/export', {method: 'POST',
            headers: {'Content-Type': 'application/json',
                      'X-Finrisk-Token':
                        document.querySelector('meta[name="finrisk-token"]').content,
                      'Origin': location.origin},
            body: JSON.stringify({task_id: state.taskId, kind: 'formal',
                                  expect_digest: 'f'.repeat(64),
                                  expect_version: 999})})
            .then(async r => window.__xf =
                  {status: r.status, msg: (await r.json()).message})
        """)
        cdp.wait_for("window.__xf && window.__xf.status > 0", timeout=30)
        xf_status = cdp.js("window.__xf.status")
        # 注意：这是传给 JavaScript 引擎的表达式，必须用 JS 的 ||，不能用 Python 的 or
        xf_msg = cdp.js("(window.__xf || {}).msg || ''")
        final_ids = {r["snapshot_id"] for r in report_rows() if r["snapshot_id"]}
        file_unchanged = (not stale_file or stale_file.read_bytes() == stale_bytes)
        cdp.shot(out / "11c-export-conflict.png")

        # ---- N-fail：独立断言，避免一条布尔表达式掩盖首错 --------------
        # 取证方法说明（单客户端同源会话）：另一个持过期摘要的会话直接调导出
        # 接口，服务端必须拒绝。本次操作的快照身份由 stale_ids / final_ids 的
        # 集合差绑定，不是只读 mtime 或通用 "TSK-" 字符串。
        reject = ExportRejectCheck(
            status_code=int(xf_status) if isinstance(xf_status, (int, float)) else -1,
            no_new_snapshot=final_ids == stale_ids,
            bytes_unchanged=file_unchanged,
            message=xf_msg or "",
            snapshot_identity=(sorted(final_ids - stale_ids)[0]
                               if final_ids - stale_ids else None))
        nc = reject.checks()
        step("N-fail-1", "过期预览绑定导出被拒（状态码必须 409）",
             nc["status_is_409"], f"status={xf_status}")
        step("N-fail-2", "被拒不产生新快照（快照集合不变，身份由集合差绑定）",
             nc["no_new_snapshot"], f"before={len(stale_ids)} after={len(final_ids)}")
        step("N-fail-3", "旧产物字节不被改变（不误判成功）",
             nc["bytes_unchanged"], f"unchanged={file_unchanged}")
        step("N-fail-4", "拒绝报文含预览/摘要关键字（可据以定位身份）",
             nc["message_has_keyword"], f"msg={xf_msg[:70]}")
        step("N-fail", "综合：409 且 无新快照 且 字节不变 且 报文关键字",
             reject.ok(),
             f"status={xf_status} new={len(final_ids) - len(stale_ids)} "
             f"unchanged={file_unchanged} identity={reject.snapshot_identity}")

        # ---- Q 模型关闭、无外发请求 -----------------------------------
        badges = cdp.text("#badges")
        resources = cdp.js("""(() => performance.getEntriesByType('resource')
            .map(e => e.name))()""") or []
        foreign = [u for u in resources if not u.startswith(base)]
        cdp.shot(out / "12-model-off.png")
        step("Q1", "页面如实展示模型未接入", "模型：未接入" in badges, badges.replace("\n", " "))
        step("Q2", "页面操作不产生任何外部网络请求", not foreign,
             f"{len(resources)} 个请求，全部同源" if not foreign else str(foreign[:3]))

        # ---- R 未实现入口不返回假结果 ---------------------------------
        types = cdp.text("#task-types")
        cdp.shot(out / "13-capability.png")
        step("R", "投研/理财入口标为尚不可用，没有按钮可产出假结果",
             "risk_review" in types and "尚不可用" in types
             and cdp.js("document.querySelectorAll('#task-types button').length") == 0)

        # ---- 说明页 ---------------------------------------------------
        cdp.click("#tabs button[data-tab='notes']")
        cdp.wait_for("document.querySelector('#notes-body h4') !== null")
        notes = cdp.text("#notes-body")
        cdp.shot(out / "14-notes.png")
        step("S", "说明页如实列出已做/未做", "没做" in notes and "没有接任何模型" in notes)

        # ---- L 关掉再开，状态仍在 -------------------------------------
        cdp.goto(base + "/")
        cdp.wait_for("document.querySelectorAll('#facts-table tbody tr[data-fact]').length > 0")
        reopened = cdp.text(".meta-grid")
        cdp.shot(out / "15-reopened.png")
        step("L", "重新打开页面后任务、复核与产物仍可读",
             "复核事件" in reopened and "条结论" in reopened)

    except Exception as _exc:                # noqa: BLE001 - 保留已完成步骤与异常
        step("FATAL", "运行异常：已完成步骤与异常已保留", False,
             f"{type(_exc).__name__}: {_exc}")
        run_exc = _exc
    finally:
        cdp.close()
        httpd.shutdown()
        httpd.server_close()

    # 异常时把"已完成步骤 + 异常 + 失败项"落盘到本次 run 目录（不丢证据）。
    ok = sum(1 for _, good, _ in RESULTS if good)
    print(f"\n浏览器检查：{ok}/{len(RESULTS)} 通过（run={out.name}）")
    report = {"base": base, "db": str(db), "run_dir": str(out),
              "passed": ok, "total": len(RESULTS),
              "results": [
        {"check": name, "ok": good, "detail": detail} for name, good, detail in RESULTS]}
    # 证据链：本次结果写 browser_check.json；若已存在（同 run 重跑）保留上一份
    # 为 .previous，不把修正后的通过覆盖掉历史失败。
    report_path = out / "browser_check.json"
    if report_path.exists():
        report_path.replace(out / "browser_check.previous.json")
    report_path.write_text(
        json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    if run_exc is not None:
        print(f"[FATAL] 运行异常：{type(run_exc).__name__}: {run_exc}")
        return 1
    return 0 if ok == len(RESULTS) else 1


if __name__ == "__main__":
    raise SystemExit(main())
