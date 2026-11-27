"""EVAL-071 变异反证：路由、图、轨迹、幂等、输出上限、风格六道防线。

纪律同 EVAL-057 / 061 / 063 / 064 / 068 / 069：
- 每组**只改一处**源码，只跑**一条**定向用例；
- 还原按 **SHA256 字节还原**，并断言还原后同一用例变绿；
- 反证没触发 = 这道防线没有被测到，不能写成「已验证」。

六组变异
--------
- M1 路由忽略模型的结构化工具选择（退回只看意图模型/沿用线）
- M2 用户显式 @ 专家不再优先
- M3 工作流退回单节点（路由节点消失）
- M4 调用轨迹不再进 presentation（用户看不到工具做过什么）
- M5 工具结果缓存永远不命中（幂等失效）
- M6 输出上限 0 时仍发送 max_tokens（「不设限」名不副实）
- M7 回答风格不再注入请求

用法：python tools/countercheck_eval071.py
退出码：0 = 七组全部符合预期；1 = 有任一组不符合。
"""
from __future__ import annotations

import hashlib
import json
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "var" / "eval071"
PY = Path(sys.executable)

ROUTER = "tests/unit/test_chat_router.py"
BUDGET = "tests/unit/test_output_budget.py"
GRAPH = "tests/integration/test_chat_workflow_graph.py"

MUTATIONS = [
    {
        "id": "M1",
        "title": "路由忽略模型的结构化工具选择",
        "file": "src/finrisk/web/chat_router.py",
        "old": ("    elif plan_node is not None:\n"
                '        node, source = plan_node, "model_plan"'),
        "new": ("    elif False and plan_node is not None:  # MUTATION\n"
                '        node, source = plan_node, "model_plan"'),
        "test": f"{ROUTER}::test_model_tool_choice_decides_node_and_records_disagreement",
    },
    {
        "id": "M2",
        "title": "用户显式 @ 专家不再优先",
        "file": "src/finrisk/web/chat_router.py",
        "old": "    if explicit in PRODUCT_NODES:",
        "new": "    if False and explicit in PRODUCT_NODES:  # MUTATION",
        # P1 路由门禁覆盖后，该用例改名为「显式专家与工具冲突需澄清」：
        # 仍断言显式专家优先（node/source），断言强度不降。
        "test": f"{ROUTER}::test_explicit_expert_choice_conflict_requires_clarification",
    },
    {
        "id": "M3",
        "title": "工作流退回单节点（路由节点消失）",
        "file": "src/finrisk/web/chat_workflow.py",
        "old": ('    graph = Workflow("wf." + node, name, line, ROUTE_NODE,\n'
                "                     (Node(ROUTE_NODE), Node(node, needs=(ROUTE_NODE,))))"),
        "new": ('    graph = Workflow("wf." + node, name, line, node,  # MUTATION\n'
                "                     (Node(node),))"),
        "test": f"{GRAPH}::test_receipt_shows_route_node_then_business_node",
    },
    {
        "id": "M4",
        "title": "调用轨迹不再进 presentation",
        "file": "src/finrisk/web/chat_service.py",
        "old": '            presentation["activity"] = activity',
        "new": '            presentation["activity"] = []  # MUTATION',
        "test": f"{GRAPH}::test_tool_trace_is_code_generated_and_visible_to_customer",
    },
    {
        "id": "M5",
        "title": "工具结果缓存永远不命中（幂等失效）",
        "file": "src/finrisk/web/chat_service.py",
        "old": '        return value if isinstance(value, dict) and "tools" in value else None',
        "new": "        return None  # MUTATION",
        "test": f"{GRAPH}::test_executed_tool_result_is_reused_for_the_same_request",
    },
    {
        "id": "M6",
        "title": "输出上限 0 时仍发送 max_tokens",
        "file": "src/finrisk/providers.py",
        "old": ("        # 0 = 不由本地限制：不发送 max_tokens（见 ModelConfig.max_output_tokens）。\n"
                "        if req.max_output_tokens > 0:"),
        "new": ("        # MUTATION\n"
                "        if True:"),
        "test": f"{BUDGET}::test_wire_body_omits_max_tokens_when_unlimited",
    },
    {
        "id": "M7",
        "title": "回答风格不再注入请求",
        "file": "src/finrisk/web/chat_service.py",
        "old": '                    {"role": "system", "content": self._style_hint()},',
        "new": '                    {"role": "system", "content": ""},  # MUTATION',
        "test": f"{GRAPH}::test_answer_style_is_injected_into_the_request",
    },
]


def _sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _run(test: str) -> tuple[bool, str]:
    proc = subprocess.run(
        [str(PY), "-m", "pytest", "-p", "no:cacheprovider", "-q", test],
        cwd=str(ROOT), capture_output=True, text=True, encoding="utf-8",
        errors="replace", timeout=600,
        env={**__import__("os").environ, "PYTHONIOENCODING": "utf-8"})
    lines = [ln for ln in (proc.stdout or "").strip().splitlines() if ln.strip()]
    return proc.returncode == 0, "\n".join(lines[-3:])


def main() -> int:
    OUT.mkdir(parents=True, exist_ok=True)
    receipt = {"contract": "countercheck-v1", "eval": "EVAL-071", "mutations": []}
    ok_all = True
    for mutation in MUTATIONS:
        path = ROOT / mutation["file"]
        original = path.read_bytes()
        before = _sha(path)
        text = original.decode("utf-8")
        newline = "\r\n" if "\r\n" in text else "\n"
        old = mutation["old"].replace("\n", newline)
        new = mutation["new"].replace("\n", newline)
        if old not in text:
            ok_all = False
            receipt["mutations"].append({"id": mutation["id"], "title": mutation["title"],
                                         "file": mutation["file"], "status": "ANCHOR_MISSED"})
            print(f"{mutation['id']} ANCHOR_MISSED {mutation['title']}")
            continue
        path.write_bytes(text.replace(old, new, 1).encode("utf-8"))
        mutated_sha = _sha(path)
        try:
            red, red_tail = _run(mutation["test"])
        finally:
            path.write_bytes(original)
        restored = _sha(path)
        green, green_tail = _run(mutation["test"])
        passed = (not red) and green and restored == before
        ok_all = ok_all and passed
        record = {
            "id": mutation["id"], "title": mutation["title"], "file": mutation["file"],
            "sha_before": before, "sha_mutated": mutated_sha, "sha_restored": restored,
            "bytes_restored": restored == before, "test": mutation["test"],
            "mutated_test_failed": not red, "restored_test_passed": green,
            "mutated_tail": red_tail, "restored_tail": green_tail,
            "status": "OK" if passed else "UNEXPECTED",
        }
        receipt["mutations"].append(record)
        print(f"{record['id']:4s} {record['status']:10s} {record['title']}")

    receipt["all_ok"] = ok_all
    receipt["bytes_restored_all"] = all(item.get("bytes_restored")
                                       for item in receipt["mutations"])
    (OUT / "countercheck.json").write_text(
        json.dumps(receipt, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    print(f"all_ok={ok_all} bytes_restored_all={receipt['bytes_restored_all']}")
    return 0 if ok_all else 1


if __name__ == "__main__":
    raise SystemExit(main())
