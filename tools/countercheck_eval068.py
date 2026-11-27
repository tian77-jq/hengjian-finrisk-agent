"""EVAL-068 变异反证：本轮七道防线，每组撤掉一处就必须变红。

纪律同 EVAL-057 / 061 / 063 / 064：
- 每组**只改一处**源码，只跑**一条**定向用例；
- 还原按 **SHA256 字节还原**，并断言还原后同一用例变绿；
- 反证没触发 = 这道防线没有被测到，不能写成"已验证"。

七组变异
--------
- M1 0 次上限改回"等于零预算就拒绝"（次数不限失效）
- M2 provider 不再给空正文打结构化标记（调用方只能又去匹配中文串）
- M3 超时不再触发降级（上游挂起时用户干等）
- M4 降级档不再收紧单次超时（90s × 档数）
- M5 同 skill 同入参重复请求照旧重跑（白烧一次往返）
- M6 工具上限 3 → 4（次数约束失效）
- M7 回指锚点不设长度上界（长历史整段塞进降级档）

用法：python tools/countercheck_eval068.py
退出码：0 = 七组全部符合预期；1 = 有任一组不符合。
"""
from __future__ import annotations

import hashlib
import json
import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "var" / "eval068"
PY = Path(sys.executable)

CHAT = "tests/integration/test_chat_product.py"
BUDGET = "tests/integration/test_phase4e_budget_recovery.py"

MUTATIONS = [
    {
        "id": "M1",
        "title": "0 次上限改回「等于零预算就拒绝」",
        "file": "src/finrisk/modeladapter.py",
        "old": "            if config.max_calls_total > 0 and role_used >= config.max_calls_total:",
        "new": "            if config.max_calls_total >= 0 and role_used >= config.max_calls_total:  # MUTATION",
        "test": f"{BUDGET}::test_zero_call_caps_mean_unlimited_but_negative_is_rejected",
    },
    {
        "id": "M2",
        "title": "空正文不再打结构化标记",
        "file": "src/finrisk/providers.py",
        "old": ('                               error="JSON 模式返回空白 content"\n'
                '                                     f"（finish_reason={finish or \'unspecified\'}），不判成功",\n'
                "                               usage=self._usage_of(payload), finish_reason=finish_reason,\n"
                "                               empty_content=True)"),
        "new": ('                               error="JSON 模式返回空白 content"\n'
                '                                     f"（finish_reason={finish or \'unspecified\'}），不判成功",\n'
                "                               usage=self._usage_of(payload), finish_reason=finish_reason,\n"
                "                               empty_content=False)  # MUTATION"),
        "test": f"{CHAT}::test_provider_marks_empty_body_structurally",
    },
    {
        "id": "M3",
        "title": "超时不再触发降级",
        "file": "src/finrisk/web/chat_service.py",
        "old": '                if not (result.empty_content or result.status == "timeout"):',
        "new": "                if not result.empty_content:  # MUTATION",
        "test": f"{CHAT}::test_timeout_also_degrades_with_bounded_total_latency",
    },
    {
        "id": "M4",
        "title": "降级档不再收紧单次超时",
        "file": "src/finrisk/web/chat_service.py",
        "old": ('                tier_timeout = cfg.timeout_seconds\n'
                '                if candidate["tier"] != "full":\n'
                "                    tier_timeout = max(20.0, min(cfg.timeout_seconds,\n"
                "                                                 cfg.timeout_seconds / 2))"),
        "new": "                tier_timeout = cfg.timeout_seconds  # MUTATION",
        "test": f"{CHAT}::test_timeout_also_degrades_with_bounded_total_latency",
    },
    {
        "id": "M5",
        "title": "重复工具请求照旧重跑",
        "file": "src/finrisk/web/chat_service.py",
        "old": "                if signature in signatures:",
        "new": "                if False:  # MUTATION",
        "test": f"{CHAT}::test_identical_tool_request_is_not_executed_twice",
    },
    {
        "id": "M6",
        "title": "工具上限 3 → 4",
        "file": "src/finrisk/web/chat_service.py",
        "old": "DEFAULT_TOOL_CALLS = 3",
        "new": "DEFAULT_TOOL_CALLS = 4  # MUTATION",
        "test": f"{CHAT}::test_tool_calls_are_bounded_to_three",
    },
    {
        "id": "M7",
        "title": "回指锚点不设长度上界",
        "file": "src/finrisk/web/chat_service.py",
        "old": "ANCHOR_MAX_CHARS = 1200",
        "new": "ANCHOR_MAX_CHARS = 1_000_000  # MUTATION",
        "test": f"{CHAT}::test_reference_anchor_keeps_only_user_statements_and_is_bounded",
    },
]


def _sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _run(test: str) -> tuple[bool, str]:
    env = dict(os.environ)
    for key in ("FINRISK_ROLE_JEV_PROXY", "FINRISK_CHAT_TOOL_CALLS"):
        env.pop(key, None)
    env["PYTHONIOENCODING"] = "utf-8"
    env["PYTHONPATH"] = str(ROOT / "src")
    base = Path(os.environ.get("TEMP", "/tmp")) / "pt-eval068-mut"
    proc = subprocess.run(
        [str(PY), "-m", "pytest", "-q", test, f"--basetemp={base}",
         "-p", "no:cacheprovider"],
        cwd=ROOT, capture_output=True, text=True, env=env, timeout=900,
    )
    lines = [ln for ln in (proc.stdout or "").strip().splitlines() if ln.strip()]
    return proc.returncode == 0, "\n".join(lines[-3:])


def main() -> int:
    OUT.mkdir(parents=True, exist_ok=True)
    receipt = {"contract": "countercheck-v1", "eval": "EVAL-068", "mutations": []}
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
