"""构建清单与运行时探针：验收"实际入口对应哪版源码"，不做字面哈希相等要求。"""
import json

from finrisk import CODE_VERSION
from finrisk.build import probe, source_hash, verify_manifest, write_manifest
from finrisk.cli import main


def test_probe_reports_required_fields():
    from finrisk.modelconfig import PROMPT_VERSION, SCHEMA_VERSION
    data = probe()
    assert data["model_mode"] == "none"          # legacy static build field, not runtime health
    assert data["real_call_verified"] is False
    assert data["prompt_version"] == PROMPT_VERSION
    assert data["schema_version"] == SCHEMA_VERSION
    assert data["model_runtime_mode"] in ("off", "real", "stub")
    assert len(data["source_hash"]) == 64
    assert len(data["docs_hash"]) == 64
    assert len(data["config_hash"]) == 64
    assert data["code_version"] == CODE_VERSION
    assert data["entry"] == "python -m finrisk.cli"


def test_config_hash_covers_numeric_config():
    """配置哈希必须对精度/舍入/schema 变化敏感，否则"配置没变"就是空话。"""
    import finrisk.build as b
    before = b.config_hash()
    try:
        b.NUMERIC_CONFIG = {**b.NUMERIC_CONFIG, "decimal_prec": 12}
        assert b.config_hash() != before
    finally:
        b.NUMERIC_CONFIG = {**b.NUMERIC_CONFIG, "decimal_prec": 28}
    assert b.config_hash() == before


def test_source_hash_is_stable_within_a_run():
    assert source_hash() == source_hash()


def test_write_manifest_roundtrip(tmp_path):
    target = tmp_path / "build_manifest.json"
    data = write_manifest(target)
    loaded = json.loads(target.read_text(encoding="utf-8"))
    assert loaded["source_hash"] == data["source_hash"]
    assert loaded["build_hash_reason"]


def test_cli_probe_exit_code(capsys):
    assert main(["probe"]) == 0
    out = json.loads(capsys.readouterr().out)
    assert out["model_mode"] == "none"


def test_cli_smoke_runs_full_chain(capsys):
    """内部 CLI 的 smoke 用冻结夹具跑完整链路；它证明的是"串起来能用"，
    不证明抽取正确（夹具由人工核对）。"""
    assert main(["smoke"]) == 0
    out = capsys.readouterr().out
    assert "13/13 通过" in out


def test_cli_unknown_command(capsys):
    assert main(["nope"]) == 2


def test_product_build_manifest_matches_current_tree():
    """发布阻塞回归：产品树里的清单必须与当前源码树逐字段一致。

    只做 write_manifest(tmp_path) 的「自生成自验」发现不了「提交时忘了重生成清单」。
    """
    import finrisk.build as b
    product = b.ROOT / "build_manifest.json"
    assert product.is_file(), f"缺少产品构建清单: {product}"
    recorded = json.loads(product.read_text(encoding="utf-8"))
    current = probe()
    for key in ("source_hash", "build_hash", "docs_hash", "config_hash",
                "code_version", "prompt_version", "schema_version"):
        assert recorded.get(key) == current[key], (
            f"build_manifest.json 的 {key} 与当前源码树不一致："
            f"清单={recorded.get(key)!r} 当前={current[key]!r}，请重生成清单后再发布")


def test_verify_manifest_accepts_product_manifest():
    """责任层入口必须能直接核对产品清单，而不是只在临时文件上自生成自验。"""
    import finrisk.build as b
    report = verify_manifest(b.ROOT / "build_manifest.json")
    assert report["ok"] is True, report
    assert report["reason"] == "ok"
    assert report["recorded_source_hash"] == report["current_source_hash"] == probe()["source_hash"]
    assert report["mismatches"] == []


def test_verify_manifest_detects_stale_identity_and_forged_safety_flag(tmp_path):
    target = tmp_path / "build_manifest.json"
    data = write_manifest(target)
    data["source_hash"] = "0" * 64
    data["build_hash"] = "1" * 64           # 清单里两个同源字段各自独立比对
    data["real_call_verified"] = True       # 静态安全字段不许被手工改成「已验证」
    target.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    report = verify_manifest(target)
    assert report["ok"] is False
    assert report["reason"] == "manifest_drift"
    found = {m["field"]: m for m in report["mismatches"]}
    assert found["source_hash"]["reason"] == "stale"
    assert found["source_hash"]["current"] == probe()["source_hash"]
    assert found["real_call_verified"]["recorded"] is True
    assert found["real_call_verified"]["current"] is False
    assert found["build_hash"]["recorded"] == "1" * 64
    assert found["build_hash"]["current"] == probe()["build_hash"]


def test_verify_manifest_detects_missing_field(tmp_path):
    target = tmp_path / "build_manifest.json"
    data = write_manifest(target)
    del data["schema_version"]
    target.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    report = verify_manifest(target)
    assert report["ok"] is False
    assert {"field": "schema_version", "recorded": None,
            "current": probe()["schema_version"], "reason": "missing"} in report["mismatches"]


def test_verify_manifest_rejects_missing_unreadable_and_non_object(tmp_path):
    assert verify_manifest(tmp_path / "nope.json")["reason"] == "manifest_missing"
    bad_json = tmp_path / "bad.json"
    bad_json.write_text("{not json", encoding="utf-8")
    assert verify_manifest(bad_json)["reason"] == "manifest_unreadable"
    array = tmp_path / "array.json"
    array.write_text("[]", encoding="utf-8")
    assert verify_manifest(array)["reason"] == "manifest_not_object"


def test_verify_manifest_catches_drift_after_generation(tmp_path, monkeypatch):
    """清单写完后配置又改了：必须由代码报漂移，不能靠人记得重跑命令。"""
    import finrisk.build as b
    target = tmp_path / "build_manifest.json"
    write_manifest(target)
    assert verify_manifest(target)["ok"] is True
    monkeypatch.setattr(b, "NUMERIC_CONFIG", {**b.NUMERIC_CONFIG, "decimal_prec": 12})
    report = verify_manifest(target)
    assert report["ok"] is False
    assert {m["field"] for m in report["mismatches"]} >= {"config_hash"}


def test_verify_manifest_ignores_machine_specific_fields(tmp_path):
    """python / executable / libs / model_runtime_mode 随机器变化，不该判成漂移。"""
    target = tmp_path / "build_manifest.json"
    data = write_manifest(target)
    data.update({"python": "0.0", "executable": "/nowhere/python",
                 "libs": {}, "model_runtime_mode": "stub"})
    target.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    assert verify_manifest(target)["ok"] is True


def test_cli_manifest_check_exit_codes(capsys, tmp_path):
    import finrisk.build as b
    from finrisk.cli import EXIT_DOMAIN
    assert main(["manifest", "--check", str(b.ROOT / "build_manifest.json")]) == 0
    assert json.loads(capsys.readouterr().out)["ok"] is True
    stale = tmp_path / "stale.json"
    data = json.loads((b.ROOT / "build_manifest.json").read_text(encoding="utf-8"))
    data["source_hash"] = "f" * 64
    stale.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    assert main(["manifest", "--check", str(stale)]) == EXIT_DOMAIN
    assert json.loads(capsys.readouterr().out)["reason"] == "manifest_drift"


def test_cli_manifest_write_then_self_check(capsys, tmp_path):
    target = tmp_path / "build_manifest.json"
    assert main(["manifest", str(target)]) == 0
    written = json.loads(capsys.readouterr().out)
    assert written["source_hash"] == probe()["source_hash"]
    assert verify_manifest(target)["ok"] is True
