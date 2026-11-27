"""EVAL-057 页面核验：有据回答、多轮判定、草稿交付三条路径都走真实页面。

只做四件事：
1. 真服务 + 真 Chrome 打开 `/evidence`，输入问题点「回答」，读回答复里有什么；
2. 点「跑一轮」，读回多轮判定的计数；
3. 打开 `/wealth`，载入样例 → 核对 → 填签署人 → 预览 → 确认写入，读回文件名；
4. 浅色/深色各截一张，并检查横向溢出。

脚本只报"观察到了什么"，不等于人工验收。
"""
from __future__ import annotations

import json
import socket
import sys
import tempfile
import threading
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from cdp import CDP as Browser  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "var" / "eval057"
QUESTION = "交通银行 2026 年半年度营业收入是多少"


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def main() -> int:
    OUT.mkdir(parents=True, exist_ok=True)
    sys.path.insert(0, str(ROOT / "src"))
    from finrisk.web.server import (Workbench, make_server, reset_dialogue_sessions,
                                    reset_evidence_registry)

    reset_evidence_registry()
    reset_dialogue_sessions()
    tmp = Path(tempfile.mkdtemp(prefix="eval057-ui-"))
    app = Workbench(db=tmp / "ui.db", out_dir=tmp / "out", port=_free_port(),
                    token="eval057")
    httpd = make_server(app)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{app.port}"
    browser = Browser(width=1440, height=950)
    observed: dict = {"base": base, "out_dir": str(app.out_dir)}
    try:
        # ---- 一、有据回答 --------------------------------------------------
        browser.goto(f"{base}/evidence?theme=light")
        browser.wait_for("document.querySelector('#e-question') !== null", timeout=30)
        browser.fill("#e-question", QUESTION)
        browser.fill("#e-entity", "交通银行")
        browser.click("#e-ask")
        browser.wait_for("document.querySelector('#e-answer .e-claim') !== null"
                         " || document.querySelector('#e-answer .e-empty') !== null",
                         timeout=120)
        time.sleep(0.5)
        observed["answer"] = browser.js("""(() => {
          const root = document.querySelector('#e-answer');
          const tags = [...root.querySelectorAll('.e-tag')].map(t => t.textContent.trim());
          const claims = [...root.querySelectorAll('.e-claim')].map(c => c.textContent.trim().slice(0, 200));
          const verbatim = root.querySelector('.e-verb') ? root.querySelector('.e-verb').innerText.slice(0, 300) : '';
          const gaps = [...root.querySelectorAll('.e-gaps li')].map(li => li.textContent.trim());
          const cites = [...root.querySelectorAll('.e-cites li')].map(li => li.textContent.trim());
          const audit = root.querySelector('.e-audit') ? root.querySelector('.e-audit').textContent.trim() : '';
          const boundary = root.querySelector('.e-boundary') ? root.querySelector('.e-boundary').textContent.trim() : '';
          return {tags, claims, verbatim, gaps, cites, audit, boundary,
                  askStatus: document.querySelector('#e-ask-status').textContent.trim()};
        })()""")
        browser.shot(OUT / "answer-light.png")

        # ---- 二、多轮判定 --------------------------------------------------
        browser.click("#e-quality")
        browser.wait_for("document.querySelector('#e-quality-out').textContent.includes('共')",
                         timeout=180)
        observed["quality"] = browser.js(
            "document.querySelector('#e-quality-out').textContent.trim()")

        # ---- 三、深色下再看一次回答 ----------------------------------------
        browser.goto(f"{base}/evidence?theme=dark")
        browser.wait_for("document.querySelector('#e-question') !== null", timeout=30)
        browser.fill("#e-question", QUESTION)
        browser.fill("#e-entity", "交通银行")
        browser.click("#e-ask")
        browser.wait_for("document.querySelector('#e-answer .e-claim') !== null", timeout=120)
        time.sleep(0.4)
        observed["dark_contrast"] = browser.js("""(() => {
          const pick = (sel) => {
            const node = document.querySelector(sel);
            if (!node) return null;
            const cs = getComputedStyle(node);
            return {bg: cs.backgroundColor, color: cs.color};
          };
          return {theme: document.documentElement.dataset.theme,
                  body: pick('body'), claim: pick('#e-answer .e-claim'),
                  verbatim: pick('#e-answer .e-verb'),
                  boundary: pick('#e-answer .e-boundary')};
        })()""")
        browser.shot(OUT / "answer-dark.png")

        # ---- 四、草稿交付 --------------------------------------------------
        browser.goto(f"{base}/wealth?theme=light")
        browser.wait_for("document.querySelector('#btn-sample') !== null", timeout=30)
        browser.click("#btn-sample")
        time.sleep(0.3)
        browser.click("#btn-review")
        browser.wait_for("document.querySelector('#w-verdict .t')"
                         " && document.querySelector('#w-verdict .t').textContent.includes('结论')",
                         timeout=60)
        browser.fill("#w-signer", "王审核")
        browser.fill("#w-signed-at", "2026-11-16T21:00:00")
        browser.click("#btn-deliver-preview")
        browser.wait_for("document.querySelector('#w-deliver-preview').hidden === false",
                         timeout=60)
        observed["deliver_preview"] = browser.js("""(() => ({
          head: document.querySelector('#w-deliver-preview').textContent.split('\\n').slice(0, 6),
          note: document.querySelector('#w-deliver-note').textContent.trim(),
          canWrite: document.querySelector('#btn-deliver').disabled === false,
        }))()""")
        browser.click("#btn-deliver")
        browser.wait_for("document.querySelector('#w-deliver-note').textContent.includes('已写入')",
                         timeout=60)
        observed["deliver_written"] = browser.js(
            "document.querySelector('#w-deliver-note').textContent.trim()")
        written = sorted(p.name for p in (app.out_dir / "deliverables").glob("*"))
        observed["files_on_disk"] = written
        browser.shot(OUT / "deliver-light.png")

        # ---- 五、溢出检查（三档宽度） --------------------------------------
        overflow = {}
        for width in (1440, 1024, 620):
            browser.call("Emulation.setDeviceMetricsOverride", width=width, height=900,
                         deviceScaleFactor=1, mobile=False)
            time.sleep(0.25)
            overflow[str(width)] = browser.js("""(() => {
              const doc = document.documentElement;
              let worst = 0, who = '';
              for (const node of document.querySelectorAll('body *')) {
                const r = node.getBoundingClientRect();
                if (r.right > doc.clientWidth + 1 && r.width > 0) {
                  if (r.right - doc.clientWidth > worst) {
                    worst = r.right - doc.clientWidth; who = node.className || node.tagName;
                  }
                }
              }
              return {scrollWidth: document.body.scrollWidth,
                      clientWidth: doc.clientWidth, worstOverflow: Math.round(worst),
                      worstNode: String(who).slice(0, 60)};
            })()""")
        browser.call("Emulation.clearDeviceMetricsOverride")
        observed["overflow"] = overflow
        print(json.dumps(observed, ensure_ascii=False, indent=2))
        (OUT / "ui-observations.json").write_text(
            json.dumps(observed, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        return 0
    finally:
        browser.close()
        httpd.shutdown()
        httpd.server_close()


if __name__ == "__main__":
    raise SystemExit(main())
