"""EVAL-060 联网检索开关可见性的静态反向断言。

只核对页面确实把「为何关闭、如何开启」讲清楚，且不含任何密钥值/占位符误用。
不改出网行为；这些断言是纯文本检查，不联网。
"""
from __future__ import annotations

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
HTML = ROOT / "src" / "finrisk" / "web" / "static" / "websearch.html"
JS = ROOT / "src" / "finrisk" / "web" / "static" / "websearch.js"


def test_gate_markup_exists_with_reason_and_how():
    html = HTML.read_text(encoding="utf-8")
    js = JS.read_text(encoding="utf-8")
    assert 'id="web-gate"' in html
    assert 'id="gate-title"' in html
    assert 'id="gate-reason"' in html
    # 讲清为何关闭
    assert "默认关闭" in html and "观测不到费用" in html
    # 讲清如何开启（真实环境变量名，不含值）
    assert "FINRISK_WEBSEARCH_ENABLED=1" in html
    # 明确关闭时不发请求、本地不受影响
    assert "不会发出外网请求" in js


def test_gate_never_leaks_a_key_value():
    html = HTML.read_text(encoding="utf-8")
    js = JS.read_text(encoding="utf-8")
    # 页面与脚本里只允许出现环境变量名，不允许出现任何 key 值样式
    for text in (html, js):
        assert not re.search(r"sk-[A-Za-z0-9]{16,}", text)
        assert not re.search(r"apikey_[A-Za-z0-9]{16,}", text, re.IGNORECASE)
        assert "TYPESAFE_API_KEY" not in text  # Jev 密钥名也不该出现在这个页面


def test_gate_toggle_logic_hides_when_enabled():
    js = JS.read_text(encoding="utf-8")
    assert "if(status.enabled){gate.hidden=true;}" in js
    assert "gate.hidden=false;" in js
