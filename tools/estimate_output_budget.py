"""历史输入核身与短输出示例的离线体积分析，不调用模型。

依据链（可复证）：
1. 用真实 payload 重建两条消息，与回执 message_digests 逐字节比对，证明重建的
   就是实际发送的那份（不是另编的样本）。
2. 输入字符/prompt_tokens比只描述该输入，并非输出分词器。
3. 输出只做示例性粗估，不证明实际生成长度、语义质量或1200足够。
"""
from __future__ import annotations

import argparse
from contextlib import closing
import hashlib
import json
import sqlite3
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from finrisk import actions, explain                      # noqa: E402
from finrisk import scope as scope_mod                    # noqa: E402
from finrisk.explainprompt import build_messages, validate_output  # noqa: E402
from finrisk.service import Workspace                     # noqa: E402

CASES = {
    "3facts": ("FCT-b77afb77a4970d41", "FCT-cd125eef1f4de01f",
               "FCT-197e61fcbe3fbe85"),
    "1fact": ("FCT-b77afb77a4970d41",),
}
# 回执里同一 task 的实测 usage（phase4j j4 三份真实调用）
MEASURED = {"3facts": 7721, "1fact": 5434}
EXPECTED_DIGEST = {
    "3facts": ("9512b0c0b476a2114a798edefdcc75c2b8b5c022b3ca994d8c9218c11dacee8d",
               "045e8c4c5768e4347425517694362fa8c0f39ab24be8d0238c1f4ff68c938d8e"),
    "1fact": ("9512b0c0b476a2114a798edefdcc75c2b8b5c022b3ca994d8c9218c11dacee8d",
              "51438cb09a0c468d967b2f141abbe2e2b4944328580cd61e63853041c52b1087"),
}


def rebuild(ws, task_id, refs):
    reg = actions.referable_registry(ws, task_id)
    live = {r.ref_id: {"kind": r.kind, "revision_no": r.revision_no,
                       "short": r.short} for r in reg}
    sc = scope_mod.explicit_scope(
        task_id=task_id, task_version=ws.store.tasks.version(task_id),
        refs=reg, requested=refs, live_refs=live, kind="refs")
    return explain.build_explanation_input(ws, task_id, (), (), sc)


def sample_report(sample, ctx, ratio):
    """Check the contract, without claiming exact token demand or live quality."""
    text = json.dumps(sample, ensure_ascii=False, indent=2)
    checked = validate_output(text, ctx)
    return {
        "contract_valid": checked.ok,
        "validation_errors": list(checked.errors),
        "semantic_support": "unverified",
        "sample_kind": "synthetic_short_example",
        "pretty_chars": len(text),
        "illustrative_tokens_from_input_ratio": len(text) / ratio if ratio else None,
        "exact_output_tokens": None,
        "supports_output_budget_conclusion": False,
    }


def analyze(ws, TASK, *, current_samples=False) -> int:
    ratios = {}
    print("== 步骤1：历史输入核身（不是输出token标定） ==")
    for name, refs in CASES.items():
        inp = rebuild(ws, TASK, refs)
        msgs = build_messages(inp.payload)
        got = tuple(hashlib.sha256(m["content"].encode("utf-8")).hexdigest()
                    for m in msgs)
        ok = got == EXPECTED_DIGEST[name]
        chars = sum(len(m["content"]) for m in msgs)
        ratio = chars / MEASURED[name]
        ratios[name] = ratio
        if not ok:
            print(f"  {name}: 摘要一致=False  当前字符={chars}；不计算历史用量比值。")
            if not current_samples:
                return 2
        else:
            print(f"  {name}: 摘要一致=True  字符={chars}  实测 prompt_tokens="
                  f"{MEASURED[name]}  比值={ratio:.3f} 字符/token")
    if current_samples:
        for name, refs in CASES.items():
            inp = rebuild(ws, TASK, refs)
            fact = inp.payload["facts"][0]
            fid = fact["fact_id"]
            bound = inp.ctx.fact_scopes[fid]
            item = {"item_id": "i", "phenomenon": "核对披露值", "kind": "disclosure_fact",
                    "fact_refs": [fid], "calc_refs": [],
                    "evidence_refs": [fact["evidence_id"]], "candidate_refs": [],
                    "support_extent": "仅限所引事实", "possible_causes": [], "hypotheses": [],
                    "insufficient": [], "cannot_conclude": [], "entity_id": bound["entity_id"],
                    "period": bound["period"], "unit_code": bound["unit_code"], "value_ref": None}
            sample = {"schema_version": "n5-explain-schema-v1", "task_id": TASK,
                      "explanation_items": [item], "global_gaps": [],
                      "global_cannot_conclude": []}
            compact = json.dumps(sample, ensure_ascii=False, separators=(",", ":"))
            report = sample_report(sample, inp.ctx, None)
            print(json.dumps({"scope": name, "output_items": 1,
                              "compact_chars": len(compact),
                              "compact_utf8_bytes": len(compact.encode("utf-8")),
                              **report}, ensure_ascii=False))
            if not report["contract_valid"]:
                return 2
        return 0
    lo, hi = min(ratios.values()), max(ratios.values())
    mid = sum(ratios.values()) / len(ratios)
    print(f"  输入观测区间：{lo:.3f}–{hi:.3f} 字符/token，均值 {mid:.3f}")

    print("\n== 步骤2：短输出示例体积；契约通过不等于语义支持 ==")
    inp = rebuild(ws, TASK, CASES["1fact"])
    ctx = inp.ctx
    fact = inp.payload["facts"][0]
    fid, eid = fact["fact_id"], fact["evidence_id"]
    scoped = ctx.fact_scopes[fid]
    ent, per, unit = scoped["entity_id"], scoped["period"], scoped["unit_code"]

    def item(iid, phenomenon, extent, causes, hyp, insuf, cannot, refs_f,
             refs_c, refs_e, vr):
        return {
            "item_id": iid, "phenomenon": phenomenon, "kind": "disclosure_fact",
            "fact_refs": refs_f, "calc_refs": refs_c, "evidence_refs": refs_e,
            "candidate_refs": [], "support_extent": extent,
            "possible_causes": causes, "hypotheses": hyp,
            "insufficient": insuf, "cannot_conclude": cannot,
            "entity_id": ent, "period": per, "unit_code": unit, "value_ref": vr,
        }

    minimal = {
        "schema_version": "n5-explain-schema-v1", "task_id": TASK,
        "explanation_items": [item(
            "IT-1", "仅列示所引事实的核验范围。", "仅覆盖所引事实口径。", [], [], [], [],
            [fid], [], [eid], None)],
        "global_gaps": [], "global_cannot_conclude": [],
    }
    typical_one = {
        "schema_version": "n5-explain-schema-v1", "task_id": TASK,
        "explanation_items": [{
            "item_id": "IT-1",
            "phenomenon": "本条仅说明当前所引事实的核验范围，不补充业务数值。",
            "kind": "disclosure_fact",
            "fact_refs": [fid],
            "calc_refs": [],
            "evidence_refs": [eid],
            "candidate_refs": [],
            "support_extent": "仅覆盖所引事实的主体、期间、单位及定位信息。",
            "possible_causes": [], "hypotheses": [],
            "insufficient": ["示例未包含核验经营成因所需的补充材料。"],
            "cannot_conclude": ["本条不构成经营成因或趋势判断。"],
            "entity_id": ent, "period": per, "unit_code": unit,
            "value_ref": None,
        }],
        "global_gaps": ["未提供分部与分季度数据。"],
        "global_cannot_conclude": ["不对全年经营结果作预测。"],
    }
    typical_three = json.loads(json.dumps(typical_one))
    proto = typical_one["explanation_items"][0]
    for i in (2, 3):
        it = json.loads(json.dumps(proto))
        it["item_id"] = f"IT-{i}"
        typical_three["explanation_items"].append(it)

    for name, sample in (("短示例（1 条目）", minimal),
                         ("短示例（1 条目含边界）", typical_one),
                         ("短示例（3 条目重复结构）", typical_three)):
        report = sample_report(sample, ctx, mid)
        print(json.dumps({"name": name, **report}, ensure_ascii=False))
        if not report["contract_valid"]:
            return 2
        body = json.dumps(sample, ensure_ascii=False, separators=(",", ":"))
        pretty = json.dumps(sample, ensure_ascii=False, indent=2)
        for label, text in (("紧凑", body), ("缩进2", pretty)):
            print(f"  {name:<16}{label:<6} 字符={len(text):<6}"
                  f"输入比值粗估 token={len(text) / mid:7.0f} "
                  f"（区间 {len(text) / hi:.0f}–{len(text) / lo:.0f}）")
    print("结论边界：没有输出分词计数或截断正文，不能断言1200足够，也不能断言契约必然过大。")
    return 0


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("db", type=Path)
    parser.add_argument("task")
    parser.add_argument("--current-samples", action="store_true",
                        help="示例仅经当前校验器核对，不将历史用量当作输出计数")
    args = parser.parse_args(argv)
    if not args.db.is_file():
        parser.error("历史数据库不存在，不创建新业务库")
    with tempfile.TemporaryDirectory(prefix="finrisk-output-size-") as tmp:
        copied = Path(tmp) / "sample.db"
        with closing(sqlite3.connect(args.db.resolve().as_uri() + "?mode=ro", uri=True)) as src:
            with closing(sqlite3.connect(copied)) as dst:
                src.backup(dst)
        with Workspace(copied) as ws:
            if args.current_samples:
                return analyze(ws, args.task, current_samples=True)
            return analyze(ws, args.task)


if __name__ == "__main__":
    raise SystemExit(main())
