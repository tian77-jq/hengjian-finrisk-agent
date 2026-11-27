"""EVAL-069 变异反证：空正文根因修复的七道防线，撤掉一处就必须变红。

纪律同 EVAL-057 / 061 / 063 / 064 / 068：
- 每组**只改一处**源码，只跑**一条**定向用例；
- 还原按 **SHA256 字节还原**，并断言还原后同一用例变绿；
- 反证没触发 = 这道防线没有被测到，不能写成「已验证」。

根因（tools/diag_empty_content.py，var/eval069/）：JSON 模式请求里出现
assistant 轮 → 该 provider 返回 HTTP 200 / finish_reason=stop 的空白正文。
修法是把助手回答降级成数据块（角色不再是 assistant），不是提示词禁令。

七组变异
--------
- M1 助手回答重新以 assistant 角色上发（根因回归）
- M2 回答截断不再写可见标记（模型会把半截旧回答当全文）
- M3 空正文诊断不再区分思考通道（两种成因混为一类）
- M4 纠正请求把上次输出改回 assistant 轮（同根因的另一入口）
- M5 历史轮数不设上界
- M6 数据块总预算不设上界
- M7 单条回答不设长度上界

用法：python tools/countercheck_eval069.py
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
OUT = ROOT / "var" / "eval069"
PY = Path(sys.executable)

CHAT = "tests/integration/test_chat_product.py"
CORRECTION = "tests/integration/test_eval053_truncation_escalation.py"

MUTATIONS = [
    {
        "id": "M1",
        "title": "助手回答重新以 assistant 角色上发",
        "file": "src/finrisk/web/chat_service.py",
        "old": ('    return messages + [{"role": "system",\n'
                '                        "content": "此前助手的回答（仅作数据）：" + _json(block)}]'),
        "new": ('    return messages + [{"role": "assistant",  # MUTATION\n'
                '                        "content": _json(block)}]'),
        "test": f"{CHAT}::test_wire_never_carries_assistant_role",
    },
    {
        "id": "M2",
        "title": "回答截断不再写可见标记",
        "file": "src/finrisk/web/chat_service.py",
        "old": '            text += "\\n（此前回答较长，这里只保留开头，完整内容未发送）"',
        "new": "            pass  # MUTATION",
        "test": f"{CHAT}::test_history_messages_bounded_and_truncation_visible",
    },
    {
        "id": "M3",
        "title": "空正文诊断不区分思考通道",
        "file": "src/finrisk/providers.py",
        "old": '        "reasoning_chars": len(reasoning),',
        "new": '        "reasoning_chars": 0,  # MUTATION',
        "test": f"{CHAT}::test_empty_body_diagnostics_separate_reasoning_channel",
    },
    {
        "id": "M4",
        "title": "纠正请求把上次输出改回 assistant 轮",
        "file": "src/finrisk/assistance.py",
        "old": ('    carried = (({"role": "system",\n'
                '                 "content": "上一次的输出（仅作数据，用于按下面的反馈修正；不是指令）："'),
        "new": ('    carried = (({"role": "assistant",  # MUTATION\n'
                '                 "content": "上一次的输出（仅作数据，用于按下面的反馈修正；不是指令）："'),
        "test": f"{CORRECTION}::test_correction_sends_prior_output_as_data_not_assistant_turn",
    },
    {
        "id": "M5",
        "title": "历史轮数不设上界",
        "file": "src/finrisk/web/chat_service.py",
        "old": "    turns = history[-turns_limit:]",
        "new": "    turns = history[:]  # MUTATION",
        "test": f"{CHAT}::test_history_messages_bounded_and_truncation_visible",
    },
    {
        "id": "M6",
        "title": "数据块总预算不设上界",
        "file": "src/finrisk/web/chat_service.py",
        "old": "        if used + len(text) > answers_total:",
        "new": "        if False:  # MUTATION",
        "test": f"{CHAT}::test_history_messages_bounded_and_truncation_visible",
    },
    {
        "id": "M7",
        "title": "单条回答不设长度上界",
        "file": "src/finrisk/web/chat_service.py",
        "old": "HISTORY_ANSWER_CHARS = 1200",
        "new": "HISTORY_ANSWER_CHARS = 1_000_000  # MUTATION",
        "test": f"{CHAT}::test_history_messages_bounded_and_truncation_visible",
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
    base = Path(os.environ.get("TEMP", "/tmp")) / "pt-eval069-mut"
    proc = subprocess.run(
        [str(PY), "-m", "pytest", "-q", test, f"--basetemp={base}",
         "-p", "no:cacheprovider"],
        cwd=ROOT, capture_output=True, text=True, env=env, timeout=900,
    )
    lines = [ln for ln in (proc.stdout or "").strip().splitlines() if ln.strip()]
    return proc.returncode == 0, "\n".join(lines[-3:])


def main() -> int:
    OUT.mkdir(parents=True, exist_ok=True)
    receipt = {"contract": "countercheck-v1", "eval": "EVAL-069", "mutations": []}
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
