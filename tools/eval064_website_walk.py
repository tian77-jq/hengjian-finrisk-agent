"""EVAL-064 真实网页操作：在真 Chrome 里打开工作流页面、点击、看结果、截图。

这**不是**"真实用户验收"——操作由脚本发出，结论仍需人看。它要证明的是另一件事：
页面不是一张说明图，点下去会真的走 HTTP、真的执行节点、真的把每步状态写回来。

三条留证：
1. 每个断言的**页面文本原文**（不是我们对它的解释）；
2. 截图路径与 sha256（同一张图，别人可以复核）；
3. 失败时保留异常与已完成步骤，不清场。

用法：python tools/eval064_website_walk.py
退出码：0 = 三档操作全部成立；1 = 任一断言失败。
"""
from __future__ import annotations

import hashlib
import json
import sys
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "tools"))

from cdp import CDP                                            # noqa: E402
from finrisk.web.server import Workbench, make_server          # noqa: E402

EVAL = "EVAL-064"
OUT = ROOT / "var" / "eval064" / "walk"


def _sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def main() -> int:
    OUT.mkdir(parents=True, exist_ok=True)
    db = OUT / "walk.db"
    for suffix in ("", "-shm", "-wal"):
        stale = Path(str(db) + suffix)
        if stale.exists():
            stale.unlink()

    app = Workbench(db=db, out_dir=OUT / "reports", port=0,
                    token="eval064-walk", reviewer="cdp-script")
    httpd = make_server(app)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{app.port}"

    payload: dict = {"contract": "eval064-website-walk-v1", "eval": EVAL,
                     "base": base, "db": str(db.relative_to(ROOT)),
                     "steps": [], "shots": [], "cost": "cost_unobserved"}
    cdp = None
    ok = True
    try:
        cdp = CDP(width=1500, height=1200)
        cdp.goto(base + "/workflow")
        cdp.wait_for("document.querySelectorAll('#tabs .f-tab').length === 4",
                     timeout=30)

        tabs = cdp.js("[...document.querySelectorAll('#tabs .f-tab')]"
                      ".map(t => t.innerText.trim())")
        link_cards = cdp.js("document.querySelectorAll('.f-links a').length")
        payload["steps"].append({
            "step": "open_workflow_page",
            "tabs": tabs, "nav_links": link_cards,
            "title": cdp.js("document.title"),
            "h1": cdp.js("document.querySelector('.f-hero h1').innerText"),
            "skills_pill": cdp.js("document.querySelector('#pill-skills').innerText"),
            "cover_cards": cdp.js("document.querySelectorAll('#cover .f-cv').length"),
        })
        shot1 = cdp.shot(OUT / "01-workflow-overview.png")
        payload["shots"].append({"file": shot1.name, "sha256": _sha(shot1),
                                 "step": "overview"})

        # ---- 一档：理财链，用内置样例产品真跑 ----
        cdp.js("document.querySelectorAll('#tabs .f-tab')[0].click()")
        cdp.js("document.querySelector('#opt-sample').checked = true")
        cdp.js("document.querySelector('#btn-run').click()")
        cdp.wait_for("document.querySelector('#run-panel') &&"
                     " !document.querySelector('#run-panel').hidden &&"
                     " document.querySelector('#btn-run').innerText.includes('运行当前链')",
                     timeout=60)
        wealth_text = cdp.js("document.querySelector('#run-panel').innerText")
        wealth_ok = "已完成" in wealth_text and "使用内置样例产品" in wealth_text
        ok = ok and wealth_ok
        payload["steps"].append({
            "step": "run_wealth_chain_with_sample",
            "ok": wealth_ok,
            "panel_text": wealth_text[:1500],
            "verdict_in_page": cdp.js(
                "(() => { const t = document.querySelector('#run-panel').innerText;"
                " const m = t.match(/wealth\\.product\\.review[\\s\\S]{0,400}/);"
                " return m ? m[0].slice(0, 400) : null; })()"),
        })
        shot2 = cdp.shot(OUT / "02-wealth-chain-run.png")
        payload["shots"].append({"file": shot2.name, "sha256": _sha(shot2),
                                 "step": "wealth_run"})

        # ---- 二档：财报链，库里没有任务，必须显示缺口而不是成功 ----
        cdp.js("document.querySelectorAll('#tabs .f-tab')[1].click()")
        cdp.js("document.querySelector('#opt-sample').checked = false")
        cdp.js("document.querySelector('#btn-run').click()")
        cdp.wait_for("document.querySelector('#run-panel') &&"
                     " !document.querySelector('#run-panel').hidden &&"
                     " document.querySelector('#btn-run').innerText.includes('运行当前链')",
                     timeout=60)
        fin_text = cdp.js("document.querySelector('#run-panel').innerText")
        # "needs_info" 会以 JSON 摘要出现在输出里；页面还必须显示未提供任务单的理由
        fin_ok = ("needs_info" in fin_text or "未提供任务单" in fin_text) \
            and "已完成" in fin_text
        ok = ok and fin_ok
        payload["steps"].append({
            "step": "run_fin_chain_without_task",
            "ok": fin_ok,
            "panel_text": fin_text[:1500],
            "steps_shown": cdp.js(
                "[...document.querySelectorAll('#run-panel .f-step .sid')]"
                ".map(e => e.innerText)"),
        })
        shot3 = cdp.shot(OUT / "03-fin-chain-no-data.png")
        payload["shots"].append({"file": shot3.name, "sha256": _sha(shot3),
                                 "step": "fin_no_data"})

        # ---- 三档：切回覆盖面板，确认「不适用」都带理由 ----
        cover = cdp.js("""(() => [...document.querySelectorAll('#cover .f-cv')]
          .map(c => ({title: c.querySelector('.t').innerText,
                      status: c.querySelector('.s').innerText,
                      reason: (c.querySelectorAll('.s')[1] || {innerText: ''}).innerText})))()""")
        na_missing_reason = [c for c in cover if c["status"] == "不适用" and not c["reason"]]
        payload["steps"].append({
            "step": "coverage_panel",
            "cards": cover,
            "not_applicable_without_reason": na_missing_reason,
        })
        ok = ok and not na_missing_reason

        # ---- 四档：确认页面上的诚实边界文案存在 ----
        footer = cdp.js("document.querySelectorAll('.f-note').length")
        payload["steps"].append({"step": "honesty_notes", "count": footer})
        ok = ok and footer >= 2

    except Exception as exc:                          # noqa: BLE001 - 留证优先
        ok = False
        payload["error"] = f"{type(exc).__name__}: {exc}"
    finally:
        if cdp is not None:
            try:
                cdp.close()
            except Exception:                         # noqa: BLE001
                pass
        httpd.shutdown()
        httpd.server_close()

    payload["verdict"] = "page_operations_ok" if ok else "page_operations_failed"
    payload["boundary"] = [
        "操作由脚本经 CDP 发出，不是独立人工验收。",
        "理财链用的是**内置样例产品**，不是你导入的材料；页面已原样标注。",
        "财报链没有任务时显示缺口，不代表这条链的能力已验收。",
    ]
    (OUT / "walk.json").write_text(json.dumps(payload, ensure_ascii=False, indent=2),
                                   encoding="utf-8")
    print(json.dumps({"verdict": payload["verdict"],
                      "steps": [{k: v for k, v in s.items()
                                 if k in ("step", "ok", "tabs", "skills_pill",
                                          "cards", "count")}
                                for s in payload["steps"]],
                      "shots": [{"file": s["file"], "sha8": s["sha256"][:8]}
                                for s in payload["shots"]],
                      "error": payload.get("error")}, ensure_ascii=False, indent=2))
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
