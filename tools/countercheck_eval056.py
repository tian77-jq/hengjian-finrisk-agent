"""EVAL-056 变异反证：检索链路的每条"如实报告"撤掉后必须变红。

纪律同前：反证没触发 = 无法证明这条防线有效；还原按 **SHA256 字节还原**；
每组只撤一处、只打一条用例。

八组变异
--------
- M1 「通道没跑起来」不许伪装成「查了但没结果」
- M2 片段预览必须标明被截断
- M3 外网费用观测不到就不许写 0
- M4 外网条数必须按服务端上限截断
- M5 「只登记了契约」不许并进「执行失败」
- M6 绑定执行器后必须摘掉 contract_only 标签
- M7 出网默认关闭（不许替用户决定）
- M8 页面上的「公开网页」不许默认勾选

用法：python tools/countercheck_eval056.py
退出码：0 = 全部按预期；1 = 有一组不符合预期。
"""
from __future__ import annotations

import hashlib
import json
import os
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "var" / "eval056"
PY = ROOT / ".venv" / "Scripts" / "python.exe"

U = "tests/unit/test_eval056_retrieval.py"
E = "tests/unit/test_eval056_evidence.py"
I = "tests/integration/test_eval056_evidence_entry.py"

MUTATIONS = [
    {
        "id": "M1",
        "title": "撤销「索引缺失报 unavailable」（改成 empty 冒充查过了）",
        "file": "src/finrisk/skills/retrieval.py",
        "old": '            return {"tool": "corpus_search", "status": "unavailable", "query": query,',
        "new": '            return {"tool": "corpus_search", "status": "empty", "query": query,',
        "test": f"{U}::test_missing_index_is_unavailable_not_empty",
    },
    {
        "id": "M2",
        "title": "撤销「片段预览标注截断」",
        "file": "src/finrisk/skills/retrieval.py",
        "old": '            "snippet_truncated": len(text) > PREVIEW_CHARS,',
        "new": '            "snippet_truncated": False,',
        "test": f"{U}::test_local_hits_are_candidates_with_page_and_truncation_flag",
    },
    {
        "id": "M3",
        "title": "撤销「费用未观测标注」（改成写 0）",
        "file": "src/finrisk/skills/retrieval.py",
        "old": '                "cost": "cost_unobserved"}',
        "new": '                "cost": "0"}',
        "test": f"{U}::test_web_disabled_passes_status_through_without_hits",
    },
    {
        "id": "M4",
        "title": "撤销「外网条数按上限截断」",
        "file": "src/finrisk/skills/retrieval.py",
        "old": "        count = min(asked, WEB_MAX_COUNT)",
        "new": "        count = asked",
        "test": f"{U}::test_web_limit_is_clamped_to_provider_maximum",
    },
    {
        "id": "M5",
        "title": "撤销「契约态与执行失败分开报」",
        "file": "src/finrisk/evidence.py",
        "old": '        status = "contract_only" if any("没有绑定本地执行器" in r for r in exc.reasons) \\\n            else "rejected"',
        "new": '        status = "rejected"',
        "test": f"{E}::test_unbound_contract_is_reported_as_contract_only",
    },
    {
        "id": "M6",
        "title": "撤销「绑定后摘掉 contract_only 标签」",
        "file": "src/finrisk/capability/tool_registry.py",
        "old": '        tags = tuple(t for t in spec.tags if t != "contract_only")',
        "new": "        tags = tuple(spec.tags)",
        "test": f"{U}::test_bind_replaces_contract_tag_and_is_idempotent",
    },
    {
        "id": "M7",
        "title": "撤销「出网默认关闭」",
        "file": "src/finrisk/web/server.py",
        "old": '        "web_enabled_by_default": False,',
        "new": '        "web_enabled_by_default": True,',
        "test": f"{I}::test_evidence_config_reports_channels_without_dispatch",
    },
    {
        "id": "M8",
        "title": "撤销「网页通道默认不勾选」",
        "file": "src/finrisk/web/static/evidence.html",
        "old": '          <input type="checkbox" id="e-web">',
        "new": '          <input type="checkbox" id="e-web" checked>',
        "test": f"{I}::test_evidence_page_served_with_two_channel_copy",
    },
]


def _sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _run(test: str) -> tuple[bool, str]:
    env = dict(os.environ)
    env.pop("FINRISK_ROLE_JEV_PROXY", None)
    env["PYTHONIOENCODING"] = "utf-8"
    env["PYTHONPATH"] = str(ROOT / "src")
    base = Path(os.environ.get("TEMP", "/tmp")) / "pt-eval056-mut"
    proc = subprocess.run([str(PY), "-m", "pytest", "-q", test, f"--basetemp={base}"],
                          cwd=ROOT, capture_output=True, text=True, env=env, timeout=900)
    lines = [ln for ln in (proc.stdout or "").strip().splitlines() if ln.strip()]
    return proc.returncode == 0, "\n".join(lines[-3:])


def main() -> int:
    OUT.mkdir(parents=True, exist_ok=True)
    receipt = {"contract": "countercheck-v1", "eval": "EVAL-056", "mutations": []}
    ok_all = True
    for m in MUTATIONS:
        path = ROOT / m["file"]
        original = path.read_bytes()
        before = _sha(path)
        text = original.decode("utf-8")
        if m["old"] not in text:
            ok_all = False
            receipt["mutations"].append({"id": m["id"], "title": m["title"],
                                         "file": m["file"], "status": "ANCHOR_MISSED"})
            print(f"{m['id']} ANCHOR_MISSED {m['title']}")
            continue
        path.write_bytes(text.replace(m["old"], m["new"], 1).encode("utf-8"))
        mutated_sha = _sha(path)
        red, red_tail = _run(m["test"])
        path.write_bytes(original)
        restored = _sha(path)
        green, green_tail = _run(m["test"])
        passed = (not red) and green and restored == before
        ok_all = ok_all and passed
        record = {"id": m["id"], "title": m["title"], "file": m["file"],
                  "sha_before": before, "sha_mutated": mutated_sha,
                  "sha_restored": restored, "bytes_restored": restored == before,
                  "test": m["test"], "mutated_test_failed": not red,
                  "restored_test_passed": green,
                  "mutated_tail": red_tail, "restored_tail": green_tail,
                  "status": "OK" if passed else "UNEXPECTED"}
        receipt["mutations"].append(record)
        print(f"{record['id']:4s} {record['status']:10s} {record['title']}")

    receipt["all_ok"] = ok_all
    receipt["bytes_restored_all"] = all(r.get("bytes_restored") for r in receipt["mutations"])
    (OUT / "countercheck.json").write_text(
        json.dumps(receipt, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    print(f"all_ok={ok_all} bytes_restored_all={receipt['bytes_restored_all']}")
    return 0 if ok_all else 1


if __name__ == "__main__":
    raise SystemExit(main())
