"""EVAL-050 阶段 A 的 UI 路径核验（真实浏览器，非 API 替代）。

只做三件事：
1. 真实打开工作台，选任务，在页面上**真实输入并点击发送**；
2. 读回页面渲染出的正文与状态，判断「被拒/扣留条目是否仍被展示」（G6）、
   「正文与依据页是否同源」（G5）；
3. 截图留证。

结论仍是「脚本观察到什么」，不等于人工验收；输出里逐项标注 observed。
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from cdp import CDP as Browser  # noqa: E402

BASE = "http://127.0.0.1:8772"
TASK = "TSK-7ddb1db83b0fd6da"
QUESTION = "第三季度单季的营业收入是多少？"
OUT = Path(__file__).resolve().parents[1] / "var" / "eval050"


def main() -> int:
    OUT.mkdir(parents=True, exist_ok=True)
    b = Browser(width=1440, height=960)
    observed: dict = {"entry": BASE, "task": TASK, "question": QUESTION}
    try:
        b.goto(BASE + "/")
        b.wait_for("document.querySelector('#task-list') && "
                   "document.querySelector('#task-list').children.length > 0", timeout=40)
        picked = b.js(f"""(() => {{
            const nodes = [...document.querySelectorAll('#task-list *')];
            const el = nodes.find(e => (e.textContent || '').includes({json.dumps(TASK)}));
            if (!el) return false;
            el.click();
            return true;
        }})()""")
        observed["task_selected"] = bool(picked)
        if not picked:
            # 任务没在列表里：把任务号直接告诉页面（页面按 task_id 取视图）
            b.js(f"""(() => {{
                const url = new URL(location.href);
                url.searchParams.set('task', {json.dumps(TASK)});
                history.replaceState(null, '', url);
                return true;
            }})()""")
        b.wait_for("document.querySelector('#assistant-request') !== null", timeout=30)
        b.fill("#assistant-request", QUESTION)
        observed["input_filled"] = b.js(
            "document.querySelector('#assistant-request').value") == QUESTION

        # 路径 1：页面默认入口（自然语言请求 · 自动分派）
        b.click("#btn-assistant-run")
        try:
            b.wait_for("(() => {"
                       "const s = document.querySelector('#assistant-status');"
                       "const btn = document.querySelector('#btn-assistant-run');"
                       "return s && (s.textContent || '').length > 2 && btn && !btn.classList.contains('busy');"
                       "})()", timeout=240)
            observed["auto_wait"] = "ok"
        except TimeoutError:
            observed["auto_wait"] = "timeout"
        observed["auto_status_text"] = b.text("#assistant-status")[:600]
        observed["auto_detail_chars"] = len(
            b.js("(() => { const el = document.querySelector('#explain-detail');"
                 "return el ? el.innerText : ''; })()") or "")

        # 路径 2：手动选择「日常解释 · DeepSeek」+ 全部当前事实
        b.js("""(() => {
            const m = document.querySelector('#assistant-mode');
            if (m) { m.value = 'daily'; m.dispatchEvent(new Event('change', {bubbles: true})); }
            const r = document.querySelector('#assistant-scope-all');
            if (r) { r.checked = true; r.dispatchEvent(new Event('change', {bubbles: true})); }
            return true;
        })()""")
        observed["manual_mode_value"] = b.js(
            "document.querySelector('#assistant-mode') ? document.querySelector('#assistant-mode').value : null")
        b.click("#btn-assistant-run")
        try:
            b.wait_for("(() => {"
                       "const s = document.querySelector('#assistant-status');"
                       "const btn = document.querySelector('#btn-assistant-run');"
                       "return s && (s.textContent || '').length > 2 && btn && !btn.classList.contains('busy');"
                       "})()", timeout=240)
            observed["wait"] = "ok"
        except TimeoutError:
            observed["wait"] = "timeout"

        observed["status_text"] = b.text("#assistant-status")[:400]
        body = b.js("(() => { const el = document.querySelector('#explain-detail');"
                    "return el ? el.innerText : ''; })()") or ""
        observed["detail_chars"] = len(body)
        observed["detail_head"] = " ".join(body.split())[:900]

        # G6：被拒/扣留条目是否仍被展示（页面是否给出隔离标记）
        marks = [w for w in ("已隔离", "未通过", "不可发布", "待复核", "扣留", "未纳入",
                             "缺口", "失败", "无效") if w in body]
        observed["isolation_marks"] = marks
        # 数字是否出现在页面正文（73,310 的正确应为「七万三千三百一十」或阿拉伯）
        observed["has_73310"] = ("73,310" in body) or ("73310" in body) or ("七万三千三百一十" in body)
        # G5：依据/调用记录是否同屏可见
        observed["has_evidence_block"] = any(w in body for w in ("依据", "证据", "FCT-", "EV-", "CAL-"))
        observed["has_call_block"] = any(w in body for w in ("调用", "request_id", "REQ-", "耗时"))

        b.shot(OUT / "ui-after-run.png")
        observed["shot"] = "ui-after-run.png"
    finally:
        b.close()

    (OUT / "ui-observation.json").write_text(
        json.dumps(observed, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(observed, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
