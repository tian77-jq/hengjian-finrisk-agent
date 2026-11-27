"""产品化层（Product Surface）契约测试。

依《Agent 开发经》项目过失第 4 组：一个改动只有落到**真实产品入口**才算修好。
本文件同时覆盖两层：
  1) 静态契约：三张页面的品牌/主张、CSS 类、内部标识降噪逻辑；
  2) 真实入口：用本地 HTTP 服务取回页面，确认品牌真的到了用户浏览器拿到的字节里。

边界：只证明"品牌与主张在页面可见、内部 id 不再当可见文本"，
不证明视觉审美、不证明真人验收、不改变任何业务裁决。
"""
from __future__ import annotations

import threading
from contextlib import contextmanager
from pathlib import Path

import pytest

from finrisk.web.server import Workbench, make_server

ROOT = Path(__file__).resolve().parents[2]
STATIC = ROOT / "src" / "finrisk" / "web" / "static"
# 一句话主张：说"用户得到什么"，不是"我们怎么做的"。方法论三句降为第二层。
SLOGAN = "数字有来路，结论有边界。"
METHOD = ("数字有源", "结论有界", "复核有痕")
BRAND = "衡鉴"
CLAIMS = ("翻得回原文", "模型不改数", "敢说不知道", "签字才出报告")


def _read(name: str) -> str:
    return (STATIC / name).read_text(encoding="utf-8")


# --------------------------------------------------------------------------- #
# 1. 静态契约
# --------------------------------------------------------------------------- #
def test_pages_share_brand_and_home_prioritizes_conversation():
    """新版首页遵循用户2026-11-17要求：品牌一致、对话优先。"""
    for name in ("index.html", "research.html", "websearch.html"):
        assert BRAND in _read(name), name
    home = _read("index.html")
    assert 'id="message-input"' in home and '/static/chat.js' in home
    for name in ("research.html", "websearch.html"):
        assert SLOGAN in _read(name), name


def test_home_carries_brand_token_and_work_entry_without_claim_band():
    home = _read("index.html")
    for required in ('aria-label="衡鉴首页"', 'name="finrisk-token"', 'id="new-chat"', 'id="messages"', 'id="composer"'):
        assert required in home, required
    assert 'class="claim-points"' not in home
    assert 'id="workbench-details"' not in home


def test_product_surface_css_defines_brand_primitives():
    css = _read("app.css")
    for selector in (".brand-mark", ".claim-lead", ".claim-points", ".claim-cta",
                     ".claim-btn", ".trust-bar", ".trust-item",
                     ".fact-id-chip", ".topbar > a"):
        assert selector in css, selector
    # 深色模式必须一起适配，否则浅色好看、深色瞎眼
    assert ':root[data-theme="dark"] .trust-bar' in css
    assert ':root[data-theme="dark"] .claim-btn' in css


def test_internal_fact_id_is_shortened_for_humans_but_still_submitted():
    """助手手选清单里，完整哈希不能当可见文本；但提交值必须仍是完整 fact_id。"""
    js = _read("app.js")
    assert "function factRefChip(" in js
    assert "esc(factRefChip(id))" in js
    # 反例：把完整 id 直接拼进可见 span 的旧写法必须消失
    assert "+ esc(id) + '</span></label>'" not in js
    # 功能不能被视觉优化带走
    assert 'data-fact-id' in js
    assert 'data-fact-id="' in js


# --------------------------------------------------------------------------- #
# 2. 真实产品入口（本地 HTTP）
# --------------------------------------------------------------------------- #
@contextmanager
def _serving(tmp_path):
    app = Workbench(db=tmp_path / "product.db", out_dir=tmp_path / "reports",
                    samples=(), allow_files=(), requested_mode="drill", port=0,
                    sources_dir=tmp_path / "sources",
                    corpus_manifest=tmp_path / "corpus_manifest.json")
    httpd = make_server(app)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    try:
        yield f"http://127.0.0.1:{app.port}", app.token
    finally:
        httpd.shutdown()
        httpd.server_close()


@pytest.mark.parametrize("path", ["/", "/research", "/web-search"])
def test_brand_reaches_every_real_http_entry(tmp_path, path):
    import urllib.request

    with _serving(tmp_path) as (base, token):
        req = urllib.request.Request(base + path, headers={"X-Finrisk-Token": token})
        with urllib.request.urlopen(req, timeout=30) as resp:
            assert resp.status == 200
            html = resp.read().decode("utf-8")
    assert BRAND in html
    if path == "/":
        assert 'id="message-input"' in html
        assert "/static/chat.js" in html
    else:
        assert SLOGAN in html


def test_brand_does_not_leak_into_api_payloads(tmp_path):
    """品牌是展示层的事：API 回执里不该多出营销字段。"""
    import json
    import urllib.request

    with _serving(tmp_path) as (base, token):
        req = urllib.request.Request(base + "/api/bootstrap",
                                     headers={"X-Finrisk-Token": token})
        with urllib.request.urlopen(req, timeout=30) as resp:
            data = json.loads(resp.read().decode("utf-8"))
    flat = json.dumps(data, ensure_ascii=False)
    assert SLOGAN not in flat
    assert "trust-bar" not in flat


# --------------------------------------------------------------------------- #
# 3. 主张层级：一句话收益在上，可核验事实在下
# --------------------------------------------------------------------------- #
def test_slogan_is_one_sentence_and_not_a_method_list():
    """主张必须是能一句话说给客户听的收益，不是三段方法论用间隔号拼起来。"""
    assert "·" not in SLOGAN
    assert SLOGAN.endswith("。")
    # 一句话主张只留一个句号：多句就成了说明文
    assert SLOGAN.count("。") == 1
    assert 6 <= len(SLOGAN.rstrip("。")) <= 14, "主标语应短到一眼记住"


def test_primary_flow_starts_with_request_and_keeps_documents_reachable():
    home = _read("index.html")
    for required in ('id="message-input"', 'id="send-button"', 'id="attach-button"', 'id="show-docs"', 'id="materials"', 'id="document-preview"'):
        assert required in home, required
    assert 'id="assistant-mode"' not in home
    assert 'id="assistant-scope-all"' not in home


def test_scene_buttons_and_document_actions_have_actual_handlers():
    home, js = _read("index.html"), _read("chat.js")
    for line in ("risk_review", "invest_research", "wealth_edu"):
        assert 'data-example=' in home and f'data-line="{line}"' in home
        assert f'data-expert="{line}"' in home
    assert 'button.dataset.example' in js and 'button.dataset.line' in js
    assert "$('composer').onsubmit=send" in js
    assert "'/api/chat/send'" in js and "'/document/'" in js


def test_methodology_stays_as_second_layer_not_deleted():
    """方法论三句没被删掉，只是从首屏降级到说明页——卖点变证据，不能变成丢承诺。"""
    js = _read("app.js")
    for word in METHOD:
        assert word in js, word
    assert "note-method" in js
    html = _read("index.html")
    # 首屏不再把三句方法论当主标语用
    assert "数字有源 · 结论有界 · 复核有痕" not in html


def test_secondary_pages_carry_the_same_one_line():
    for name in ("research.html", "websearch.html"):
        text = _read(name)
        assert f'<span class="bs">{SLOGAN}</span>' in text, name


def test_page_title_identifies_the_actual_conversation_product():
    home = _read("index.html")
    title = home.split("<title>", 1)[1].split("</title>", 1)[0]
    assert title == "衡鉴 · 金融助手"
    assert 'id="message-input"' in home and 'id="new-chat"' in home
