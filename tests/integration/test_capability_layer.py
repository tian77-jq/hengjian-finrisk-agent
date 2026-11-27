"""Agent 基础能力层：真实产品入口测试。

与单元测试的分工
----------------
单元测试证明"闸门会拦"；本文件证明**能力真的能从产品入口调起来**，并打印本次
实测到的数字（意图准确率、P95、soak 错误率）。断言只锁"结构完整、错误为 0、
口径标注存在"，**不把指标写成通过线**——那样又会变成"测试通过 = 能力达标"。

依《Agent 开发经》项目过失第 4 组：曾经成功冒充当前健康。所以这里每条都走
真实 HTTP 或真实子进程，不 mock 掉被测对象。
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import threading
from contextlib import contextmanager
from pathlib import Path

import pytest

from finrisk.capability import intent_baseline, latency, soak
from finrisk.web.server import Workbench, make_server

ROOT = Path(__file__).resolve().parents[2]
DATASET = ROOT / "tests" / "fixtures" / "intent_gold_v1.jsonl"


def _opener():
    """显式无代理：本机环境若设了 HTTP_PROXY，回环请求会被劫持成 502。"""
    import urllib.request
    return urllib.request.build_opener(urllib.request.ProxyHandler({}))


@contextmanager
def _serving(tmp_path, *, ready: bool = True):
    app = Workbench(db=tmp_path / "cap.db", out_dir=tmp_path / "reports",
                    samples=(), allow_files=(), requested_mode="drill", port=0,
                    sources_dir=tmp_path / "sources",
                    corpus_manifest=tmp_path / "corpus.json")
    if ready:
        assert app.ensure_ready() is None
    httpd = make_server(app)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    try:
        yield f"http://127.0.0.1:{app.port}", app
    finally:
        httpd.shutdown()
        httpd.server_close()


def _get(url: str, *, token: str | None = None) -> tuple[int, dict]:
    import urllib.error
    import urllib.request
    headers = {"Connection": "close"}
    if token:
        headers["X-Finrisk-Token"] = token
    req = urllib.request.Request(url, headers=headers)
    try:
        with _opener().open(req, timeout=30) as resp:
            return resp.status, json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        return exc.code, json.loads(exc.read().decode("utf-8"))


# --------------------------------------------------------------------------- #
# 1. /healthz 是真实部署入口
# --------------------------------------------------------------------------- #
def test_healthz_is_reachable_without_business_token(tmp_path):
    """容器探针不会带业务令牌；要求令牌的健康检查在编排里等于不可用。"""
    with _serving(tmp_path) as (base, _app):
        code, body = _get(f"{base}/healthz")
    assert code in (200, 503)
    assert body["contract"] == "healthz-v1"
    assert {c["name"] for c in body["checks"]} >= {"db_present", "db_readable",
                                                   "db_writable", "model_mode"}


def test_healthz_reports_database_ready_after_warmup(tmp_path):
    """启动预热后，探针必须立刻看到可用库，而不是 503。"""
    with _serving(tmp_path) as (base, app):
        code, body = _get(f"{base}/healthz")
        assert (app.db).is_file()
    db_items = {c["name"]: c for c in body["checks"]}
    assert db_items["db_present"]["ok"] is True
    assert db_items["db_readable"]["ok"] is True
    assert db_items["db_writable"]["ok"] is True
    assert code == 200, body


def test_healthz_fails_loudly_when_database_is_not_initialised(tmp_path):
    """未预热就必须报 db_present=False —— 证明检查不是永久返回 ok 的摆设。"""
    with _serving(tmp_path, ready=False) as (base, _app):
        code, body = _get(f"{base}/healthz")
    assert code == 503
    assert body["status"] == "fail"
    assert "db_present" in body["failed"]


def test_healthz_does_not_leak_absolute_paths(tmp_path):
    """免令牌端点不能把本机路径吐出去。"""
    with _serving(tmp_path) as (base, _app):
        _code, body = _get(f"{base}/healthz")
    blob = json.dumps(body, ensure_ascii=False)
    assert str(tmp_path) not in blob
    assert "C:\\" not in blob and "D:\\" not in blob


# --------------------------------------------------------------------------- #
# 2. 记忆跨进程
# --------------------------------------------------------------------------- #
def test_memory_survives_process_restart(tmp_path):
    """换一个解释器进程写入，当前进程必须能召回——这是"跨任务记忆"的最低门槛。"""
    db = tmp_path / "mem.db"
    script = (
        "import sys;from finrisk.capability.memory import MemoryStore;"
        f"s=MemoryStore(r'{db.as_posix()}');"
        "s.remember('交通银行2024年三季度营业收入 1234 百万元',"
        "kind='fact_anchor',task_id='T1');s.close();print('WROTE')")
    env = {**os.environ, "PYTHONIOENCODING": "utf-8", "PYTHONUTF8": "1"}
    env.pop("FINRISK_ROLE_JEV_PROXY", None)
    proc = subprocess.run([sys.executable, "-c", script], cwd=str(ROOT), env=env,
                          capture_output=True, text=True, timeout=120,
                          encoding="utf-8", errors="replace")
    assert proc.returncode == 0, proc.stderr
    assert "WROTE" in proc.stdout

    from finrisk.capability.memory import MemoryStore
    with MemoryStore(db) as s:
        r = s.recall("三季度营业收入", task_id="T1")
    assert r["hits"], r
    assert r["hits"][0]["text"].startswith("交通银行")


# --------------------------------------------------------------------------- #
# 3. 意图基线：真实数字
# --------------------------------------------------------------------------- #
def test_intent_baseline_measures_both_splits_and_reports_the_gap():
    rows = intent_baseline.load_dataset(DATASET)
    out = intent_baseline.compare_splits(rows)
    for key in ("base", "paraphrase"):
        d = out[key]
        assert d["samples"] >= 20
        assert 0.0 <= d["exact_match_accuracy"] <= 1.0
        assert d["confidence_kind"] == "score"
        assert "不可外推" in d["boundary"]
    # 词表命中率会明显高于换说法；这个落差本身就是结论，不许被抹平
    assert out["base"]["exact_match_accuracy"] >= out["paraphrase"]["exact_match_accuracy"]
    print(f"\n[intent] base n={out['base']['samples']} "
          f"acc={out['base']['exact_match_accuracy']} "
          f"macroF1={out['base']['macro_f1']} "
          f"unsafe_write={out['base']['unsafe_write_rate']} | "
          f"paraphrase n={out['paraphrase']['samples']} "
          f"acc={out['paraphrase']['exact_match_accuracy']}")


# --------------------------------------------------------------------------- #
# 4. 真实打点：延迟与稳定性
# --------------------------------------------------------------------------- #
def test_latency_probe_hits_real_endpoint_with_zero_errors(tmp_path):
    with _serving(tmp_path) as (base, _app):
        d = latency.probe_http(f"{base}/healthz", n=25, timeout=30, label="healthz")
    assert d["errors"] == 0, d
    assert d["statuses"] == {"200": 25}
    assert d["p95"] is not None and d["p95"] >= d["p50"]
    assert d["proxy_bypassed"] is True
    print(f"\n[latency] n={d['n']} p50={d['p50']}ms p95={d['p95']}ms p99={d['p99']}ms")


def test_short_soak_keeps_error_rate_zero(tmp_path):
    with _serving(tmp_path) as (base, _app):
        op = _opener()

        def one():
            with op.open(f"{base}/healthz", timeout=30) as resp:
                resp.read()

        r = soak.run(one, duration_s=3, min_iterations=15, label="healthz-3s")
    assert r["iterations"] >= 15
    assert r["errors"] == 0, r
    assert "未做 7×24" in r["boundary"]
    print(f"\n[soak] iters={r['iterations']} in {r['duration_s']}s "
          f"p95={r['p95_ms']}ms drift={r['latency_drift_ratio']}")


# --------------------------------------------------------------------------- #
# 5. 部署：监听地址与来源白名单必须解耦
# --------------------------------------------------------------------------- #
def test_allowed_origins_stay_loopback_even_when_bound_to_all_interfaces():
    """容器里必须监听 0.0.0.0 才能被端口映射转发，但"监听"不等于"同意任何来源"。

    这条是真实部署缺陷的回归：早期把白名单绑在 bind 地址上，容器内要么外部
    访问不到（绑回环），要么来源校验形同虚设（绑 0.0.0.0 后白名单变成 0.0.0.0）。
    """
    app = Workbench(db=Path("/tmp/x.db"), port=8765, host="0.0.0.0")
    origins = app.allowed_origins
    assert "http://127.0.0.1:8765" in origins
    assert "http://localhost:8765" in origins
    assert not any("0.0.0.0" in o for o in origins)
    assert not any("//10." in o or "//192.168." in o for o in origins)


def test_foreign_origin_is_still_rejected_when_bound_to_all_interfaces(tmp_path):
    """外部 Host 直连必须被 403 拒掉——这是解耦之后必须仍然成立的安全边界。"""
    import urllib.error
    import urllib.request

    with _serving(tmp_path) as (base, _app):
        req = urllib.request.Request(f"{base}/healthz",
                                     headers={"Host": "10.0.0.9:8765",
                                              "Connection": "close"})
        with pytest.raises(urllib.error.HTTPError) as exc:
            _opener().open(req, timeout=20)
    assert exc.value.code == 403
