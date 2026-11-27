"""EVAL-063 变异反证：六道新防线撤掉后必须变红。

纪律同 EVAL-057 / EVAL-061：反证没触发 = 无法证明这道防线有效；
每组**只撤一处**、只打一条用例；还原按 **SHA256 字节还原**。

六组变异
--------
- M1 画像接受一切确认级别（proposed 也能进提示词）
- M2 冲突不再排除，直接取第一个已确认值
- M3 预算超限改为**截断正文**而不是整条丢弃
- M4 记忆读失败不再降级，直接抛出拖垮对话
- M5 混合召回的向量通道不再遵守作用域隔离
- M6 关会话不再落对话锚点

用法：python tools/countercheck_eval063.py
退出码：0 = 全部按预期；1 = 有一组不符合预期。
"""
from __future__ import annotations

import hashlib
import json
import os
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "var" / "eval063"
PY = ROOT / ".venv" / "Scripts" / "python.exe"

UNIT = "tests/unit/test_eval063_vector_profile.py"
INTEG = "tests/integration/test_eval063_memory_readpath.py"

MUTATIONS = [
    {
        "id": "M1",
        "title": "画像接受一切确认级别（proposed 也进提示词）",
        "file": "src/finrisk/capability/profile.py",
        "old": "        if confirmation == CONFIRMED:",
        "new": "        if True:  # MUTATION",
        "test": f"{UNIT}::test_profile_applied_only_from_confirmed_human",
    },
    {
        "id": "M2",
        "title": "冲突不再排除，直接取第一个已确认值",
        "file": "src/finrisk/capability/profile.py",
        "old": "        if len(by_value) == 1:",
        "new": "        if True:  # MUTATION",
        "test": f"{UNIT}::test_profile_conflict_is_reported_not_resolved",
    },
    {
        "id": "M3",
        "title": "预算超限改为截断正文（会造出假数字）",
        "file": "src/finrisk/capability/memory_bridge.py",
        "old": ('                dropped.append({"item_id": item_id, "chars": len(text),\n'
                '                                "reason": "max_chars"})\n'
                '                continue'),
        "new": ('                text = text[: max(0, limit.max_chars - used_chars)]\n'
                '                used_chars += len(text)\n'
                '                kept.append({"item_id": item_id, "kind": hit.get("kind"),\n'
                '                             "scope": hit.get("scope"), "text": text,\n'
                '                             "score": hit.get("score"), "is_fact": False,\n'
                '                             "provenance": {"source": hit.get("source")}})\n'
                '                continue'),
        "test": f"{INTEG}::test_budget_drops_whole_items_and_never_truncates",
    },
    {
        "id": "M4",
        "title": "记忆读失败不再降级（抛出拖垮对话）",
        "file": "src/finrisk/capability/session.py",
        "old": ('        except Exception as exc:                             # noqa: BLE001\n'
                '            self._memory_failures += 1\n'
                '            self._memory_last_error = f"{type(exc).__name__}: {str(exc)[:200]}"\n'
                '            return {"contract": "memory-context-v1", "status": "unavailable",'),
        "new": ('        except ZeroDivisionError as exc:                      # MUTATION\n'
                '            self._memory_failures += 1\n'
                '            self._memory_last_error = f"{type(exc).__name__}: {str(exc)[:200]}"\n'
                '            return {"contract": "memory-context-v1", "status": "unavailable",'),
        "test": f"{INTEG}::test_memory_failure_degrades_but_is_observable",
    },
    {
        "id": "M5",
        "title": "向量通道不再遵守作用域隔离",
        "file": "src/finrisk/capability/memory.py",
        "old": ('            "   AND (scope=\'global\' OR task_id = ?)"\n'
                '            " ORDER BY created_at, item_id LIMIT ?",'),
        "new": ('            "   AND (scope=\'global\' OR ? IS NOT NULL)"\n'
                '            " ORDER BY created_at, item_id LIMIT ?",'),
        "test": f"{UNIT}::test_recall_hybrid_respects_scope_isolation",
    },
    {
        "id": "M6",
        "title": "关会话不再落对话锚点",
        "file": "src/finrisk/capability/session.py",
        "old": "                self._persist_anchor_locked(session)",
        "new": "                pass  # MUTATION",
        "test": f"{INTEG}::test_close_endpoint_persists_anchor_only_for_complete_context",
    },
]


def _sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _run(test: str) -> tuple[bool, str]:
    env = dict(os.environ)
    env.pop("FINRISK_ROLE_JEV_PROXY", None)
    env["PYTHONIOENCODING"] = "utf-8"
    env["PYTHONPATH"] = str(ROOT / "src")
    base = Path(os.environ.get("TEMP", "/tmp")) / "pt-eval063-mut"
    proc = subprocess.run(
        [str(PY), "-m", "pytest", "-q", test, f"--basetemp={base}",
         "-p", "no:cacheprovider"],
        cwd=ROOT, capture_output=True, text=True, env=env, timeout=900,
    )
    lines = [ln for ln in (proc.stdout or "").strip().splitlines() if ln.strip()]
    return proc.returncode == 0, "\n".join(lines[-3:])


def main() -> int:
    OUT.mkdir(parents=True, exist_ok=True)
    receipt = {"contract": "countercheck-v1", "eval": "EVAL-063", "mutations": []}
    ok_all = True
    for mutation in MUTATIONS:
        path = ROOT / mutation["file"]
        original = path.read_bytes()
        before = _sha(path)
        text = original.decode("utf-8")
        # 工程里既有 LF 也有 CRLF：锚点必须按目标文件的真实换行符归一化，
        # 否则多行锚点会在第一行末尾就失配（EVAL-061 首跑踩过这个坑）。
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
