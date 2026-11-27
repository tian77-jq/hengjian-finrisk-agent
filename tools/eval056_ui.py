"""EVAL-056 资料速查页的浏览器核验（真实 Chrome，非接口替代）。

只做三件事：
1. 真服务 + 真浏览器打开 `/evidence`，在页面上**真实输入并点击检索**；
2. 读回渲染出的事实：两条通道各自的状态、命中条数、是否标了"候选"；
3. 浅色与深色各截一张图，并检查是否横向溢出。

结论是"脚本观察到什么"，不等于人工验收；深浅色下文字是否真的易读，
仍要人眼看图。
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
OUT = ROOT / "var" / "eval056"
QUERY = "营业收入 同比"


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def main() -> int:
    OUT.mkdir(parents=True, exist_ok=True)
    sys.path.insert(0, str(ROOT / "src"))
    from finrisk.web.server import Workbench, make_server, reset_evidence_registry

    tmp = Path(tempfile.mkdtemp(prefix="eval056-ui-"))
    app = Workbench(db=tmp / "ui.db", out_dir=tmp / "out", port=_free_port(),
                    token="eval056-ui")
    httpd = make_server(app)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    reset_evidence_registry()
    base = f"http://127.0.0.1:{app.port}"
    observed: dict = {"base": base, "query": QUERY, "shots": [], "themes": {}}
    browser = Browser(width=1440, height=1000)
    try:
        for theme in ("light", "dark"):
            browser.goto(f"{base}/evidence?theme={theme}")
            browser.wait_for("document.querySelector('#e-query') !== null", timeout=30)
            browser.wait_for("document.querySelector('#e-status').textContent.indexOf('完成') >= 0"
                             " || document.querySelector('#e-status').textContent.indexOf('不可用') >= 0",
                             timeout=30)
            browser.fill("#e-query", QUERY)
            browser.click("#e-go")
            browser.wait_for("document.querySelector('#e-result').innerText.indexOf('本地知识库') >= 0",
                             timeout=90)
            time.sleep(0.6)                     # 等一等渲染，截图更接近人看到的
            snap = browser.js("""(() => {
              const out = {};
              out.status = document.querySelector('#e-status').textContent.trim();
              out.sources = [...document.querySelectorAll('.e-src')].map(s => ({
                name: (s.querySelector('.name') || {}).textContent,
                tags: [...s.querySelectorAll('.e-tag')].map(t => t.textContent),
                hits: s.querySelectorAll('.e-hit').length,
              }));
              out.chips = [...document.querySelectorAll('.e-chip')].map(c => c.textContent);
              out.bodyOverflow = document.body.scrollWidth - document.body.clientWidth;
              out.theme = document.documentElement.dataset.theme || 'light';
              out.textColor = getComputedStyle(document.body).color;
              out.bgColor = getComputedStyle(document.body).backgroundColor;
              return out;
            })()""")
            shot = OUT / f"evidence-{theme}.png"
            browser.shot(shot)
            observed["themes"][theme] = snap
            observed["shots"].append(str(shot))

        # 无结果页也要看得懂：查一个几乎不可能命中的词（只走本地，不出网）
        browser.goto(f"{base}/evidence?theme=light")
        browser.wait_for("document.querySelector('#e-query') !== null", timeout=30)
        browser.fill("#e-query", "zzz-not-a-financial-term")
        browser.click("#e-go")
        browser.wait_for("(() => { const t = document.querySelector('#e-result').innerText;"
                         " return t.indexOf('本地知识库') >= 0; })()", timeout=90)
        time.sleep(0.4)
        observed["empty_case"] = browser.js(
            "document.querySelector('#e-result').innerText.trim().slice(0, 300)")

        # 顺带核一下第三类页面在深色下的输入框对比：本轮发现它的输入框写死白底，
        # 深色下会变成"浅字落在白底上"，属于既有缺陷一并修掉，这里留证。
        browser.goto(f"{base}/wealth?theme=dark")
        browser.wait_for("document.querySelector('#p-code') !== null", timeout=30)
        time.sleep(0.5)
        observed["wealth_dark"] = browser.js("""(() => {
          const field = document.querySelector('#p-code');
          const style = getComputedStyle(field);
          return {theme: document.documentElement.dataset.theme || 'light',
                  inputBg: style.backgroundColor, inputColor: style.color,
                  heroTop: getComputedStyle(document.querySelector('.w-hero')).backgroundImage.slice(0, 48)};
        })()""")
        browser.shot(OUT / "wealth-dark.png")
    finally:
        browser.close()
        httpd.shutdown()
        httpd.server_close()
        reset_evidence_registry()

    (OUT / "ui-observations.json").write_text(
        json.dumps(observed, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(observed, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
