"""EVAL-049：场景化入口分组 + 客户信任资产（/trust）的契约测试。

两条主张被锁死，防止以后被"优化"回去：

1. **入口按客户要办的事分组**，不按功能名分组。界面里不许露 `risk_review`
   这类任务代码；场景问句必须短到 208px 侧栏里不断词——断在"站/不住"这种
   位置会被读成相反意思。
2. **信任页只写可核验的事**。限制条数要能自证（声明几条就得有几行），
   关键数字必须带真实编号，且**不许**出现"已验收／客户案例／第三方评测"
   这类没发生过的事。

边界：只证明"页面结构与措辞符合上述规则、且真实 HTTP 入口可达"，
不证明视觉审美、不证明客户已经信任、不改变任何业务裁决。
"""
from __future__ import annotations

import json
import re
import threading
from contextlib import contextmanager
from pathlib import Path

import pytest

from finrisk.api import CAPABILITY_MATRIX
from finrisk.capability import badcases
from finrisk.task_profiles import TASK_PROFILES
from finrisk.web.server import Workbench, make_server

ROOT = Path(__file__).resolve().parents[2]
STATIC = ROOT / "src" / "finrisk" / "web" / "static"
SLOGAN = "数字有来路，结论有边界。"
BRAND = "衡鉴"

#: 侧栏宽 208px、字号 12.5px，一行约 13 个汉字。留出余量设 12。
SCENE_MAX_CHARS = 12


def _read(name: str) -> str:
    return (STATIC / name).read_text(encoding="utf-8")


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


# --------------------------------------------------------------------------- #
# 1. 场景化入口：后端契约
# --------------------------------------------------------------------------- #
def test_every_entry_answers_a_customer_question():
    """每个入口必须能回答"我什么时候会用到它"，不能只有功能名。"""
    for entry in CAPABILITY_MATRIX["task_types"]:
        question = entry.get("question", "")
        assert question, f"{entry['code']} 缺少场景问句"
        assert question.endswith(("？", "?")), f"{question} 应是问句"
        assert entry.get("audience"), f"{entry['code']} 缺少适用角色"


def test_scene_question_fits_the_narrow_sidebar():
    """问句太长会在 208px 侧栏里断在词中间，读成语义相反。"""
    for entry in CAPABILITY_MATRIX["task_types"]:
        question = entry["question"]
        assert len(question) <= SCENE_MAX_CHARS, (
            f"{entry['code']} 的场景问句 {question!r} 有 {len(question)} 字，"
            f"超过侧栏可容纳的 {SCENE_MAX_CHARS} 字")


def test_entry_label_matches_the_service_layer_display_name():
    """同一能力不许在页面上出现两个名字（曾出现"风险核验"vs"财报核验"）。"""
    for entry in CAPABILITY_MATRIX["task_types"]:
        profile = TASK_PROFILES[entry["code"]]
        assert entry["name"] == profile.display_name, (
            f"{entry['code']} 页面名 {entry['name']!r} 与业务规则表 "
            f"{profile.display_name!r} 不一致")


def test_available_entry_points_to_a_real_route():
    for entry in CAPABILITY_MATRIX["task_types"]:
        if not entry["available"]:
            continue
        route = entry.get("entry")
        assert isinstance(route, str) and route.startswith("/"), (
            f"{entry['code']} 标为可用却没有可跳转入口：{route!r}")


def test_unavailable_entry_has_no_link():
    """未开放的能力不能给死链——点进去 404 比不开放更伤人。"""
    for entry in CAPABILITY_MATRIX["task_types"]:
        if entry["available"]:
            continue
        assert entry.get("entry") is None, (
            f"{entry['code']} 未开放却给了入口 {entry['entry']!r}")


# --------------------------------------------------------------------------- #
# 2. 场景化入口：渲染层
# --------------------------------------------------------------------------- #
def test_sidebar_section_speaks_the_customers_language():
    home = _read("index.html")
    for required in ('id="new-chat"', 'id="show-chats"', 'id="show-docs"'):
        assert required in home, required
    for label in ("新对话", "对话", "资料"):
        assert label in home
    assert "入口类型" not in home and "详细工作台" not in home


def test_scene_renders_above_product_name():
    """先场景、后产品名；顺序反了又变成"先讲我们叫什么"。"""
    js = _read("app.js")
    match = re.search(r"function renderTaskTypes\(\) \{(.*?)\n\}", js, re.S)
    assert match, "renderTaskTypes 函数体结构变了，用例需要同步"
    body = match.group(1)
    assert 'class="tt-scene"' in body
    assert body.index('class="tt-scene"') < body.index('class="tt-name"')


def test_task_code_is_never_shown_to_the_user():
    """任务代码（risk_review 等）是内部标识，不该出现在界面文本里。"""
    js = _read("app.js")
    match = re.search(r"function renderTaskTypes\(\) \{(.*?)\n\}", js, re.S)
    assert match
    assert "t.code" not in match.group(1), "入口卡又把内部任务代码渲染出来了"


# --------------------------------------------------------------------------- #
# 3. 信任页：结构与可达性
# --------------------------------------------------------------------------- #
def test_trust_link_is_on_every_page():
    """信任页不能是孤岛——每张页面都得能走到它。"""
    for name in ("index.html", "research.html", "websearch.html", "trust.html"):
        assert "/trust" in _read(name), name


def test_trust_page_reachable_over_real_http(tmp_path):
    import urllib.request

    with _serving(tmp_path) as (base, token):
        req = urllib.request.Request(base + "/trust", headers={"X-Finrisk-Token": token})
        with urllib.request.urlopen(req, timeout=30) as resp:
            assert resp.status == 200
            html = resp.read().decode("utf-8")
    assert BRAND in html
    assert SLOGAN in html


def test_trust_page_keeps_one_slogan():
    """主张一句就够；多写几遍就变口号刷墙。"""
    assert _read("trust.html").count(SLOGAN) == 1


def test_trust_page_is_static_and_reads_no_task_data():
    """信任页是公开说明：不注入会话令牌，避免被当成有权限的接口。"""
    html = _read("trust.html")
    assert "__FINRISK_TOKEN__" not in html
    assert "finrisk-token" not in html


# --------------------------------------------------------------------------- #
# 4. 信任页：内容必须自证
# --------------------------------------------------------------------------- #
def test_declared_limit_count_equals_table_rows():
    """自己写"共 N 条"，就得真有 N 行——否则是空口承诺。"""
    html = _read("trust.html")
    declared = re.search(r"共\s*(\d+)\s*条", html)
    assert declared, "缺少「共 N 条」的声明"
    body = re.search(r"<tbody>(.*?)</tbody>", html, re.S)
    assert body, "限制表格结构变了"
    rows = body.group(1).count("<tr>")
    assert int(declared.group(1)) == rows, (
        f"声明 {declared.group(1)} 条，实际 {rows} 行")


def test_trust_page_cites_traceable_identifiers():
    """样例必须能落到具体事实与计算编号，不能只给一个漂亮数字。"""
    html = _read("trust.html")
    for needle in ("142,343", "133,368", "6.73", "6.7295",
                   "FCT-acfad736607b55ff", "CAL-1a283fbfcf2f6f27",
                   "SPEC-004", "SPEC-005"):
        assert needle in html, f"样例缺少可追溯项：{needle}"


def test_trust_page_reports_the_real_badcase_count():
    """页面上的缺陷条数必须等于台账实际条数，不能凭印象写。"""
    cases = badcases.load(ROOT / "badcases" / "badcases.json")
    html = _read("trust.html")
    assert f">{len(cases)} <small>条" in html, (
        f"台账实际 {len(cases)} 条，页面写的不是这个数")


def test_trust_page_states_it_has_no_sla():
    """单机本地部署没有可用性承诺，这句话必须在页面上有。"""
    html = _read("trust.html")
    assert "不承诺可用性" in html
    assert "SLA" in html
    assert "单机本地" in html


def test_trust_page_admits_unfinished_delivery():
    """正式交付 0/3、人工复核 0 条这类事实必须写在明面上。"""
    html = _read("trust.html")
    assert "0 / 3" in html or "0/3" in html
    assert "未上线" in html
    assert "unreviewed" in html


def test_trust_page_claims_no_customer_or_third_party_validation():
    """反向断言：没发生过的事一个字都不许写。

    这些词一旦出现，说明有人把营销稿混进了证据页。
    """
    html = _read("trust.html")
    for banned in ("客户案例", "第三方评测", "已通过验收", "已上线运行",
                   "转化率提升", "行业领先", "唯一", "权威认证"):
        assert banned not in html, f"信任页出现未经证实的说法：{banned}"
