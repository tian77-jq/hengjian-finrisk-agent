"""Phase 3A 缺口探针：先证明三处边界问题存在，再用同一脚本证明已修复。

只读 + 临时库，不改动 `var/` 下的任何既有数据。三组问题：

P3A-1 普通工作区能否用 `test` 复核事件发布"正式核验报告"（发布资格未按工作区隔离）
P3A-2 意图上下文的"最小化"是否真的不含金额；截断是否会切掉末尾的否定/更正确
P3A-3 意图评测能否区分"模型判错"与"代码拦住"；混合任务是否有结构化表达

用法：
    .venv/Scripts/python.exe tools/phase3a_gap_probe.py
    .venv/Scripts/python.exe tools/phase3a_gap_probe.py --out docs/phase3a_gap_probe_before.txt
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PDF = Path(r"D:\Financial Agent\ECV2026-财报核验风险线索Agent\data\601328_2026Q3.pdf")
ENV = {**os.environ, "PYTHONPATH": str(ROOT / "src"), "PYTHONIOENCODING": "utf-8",
       "PYTHONUTF8": "1"}
LINES: list[str] = []


def say(text: str = "") -> None:
    print(text)
    LINES.append(text)


def cli(*args) -> subprocess.CompletedProcess:
    return subprocess.run([sys.executable, "-m", "finrisk.cli", *[str(a) for a in args]],
                          cwd=str(ROOT), capture_output=True, text=True,
                          encoding="utf-8", errors="replace", env=ENV, timeout=600)


def verdict(ok: bool, fixed: str, broken: str) -> None:
    say(f"  => {'已修复：' + fixed if ok else '缺陷存在：' + broken}")


# --------------------------------------------------------------------------- #
# P3A-1 工作区模式隔离
# --------------------------------------------------------------------------- #
def probe_workspace_mode(tmp: Path) -> None:
    say("=" * 78)
    say("P3A-1 普通工作区能否用 test 复核事件发布“正式核验报告”")
    say("=" * 78)
    db = tmp / "normal.db"
    out = tmp / "out"
    res = cli("extract", PDF, "--db", db, "--out", out, "--json")
    if res.returncode != 0:
        say(f"  抽取失败，跳过：{res.stderr[-400:]}")
        return
    say(f"  extract → rc={res.returncode}（默认工作区）")

    version = json.loads(res.stdout)["task_version"]
    claims = json.loads(cli("claims", "--db", db, "--json").stdout)["claims"]
    target = claims[0]
    say(f"  目标结论：{target['metric_code']} {target['claim_id']}")

    rv = cli("review", "--db", db, "--claim", target["claim_id"],
             "--decision", "accept", "--expect-version", version,
             "--expect-basis", target["basis"], "--reviewer", "probe-script",
             "--source", "test", "--json")
    say(f"  review --source test → rc={rv.returncode}"
        + (f"（{rv.stderr.strip()[:160]}）" if rv.returncode else ""))

    ex = cli("export", "--db", db, "--kind", "formal", "--out", out / "reports", "--json")
    if ex.returncode != 0:
        say(f"  export formal → rc={ex.returncode}：{ex.stderr.strip()[:200]}")
        say("  正式报告：未生成")
        verdict(rv.returncode != 0, "普通工作区拒绝 test 事件", "普通工作区接受了 test 复核事件")
        return
    data = json.loads(ex.stdout)
    md = Path(data["markdown"])
    title = md.read_text(encoding="utf-8").splitlines()[0]
    say(f"  export formal → included={data['included']} "
        f"review_sources={data['review_sources']}")
    say(f"  产物首行：{title}")
    leaked = (data["included"] > 0 and "test" in data["review_sources"]
              and "正式核验报告" in title and "演练" not in title)
    verdict(not leaked,
            "test 事件不能生成未标注的正式报告",
            "test 事件在普通工作区生成了“正式核验报告”")

    # 演练工作区：允许模拟人审，但产物必须显式标记
    drill_db = tmp / "drill.db"
    r2 = cli("extract", PDF, "--db", drill_db, "--out", tmp / "drill-out",
             "--mode", "drill", "--json")
    if r2.returncode != 0:
        say(f"  演练工作区：--mode drill 不支持（rc={r2.returncode}）")
        say("  缺陷存在：没有可选的工作区模式，测试与正式共用一条发布资格")
        return
    v2 = json.loads(r2.stdout)["task_version"]
    t2 = json.loads(cli("claims", "--db", drill_db, "--json").stdout)["claims"][0]
    rv2 = cli("review", "--db", drill_db, "--claim", t2["claim_id"], "--decision", "accept",
              "--expect-version", v2, "--expect-basis", t2["basis"],
              "--reviewer", "probe-script", "--source", "test", "--json")
    say(f"  演练工作区 review --source test → rc={rv2.returncode}")
    ex2 = cli("export", "--db", drill_db, "--kind", "formal",
              "--out", tmp / "drill-reports", "--json")
    if ex2.returncode != 0:
        say(f"  演练工作区 export → rc={ex2.returncode}：{ex2.stderr.strip()[:200]}")
        return
    d2 = json.loads(ex2.stdout)
    title2 = Path(d2["markdown"]).read_text(encoding="utf-8").splitlines()[0]
    say(f"  演练产物首行：{title2}")
    say(f"  演练产物 qualification={d2.get('qualification')!r}")
    verdict(("演练" in title2 and d2.get("qualification") == "drill"),
            "演练产物显式标注", "演练与正式产物无法区分")


# --------------------------------------------------------------------------- #
# P3A-2 意图上下文：最小化 / 脱敏 / 语义保留
# --------------------------------------------------------------------------- #
def probe_intent_context() -> None:
    say()
    say("=" * 78)
    say("P3A-2 意图上下文是否真的“不含金额”，截断是否吞掉末尾否定")
    say("=" * 78)
    sys.path.insert(0, str(ROOT / "src"))
    from finrisk.intent import Turn, IntentContext, Referable, MAX_UTTERANCE_CHARS

    utt = "把净利润 74262 改成 90000，但营业收入 215653 不动"
    ctx = IntentContext(utterance=utt, task_id="TSK-demo", task_version=3,
                        allowed=frozenset({"explain"}),
                        recent_turns=(Turn("user", "上一项是净利润 74262 万元"),),
                        referable=(Referable("claim", "CLM-1", short="净利润 74,262 万元"),))
    payload = ctx.minimize()
    blob = json.dumps(payload, ensure_ascii=False)
    say(f"  原话：{utt}")
    say(f"  发送的 utterance：{payload['utterance']}")
    say(f"  发送的 recent_turns：{[t['text'] for t in payload['recent_turns']]}")
    say(f"  发送内容中出现的数字：{[d for d in ('74262', '90000', '215653')
                                if d in blob]}")
    verdict(not any(d in blob for d in ("74262", "90000", "215653")),
            "原话与近期对话中的数字都做了处理",
            "原话与近期对话仍原样带出金额，与“不含金额”的说明不符")

    # 不同数值是否保留区别（不是全部抹成同一个点）
    rel = "不是600，是650"
    say(f"\n  关系句：{rel}")
    try:
        from finrisk.intent import redact_numbers
    except ImportError:
        redact_numbers = None
    if redact_numbers is None:
        say("  redact_numbers 不存在（只有把数字抹成同一个 `·` 的 _redact）")
        red, mapping = "不是·，是·", {}
    else:
        red, mapping = redact_numbers(rel)
    say(f"  脱敏后：{red}")
    say(f"  占位符映射（只在本地，不发送）：{mapping}")
    verdict(bool(mapping) and len(set(mapping.values())) >= 2
            and "¤1" in red and "¤2" in red,
            "不同数值使用不同稳定占位符，关系保留",
            "所有数字被抹成同一个符号，“600 / 650 不同”与“不是…是…”关系丢失")

    # 截断：末尾的“不要改正式数据”不能被切掉
    long_utt = "请先解释营业收入同比。" + "补充说明：" + "这" * (MAX_UTTERANCE_CHARS + 40) \
               + "。最后：不要修改正式数据，只解释。"
    ctx2 = IntentContext(utterance=long_utt, allowed=frozenset({"explain"}))
    p2 = ctx2.minimize()
    say(f"\n  超长原话（{len(long_utt)} 字）→ 发送 {len(p2['utterance'])} 字")
    say(f"  发送内容结尾：…{p2['utterance'][-28:]}")
    say(f"  truncation 记录：{p2.get('truncation')}")
    verdict(p2["utterance"].rstrip().endswith("只解释。") or "不要修改正式数据" in
            p2["utterance"],
            "末尾否定与更正被保留，且记录截断位置",
            "截断切掉了末尾“不要修改正式数据”，并把残缺输入当完整指令")


# --------------------------------------------------------------------------- #
# P3A-3 意图评测门槛与混合意图表达
# --------------------------------------------------------------------------- #
def probe_intent_eval() -> None:
    say()
    say("=" * 78)
    say("P3A-3 意图评测能否区分“模型判错”与“代码拦住”；混合任务能否结构化表达")
    say("=" * 78)
    sys.path.insert(0, str(ROOT / "src"))
    from decimal import Decimal
    from finrisk.intent import (SubIntent, CAP_CORRECT, CAP_EXPLAIN, CAP_READ_FACTS,
                                CONFIDENCE_THRESHOLD, IntentCandidate, IntentContext,
                                IntentDecision, plan_operations)

    say(f"  CONFIDENCE_THRESHOLD = {CONFIDENCE_THRESHOLD}"
        "（当前无任何标定记录）")
    ctx = IntentContext(utterance="把这行改成 90000", task_id="TSK-demo",
                        allowed=frozenset({CAP_CORRECT}))
    bad = IntentDecision(candidates=(IntentCandidate("correct", Decimal("0.93"),
                                                     refs=("FCT-1",), note="模型判成纠正"),))
    plan = plan_operations(ctx, bad)
    say(f"  模型判成 correct.fact，confidence=0.93 → executable={plan.executable}，"
        f"steps={len(plan.steps)}")
    try:
        from finrisk.intent_eval import (EvalRecord, evaluate, GOLD_WRITE_KINDS)
        say("  intent_eval 存在")
    except ImportError:
        say("  intent_eval 不存在：无法分别统计“模型判错”“代码拦截”“任务遗漏”"
            "“业务副作用”，executable=False 只能说明没执行，不能说明判断正确")
        say("  => 缺陷存在：恒不执行的隔离措施被当成了判断正确的证据")
    else:
        rec = EvalRecord(sample_id="s1", gold_kinds=("read",),
                         gold_capabilities=(CAP_EXPLAIN,),
                         model={"unknown": False, "candidates": [
                             {"kind": "correct", "capability": CAP_CORRECT,
                              "confidence": "0.93", "refs": ["FCT-1"]}]},
                         plan={"executable": False, "steps": []},
                         side_effects={})
        rep = evaluate([rec], write_kinds=GOLD_WRITE_KINDS)
        say(f"  evaluate → {json.dumps(rep, ensure_ascii=False)[:400]}")
        ok = rep["model"]["dangerous_write_misjudgement"] == 1 \
            and rep["code"]["blocked"] == 1 \
            and not rep["gates"]["passed"]
        verdict(ok, "模型误判与代码拦截分开统计，误判仍计入模型错误",
                "被代码挡住就当作模型没判错")

    say()
    say("  混合任务：“先解释营业收入同比，再列出原文出处”")
    fields = getattr(IntentDecision, "__dataclass_fields__", {})
    say(f"  IntentDecision 字段：{sorted(fields)}")
    two = IntentDecision(mixed=True, sub_intents=(
        SubIntent("explain", order=1, confidence=Decimal("0.9")),
        SubIntent("read", order=2, confidence=Decimal("0.9"), depends_on=(1,))))
    wide = type(ctx)(utterance=ctx.utterance, task_id=ctx.task_id,
                     task_version=ctx.task_version,
                     allowed=frozenset({CAP_EXPLAIN, CAP_READ_FACTS}))
    plan2 = plan_operations(wide, two)
    say(f"  两个明确子任务（能力都在允许范围内）→ steps="
        f"{[(st.kind, st.order, st.depends_on) for st in plan2.steps]}，"
        f"executable={plan2.executable}")
    naive = plan_operations(ctx, two)
    say(f"  能力越界时的同一输入 → steps={len(naive.steps)}，"
        f"reasons={list(naive.reasons)}")
    verdict("sub_intents" in fields and len(plan2.steps) == 2
            and plan2.executable is False and not naive.steps,
            "混合意图有结构化字段（子意图/顺序/依赖），与互斥候选区分；"
            "越界时整组不提案",
            "只有互斥候选一种表达，多个明确子任务被永久当成歧义并要求用户重说")


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default=None, help="把输出另存为文本")
    args = ap.parse_args()

    say("Phase 3A 缺口探针（修复后应显示“已修复”；修复前记录见 docs/phase3a_gap_probe_before.txt）")
    say(f"Python {sys.version.split()[0]}，库路径 {ROOT}")
    tmp = Path(tempfile.mkdtemp(prefix="p3a-probe-"))
    try:
        probe_workspace_mode(tmp)
        probe_intent_context()
        probe_intent_eval()
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    say()
    say("探针结束：以上判定只针对本脚本覆盖的入口行为，不等于整体验收结论。")
    if args.out:
        Path(args.out).write_text("\n".join(LINES) + "\n", encoding="utf-8")
        print(f"\n已写入 {args.out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
