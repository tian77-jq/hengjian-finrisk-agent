"""工具路由：有效变异反证。

《Agent 开发经》第 4 组过失——"反证没触发"不等于"修复有效"，"测试通过"也不等于
"测试有效"。这里对三条安全不变量各做一次**字节级变异**，确认对应测试真的会失败，
然后按 SHA256 校验还原是否字节一致。

任何一组 EFFECTIVE=False 都说明那条断言是摆设，必须重写断言而不是调宽预期。

用法：
    python tools/countercheck_tool_routing.py --json out.json
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import pathlib
import subprocess
import sys

ROOT = pathlib.Path(__file__).resolve().parents[1]
TARGET = ROOT / "src" / "finrisk" / "capability" / "tool_routing.py"
PY = sys.executable

MUTATIONS = (
    {
        "name": "M1_executable_default_true",
        "why": "路由若被标成可执行，就绕过了 schema 与人工确认两道闸门",
        "find": "    executable: bool = False",
        "replace": "    executable: bool = True",
        "test": "tests/unit/test_tool_routing.py::test_router_never_marks_anything_executable",
    },
    {
        "name": "M2_fallback_to_nearest_tool",
        "why": "没有对应工具时兜底成最近的工具，会把缺能力伪装成有能力",
        "find": "    intent = ib.classify(body)",
        "replace": "    return RoutingDecision('task_summary', {}, reason='兜底')\n    intent = ib.classify(body)",
        "test": "tests/unit/test_tool_routing.py::test_unsupported_intent_returns_none_instead_of_nearest_tool",
    },
    {
        "name": "M3_known_clarify_gap_patched",
        "why": "把已知缺口悄悄修掉而不更新台账，会让快照断言失去意义",
        "find": "    if len(body) <= 4 or ib._VAGUE.match(body):",
        "replace": "    if len(body) <= 12 or ib._VAGUE.match(body):",
        "test": "tests/unit/test_tool_routing.py::test_known_clarify_gap_is_visible",
    },
)


def sha256(path: pathlib.Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def run_test(node: str) -> tuple[int, str]:
    env = dict(os.environ)
    env.pop("FINRISK_ROLE_JEV_PROXY", None)
    env["PYTHONIOENCODING"] = "utf-8"
    env["PYTHONUTF8"] = "1"
    proc = subprocess.run(
        [PY, "-m", "pytest", node, "-q", "--tb=no", "-p", "no:cacheprovider",
         "--basetemp", os.path.join(os.environ.get("TEMP", "."), "pt-mut")],
        cwd=str(ROOT), capture_output=True, text=True, env=env, timeout=300)
    return proc.returncode, (proc.stdout or "") + (proc.stderr or "")


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--json", default=None)
    args = ap.parse_args()

    original_bytes = TARGET.read_bytes()
    before = hashlib.sha256(original_bytes).hexdigest()
    results = []

    try:
        for m in MUTATIONS:
            text = original_bytes.decode("utf-8")
            if m["find"] not in text:
                results.append({**{k: m[k] for k in ("name", "why", "test")},
                                "applied": False,
                                "detail": "锚点未命中，变异未生效"})
                continue
            mutated = text.replace(m["find"], m["replace"], 1)
            TARGET.write_bytes(mutated.encode("utf-8"))
            code, out = run_test(m["test"])
            failed = code != 0
            results.append({**{k: m[k] for k in ("name", "why", "test")},
                            "applied": True,
                            "test_exit": code,
                            "test_failed_as_expected": failed,
                            "EFFECTIVE": failed,
                            "tail": out.strip().splitlines()[-3:] if out.strip() else []})
            TARGET.write_bytes(original_bytes)          # 立即还原，避免连锁污染
    finally:
        TARGET.write_bytes(original_bytes)

    after = sha256(TARGET)
    restored = after == before

    # 还原后必须仍然全绿，否则说明还原不完整
    code_clean, _ = run_test("tests/unit/test_tool_routing.py")

    report = {
        "contract": "tool-routing-countercheck-v1",
        "target": str(TARGET.relative_to(ROOT)),
        "sha256_before": before,
        "sha256_after": after,
        "byte_identical_restore": restored,
        "no_MUTATED_residue": restored,
        "restored_suite_exit": code_clean,
        "restored_suite_green": code_clean == 0,
        "mutations": results,
        "all_effective": all(r.get("EFFECTIVE") for r in results),
        "boundary": "变异只验证断言有效性，不证明业务正确性",
    }
    text = json.dumps(report, ensure_ascii=False, indent=2)
    print(text)
    if args.json:
        pathlib.Path(args.json).write_text(text, encoding="utf-8")
    return 0 if report["all_effective"] and restored and code_clean == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
