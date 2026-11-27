"""Phase 3B 真实浏览器检查：三个边界修复 + 来源与语料区在页面上的表现。

说明（同 Phase 3A）：脚本驱动的浏览器操作，不是"真实用户独立验收"；
目的：证明页面真实可达、来源区真实渲染缓存记录、检索状态如实显示"未接入"、
导出预览绑定在前端真的提交缺失字段会被服务端拒绝（4xx 提示可见）。

用法：`.venv/Scripts/python.exe tools/phase3b_browser_check.py --out docs/screenshots`
"""
from __future__ import annotations

import argparse
import json
import sys
import threading
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "tools"))

from cdp import CDP                                    # noqa: E402
from finrisk.web.server import Sample, Workbench, make_server   # noqa: E402

PDF = Path(r"D:\Financial Agent\ECV2026-财报核验风险线索Agent\data\601328_2026Q3.pdf")

RESULTS: list[tuple[str, bool, str]] = []


def step(code: str, title: str, ok: bool, detail: str = "") -> None:
    RESULTS.append((f"{code} {title}", bool(ok), detail))
    print(f"[{'PASS' if ok else 'FAIL'}] {code} {title}" + (f" —— {detail}" if detail else ""))


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser()
    p.add_argument("--out", default="docs/screenshots")
    p.add_argument("--db", default="var/browser-check-3b/workbench.db")
    args = p.parse_args(argv)

    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    db = Path(args.db)
    db.parent.mkdir(parents=True, exist_ok=True)
    if db.exists():
        db.unlink()

    # 来源缓存：指向真实项目缓存（3 份真实公告）；语料清单同样真实。
    app = Workbench(db=db, out_dir=db.parent / "reports",
                    samples=(Sample(PDF, "2026-01-01", "2026-09-30", "样例季报 601328 2026Q3"),),
                    allow_files=(PDF,), requested_mode="drill",
                    reviewer="browser-script", port=0,
                    sources_dir=ROOT / "var" / "sources",
                    corpus_manifest=ROOT / "docs" / "corpus_manifest.json")
    httpd = make_server(app)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{app.port}"
    print(f"工作台：{base}")

    cdp = CDP()
    checks = 0
    try:
        cdp.goto(base + "/")
        cdp.wait_for("document.querySelector('#import-box button') !== null")

        # ---- A 导入样例，建立可导出的任务 ------------------------------
        cdp.click("#import-box button")
        cdp.wait_for("document.querySelectorAll('#facts-table tbody tr[data-fact]').length > 0",
                     timeout=120)
        step("A", "导入样例成功（事实区有数据）", True)

        # ---- B 导出预览绑定：页面不带预览字段的请求被服务端拒绝 ---------
        # 直接从页面发一个缺 expect_digest 的 fetch，看服务端拒绝并回显
        cdp.js("""
          window.__b = {};
          const TK = document.querySelector('meta[name="finrisk-token"]').content;
          fetch('/api/export', {method:'POST',
            headers:{'Content-Type':'application/json','X-Finrisk-Token':TK,
                     'Origin':location.origin},
            body: JSON.stringify({task_id: state.taskId, kind:'formal'})})
            .then(r => r.json().then(j => window.__b = {status: r.status, msg: j.message}))
        """)
        cdp.wait_for("window.__b && window.__b.status", timeout=30)
        status = cdp.js("window.__b.status")
        msg = str(cdp.js("window.__b.msg"))
        step("B", "缺预览字段的导出被服务端拒绝（400 + 明确提示）",
             str(status) == "400" and "预览" in msg, f"HTTP {status}: {msg[:60]}")

        # ---- C 来源与语料区渲染真实缓存 --------------------------------
        cdp.click("#tabs button[data-tab='sources']")
        cdp.wait_for("document.querySelectorAll('#sources-body table tbody tr').length > 0",
                     timeout=30)
        rows = cdp.js("document.querySelectorAll('#sources-body table tbody tr').length")
        body_text = cdp.text("#sources-body")
        step("C1", "来源区列出真实缓存记录（3 份公告）", int(rows) >= 3,
             f"{rows} 行")
        step("C2", "检索状态如实显示未接入（不做本地兜底）",
             "无金融域" in body_text and "未接入" in body_text.replace(" ", "") or
             "not_connected" in body_text or "不做本地关键词兜底" in body_text)
        step("C3", "语料范围显示 public_dev v0.1.0 与缺口说明",
             "finrisk-public-dev" in body_text and "v0.1.0" in body_text)
        cdp.shot(out / "12-sources-panel.png")

        # ---- D 源码级：占位符脱敏与截断修复在前端载荷里生效 ------------
        # （脱敏发生在意图层，页面本轮不涉及；此处只验证页面加载无 JS 错误）
        errors = cdp.js("window.__jsErrors ? window.__jsErrors.length : 0")
        step("D", "页面无未捕获 JS 错误", int(errors) == 0, f"{errors} 个")

        checks = sum(1 for _, ok, _ in RESULTS if ok)
        total = len(RESULTS)
    finally:
        httpd.shutdown()
        httpd.server_close()

    print(f"\n浏览器检查：{checks}/{len(RESULTS)} 通过")
    return 0 if checks == len(RESULTS) and RESULTS else 1


if __name__ == "__main__":
    raise SystemExit(main())
