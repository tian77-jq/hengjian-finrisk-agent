"""EVAL-064 变异反证：六道新防线，每组撤掉一处就必须变红。

纪律同 EVAL-057 / 061 / 063：
- 每组**只改一处**源码，只跑**一条**定向用例；
- 还原按 **SHA256 字节还原**，并断言还原后同一用例变绿；
- 反证没触发 = 这道防线没有被测到，不能写成"已验证"。

六组变异
--------
- M1 可选节点失败改回中断主链（整链变 failed）
- M2 数值扫描恢复"上游为空就报错"（空事实链直接炸）
- M3 绑定核验不再把"自报已支持却绑不上"判为矛盾
- M4 两期比较不看单位（万元和亿元被当成可比）
- M5 注入扫描改看摘要而不是原文（摘要已把攻击措辞压掉）
- M6 规模阈值塌缩（一切都走 inventory，full 档形同虚设）

用法：python tools/countercheck_eval064.py
退出码：0 = 六组全部符合预期；1 = 有任一组不符合。
"""
from __future__ import annotations

import hashlib
import json
import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "var" / "eval064"
PY = Path(sys.executable)

UNIT_HANDLERS = "tests/unit/test_eval064_fin_handlers.py"
UNIT_MEMORY = "tests/unit/test_eval064_memory_policy.py"
INTEG = "tests/integration/test_eval064_workflow_entry.py"

MUTATIONS = [
    {
        "id": "M1",
        "title": "可选节点失败改回中断主链",
        "file": "src/finrisk/skills/workflow.py",
        "old": "            if step.optional:\n                continue",
        "new": "            if False:  # MUTATION\n                continue",
        "test": f"{INTEG}::test_optional_node_failure_does_not_break_main_chain",
    },
    {
        "id": "M2",
        "title": "数值扫描恢复「上游为空就报错」",
        "file": "src/finrisk/skills/builtin.py",
        "old": '        if isinstance(upstream, Mapping) and "facts" in upstream:',
        "new": '        if isinstance(upstream, Mapping) and upstream.get("facts"):  # MUTATION',
        "test": f"{INTEG}::test_run_fin_chain_without_task_reports_gaps_not_fake_success",
    },
    {
        "id": "M3",
        "title": "自报已支持但绑不上时不再判矛盾",
        "file": "src/finrisk/skills/fin_handlers.py",
        "old": ("    contradictions = [f[\"claim_id\"] for f in findings\n"
                "                      if any(\"状态与证据矛盾\" in p for p in f[\"problems\"])]"),
        "new": "    contradictions = []  # MUTATION",
        "test": f"{UNIT_HANDLERS}::test_verify_blocks_when_self_declared_supported_but_unbound",
    },
    {
        "id": "M4",
        "title": "两期比较不看单位",
        "file": "src/finrisk/skills/fin_handlers.py",
        "old": "        if (cur.get(\"unit\") or \"\") != (prev.get(\"unit\") or \"\"):",
        "new": "        if False:  # MUTATION",
        "test": f"{UNIT_HANDLERS}::test_pair_compare_refuses_to_convert_units",
    },
    {
        "id": "M5",
        "title": "注入扫描改看摘要而不是原文",
        "file": "src/finrisk/capability/memory_bridge.py",
        "old": '            raw_text = str(hit.get("_raw") or hit.get("text") or "")',
        "new": '            raw_text = str(hit.get("text") or "")  # MUTATION',
        "test": f"{UNIT_MEMORY}::test_injection_scan_uses_raw_text_in_inventory_mode",
    },
    {
        "id": "M6",
        "title": "规模阈值塌缩（full 档形同虚设）",
        "file": "src/finrisk/capability/memory_bridge.py",
        "old": "FULL_MAX = 100",
        "new": "FULL_MAX = 0  # MUTATION",
        "test": f"{UNIT_MEMORY}::test_policy_thresholds_follow_item_count",
    },
]


def _sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _run(test: str) -> tuple[bool, str]:
    env = dict(os.environ)
    env.pop("FINRISK_ROLE_JEV_PROXY", None)
    env["PYTHONIOENCODING"] = "utf-8"
    env["PYTHONPATH"] = str(ROOT / "src")
    base = Path(os.environ.get("TEMP", "/tmp")) / "pt-eval064-mut"
    proc = subprocess.run(
        [str(PY), "-m", "pytest", "-q", test, f"--basetemp={base}",
         "-p", "no:cacheprovider"],
        cwd=ROOT, capture_output=True, text=True, env=env, timeout=900,
    )
    lines = [ln for ln in (proc.stdout or "").strip().splitlines() if ln.strip()]
    return proc.returncode == 0, "\n".join(lines[-3:])


def main() -> int:
    OUT.mkdir(parents=True, exist_ok=True)
    receipt = {"contract": "countercheck-v1", "eval": "EVAL-064", "mutations": []}
    ok_all = True
    for mutation in MUTATIONS:
        path = ROOT / mutation["file"]
        original = path.read_bytes()
        before = _sha(path)
        text = original.decode("utf-8")
        # 工程里既有 LF 也有 CRLF：锚点按目标文件真实换行符归一化。
        newline = "\r\n" if "\r\n" in text else "\n"
        old = mutation["old"].replace("\n", newline)
        new = mutation["new"].replace("\n", newline)
        if old not in text:
            ok_all = False
            receipt["mutations"].append({"id": mutation["id"],
                                         "title": mutation["title"],
                                         "file": mutation["file"],
                                         "status": "ANCHOR_MISSED"})
            print(f"{mutation['id']} ANCHOR_MISSED {mutation['title']}")
            continue
        path.write_bytes(text.replace(old, new, 1).encode("utf-8"))
        mutated_sha = _sha(path)
        try:
            red, red_tail = _run(mutation["test"])
        finally:
            # 即使测试超时/崩溃也必须按原始字节写回，绝不留下变异态。
            path.write_bytes(original)
        restored = _sha(path)
        green, green_tail = _run(mutation["test"])
        passed = (not red) and green and restored == before
        ok_all = ok_all and passed
        record = {
            "id": mutation["id"], "title": mutation["title"],
            "file": mutation["file"],
            "sha_before": before, "sha_mutated": mutated_sha,
            "sha_restored": restored, "bytes_restored": restored == before,
            "test": mutation["test"], "mutated_test_failed": not red,
            "restored_test_passed": green,
            "mutated_tail": red_tail, "restored_tail": green_tail,
            "status": "OK" if passed else "UNEXPECTED",
        }
        receipt["mutations"].append(record)
        print(f"{record['id']:4s} {record['status']:10s} {record['title']}")

    receipt["all_ok"] = ok_all
    receipt["bytes_restored_all"] = all(
        item.get("bytes_restored") for item in receipt["mutations"])
    (OUT / "countercheck.json").write_text(
        json.dumps(receipt, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    print(f"all_ok={ok_all} bytes_restored_all={receipt['bytes_restored_all']}")
    return 0 if ok_all else 1


if __name__ == "__main__":
    raise SystemExit(main())
