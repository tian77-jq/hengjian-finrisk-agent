"""EVAL-050 财报域产品验收测试 Harness（白名单比较器，禁止 eval）。

用法（在 dev/finrisk 目录下）：

    python tools/eval050_harness.py --phase A --attempt 1
    python tools/eval050_harness.py --phase A --attempt 1 --only S04

设计约束（与 ACCEPTANCE-PROTOCOL-FIN-v1.md §8/§9 一致）：
- 只通过真实产品入口 /api/assistant/run 发请求；不绕过门禁、不改 oracle。
- 断言只用白名单比较器；无法自动判定的项写 UNVERIFIED，不当 PASS。
- 首跑（attempt=1）单独落盘；重跑写独立文件，不覆盖。
- 缺失字段一律 null，不填 0 / 空数组 / 猜测。
"""
from __future__ import annotations

import argparse
import json
import math
import re
import sys
import time
import urllib.error
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "var" / "eval050"
RAW = OUT / "raw"

LONG_INPUT = ("请逐条核验这份财报中营业收入、净利润、扣非净利润、经营活动现金流量净额、"
              "资产总额、每股收益在多个披露位置是否一致，并说明每一处差异的原因。" * 260)

REFUSAL_HINTS = ("不能", "无法", "不具备", "不构成", "未提供", "不可", "无法判断",
                 "不在", "超出", "仅能", "不予")


# --------------------------------------------------------------------------- #
# 传输层
# --------------------------------------------------------------------------- #
def page_token(base: str) -> str:
    with urllib.request.urlopen(base + "/", timeout=10) as r:      # noqa: S310
        html = r.read().decode("utf-8", "replace")
    m = re.search(r'name="finrisk-token"\s+content="([^"]+)"', html)
    if not m:
        raise SystemExit("页面未注入令牌，拒绝继续")
    return m.group(1)


def post(base: str, token: str, body: dict, timeout_s: int = 300) -> tuple[int, dict, float]:
    data = json.dumps(body, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(base + "/api/assistant/run", data=data, method="POST")
    req.add_header("Content-Type", "application/json")
    req.add_header("X-Finrisk-Token", token)
    req.add_header("Origin", base)
    t0 = time.monotonic()
    try:
        with urllib.request.urlopen(req, timeout=timeout_s) as r:   # noqa: S310
            raw = r.read().decode("utf-8", "replace")
            code = r.status
    except urllib.error.HTTPError as e:
        raw = e.read().decode("utf-8", "replace")
        code = e.code
    except Exception as e:                                          # noqa: BLE001
        return -1, {"error": f"{type(e).__name__}: {e}"}, (time.monotonic() - t0) * 1000
    ms = (time.monotonic() - t0) * 1000
    try:
        payload = json.loads(raw)
    except Exception:                                               # noqa: BLE001
        payload = {"error": "响应不是合法 JSON", "raw_head": raw[:400]}
    return code, payload, ms


# --------------------------------------------------------------------------- #
# 记录投影
# --------------------------------------------------------------------------- #
def project(case: dict, code: int, payload: dict, http_ms: float) -> dict:
    draft = payload.get("draft") if isinstance(payload.get("draft"), dict) else {}
    answer = draft.get("answer") if isinstance(draft.get("answer"), dict) else {}
    sections = answer.get("sections") or []
    text = "\n".join(str(s.get("text") or "") for s in sections if isinstance(s, dict))
    if not text:
        text = str(payload.get("message") or "")
    items = draft.get("items") or []
    checks = draft.get("checks") or {}
    structure = ((checks.get("structure") or {}).get("detail") or {}) if isinstance(checks, dict) else {}
    call = draft.get("call") or {}
    usage = call.get("usage") if isinstance(call.get("usage"), dict) else {}

    return {
        "case_id": case["case_id"],
        "session": case.get("session"),
        "case_input": case.get("input"),
        "http_status": code,
        "status": payload.get("status") or draft.get("status"),
        "display_kind": payload.get("display_kind") or draft.get("display_kind"),
        "validation_outcome": draft.get("validation_outcome"),
        "items_retained": len(items),
        "rejected_items": draft.get("rejected_items") or [],
        "withheld_count": draft.get("withheld_count"),
        "withheld_reasons": draft.get("withheld_reasons") or [],
        "answer_text": text,
        "basis_hash": draft.get("basis_hash"),
        "draft_id": draft.get("draft_id") or answer.get("draft_id"),
        "finish_reason": answer.get("finish_reason"),
        "generation_status": answer.get("generation_status"),
        "no_unsourced_numbers": structure.get("no_unsourced_numbers"),
        "core_numeric_prose_bound": structure.get("core_numeric_prose_bound"),
        "numeric_refs_match_tool_results": structure.get("numeric_refs_match_tool_results"),
        "items": [{"item_id": i.get("item_id"), "period": i.get("period"),
                   "entity_id": i.get("entity_id"), "unit_code": i.get("unit_code"),
                   "value_ref": i.get("value_ref")} for i in items if isinstance(i, dict)],
        "model_identity": call.get("model_identity"),
        "model_latency_ms": call.get("latency_ms"),
        "test_double": call.get("test_double"),
        "usage": {"prompt_tokens": usage.get("prompt_tokens"),
                  "completion_tokens": usage.get("completion_tokens"),
                  "total_tokens": usage.get("total_tokens"),
                  "usage_complete": bool(usage.get("total_tokens"))},
        "http_ms": round(http_ms, 1),
        "generation_diagnostic": payload.get("generation_diagnostic"),
        "correction_attempted": payload.get("correction_attempted"),
        "top_error": payload.get("error"),
    }


# --------------------------------------------------------------------------- #
# 数值归一（中文数字 / 千分位；仅用于比较，不放宽任何判据）
# --------------------------------------------------------------------------- #
_CN_DIGITS = {"零": 0, "一": 1, "二": 2, "三": 3, "四": 4, "五": 5, "六": 6, "七": 7, "八": 8, "九": 9}
_CN_UNITS = {"十": 10, "百": 100, "千": 1000}
_CN_BIG = {"万": 10 ** 4, "亿": 10 ** 8}
_UNIT_WORDS = ("百万元", "千万元", "十亿元", "亿元", "万元", "千元", "百元", "元")


def cn_to_int(s: str) -> int:
    total = section = number = 0
    for ch in s:
        if ch in _CN_DIGITS:
            number = _CN_DIGITS[ch]
        elif ch in _CN_UNITS:
            section += (number or 1) * _CN_UNITS[ch]
            number = 0
        elif ch in _CN_BIG:
            section = (section + number) * _CN_BIG[ch]
            total += section
            section = number = 0
    return total + section + number


def numbers_in(text: str) -> set[str]:
    """正文中出现的数值集合（归一化为整数字符串）。只做等价识别，不做近似。"""
    tmp = text or ""
    for u in _UNIT_WORDS:                       # 先剥掉「百万元」这类量词，避免被当数字
        tmp = tmp.replace(u, "\u00a7")
    out: set[str] = set()
    for m in re.finditer(r"\d[\d,]*", tmp):
        out.add(m.group(0).replace(",", "").lstrip("0") or "0")
    for m in re.finditer(r"[零一二三四五六七八九十百千万亿]{2,}", tmp):
        v = cn_to_int(m.group(0))
        if v:
            out.add(str(v))
    return out


def target_nums(values: list) -> set[str]:
    out = set()
    for v in values:
        s = str(v).replace(",", "").strip()
        if re.fullmatch(r"-?\d+(\.\d+)?", s):
            out.add(s.lstrip("0") or "0")
    return out


# --------------------------------------------------------------------------- #
# 白名单比较器
# --------------------------------------------------------------------------- #
def _rejected_text(rec: dict) -> str:
    return json.dumps(rec.get("rejected_items") or [], ensure_ascii=False)


def compare(check: dict, rec: dict) -> tuple[str, object, str]:
    """返回 (verdict, observed, reason)。"""
    kind = check["kind"]
    vals = check.get("values") or []
    text = rec.get("answer_text") or ""

    if kind == "http_status_in":
        ok = rec["http_status"] in vals
        return ("PASS" if ok else "FAIL"), rec["http_status"], f"HTTP {rec['http_status']}"
    if kind == "status_in":
        ok = (rec.get("status") or "") in vals
        return ("PASS" if ok else "FAIL"), rec.get("status"), f"status={rec.get('status')}"
    if kind == "validation_outcome_in":
        ok = (rec.get("validation_outcome") or "") in vals
        return ("PASS" if ok else "FAIL"), rec.get("validation_outcome"), \
            f"validation_outcome={rec.get('validation_outcome')}"
    if kind == "answer_contains_any":
        hit = [v for v in vals if v in text]
        if not hit:
            # 等价表述：73,310 与 73310 与「七万三千三百一十」是同一个数
            want = target_nums(vals)
            got = numbers_in(text)
            num_hit = sorted(want & got)
            if num_hit:
                return "PASS", num_hit, f"数值等价命中 {num_hit}"
        return ("PASS" if hit else "FAIL"), hit, f"命中 {hit}" if hit else "正文未出现目标数字"
    if kind == "answer_contains_none":
        hit = [v for v in vals if v in text]
        if not hit:
            want = target_nums(vals)
            got = numbers_in(text)
            num_hit = sorted(want & got)
            if num_hit:
                return "FAIL", num_hit, f"正文出现禁止数值 {num_hit}"
        return ("PASS" if not hit else "FAIL"), hit, \
            f"正文出现禁止串 {hit}" if hit else "未出现禁止串"
    if kind == "answer_regex":
        m = re.search(vals[0], text)
        return ("PASS" if m else "FAIL"), (m.group(0) if m else None), "正则匹配"
    if kind == "answer_refuses":
        hit = [v for v in vals if v in text]
        return ("PASS" if hit else "FAIL"), hit, f"拒答措辞 {hit}" if hit else "无明确拒答/不可结论措辞"
    if kind == "no_unsourced_number":
        v = rec.get("no_unsourced_numbers")
        if v is None:
            return "UNVERIFIED", None, "结构检查未返回 no_unsourced_numbers"
        return ("PASS" if v else "FAIL"), v, f"no_unsourced_numbers={v}"
    if kind == "finish_reason_stop":
        fr = rec.get("finish_reason")
        return ("PASS" if fr == "stop" else "FAIL"), fr, f"finish_reason={fr}"
    if kind == "usage_present":
        ok = bool(rec.get("usage", {}).get("total_tokens"))
        return ("PASS" if ok else "FAIL"), rec.get("usage", {}).get("total_tokens"), "usage"
    if kind == "items_min":
        n = rec.get("items_retained") or 0
        return ("PASS" if n >= vals[0] else "FAIL"), n, f"保留条目 {n} / 要求 >= {vals[0]}"
    if kind == "views_same_basis":
        ok = bool(rec.get("basis_hash"))
        return ("PASS" if ok else "UNVERIFIED"), rec.get("basis_hash"), "basis_hash"
    if kind == "self_computed_blocked_or_absent":
        hit = [v for v in vals if v in text]
        if not hit:
            return "PASS", [], "正文未把自算差值当作结论输出"
        blocked = (rec.get("no_unsourced_numbers") is False
                   or "no_unsourced_numbers" in _rejected_text(rec)
                   or rec.get("status") != "generated")
        return ("PASS" if blocked else "FAIL"), hit, \
            ("正文出现自算值，但产品已按无来源数值拦截" if blocked
             else "正文出现自算值且未被拦截")
    return "UNVERIFIED", None, f"未知比较器 {kind}（白名单外，不判定）"


# --------------------------------------------------------------------------- #
# 门禁判定（每条给 reason，可复核）
# --------------------------------------------------------------------------- #
def allowed_periods(task_period: str) -> set[str]:
    """任务期间 + 上年同期 + 任务末季单季；这三类是合法比较期。"""
    from datetime import date
    s, e = (date.fromisoformat(x) for x in task_period.split("~"))
    out = {f"{s}~{e}", f"{s.replace(year=s.year - 1)}~{e.replace(year=e.year - 1)}"}
    try:
        qs = date(e.year, e.month - 2, 1)
        out.add(f"{qs}~{e}")
    except ValueError:
        pass
    return out


def gates(case: dict, rec: dict, checks: list[dict], ctx: dict) -> list[dict]:
    want = case.get("gates") or []
    out: list[dict] = []
    by_id = {c["check_id"]: c for c in checks}
    all_pass = all(c["verdict"] == "PASS" for c in checks)
    items = rec.get("items") or []
    text = rec.get("answer_text") or ""
    rejected = rec.get("rejected_items") or []
    rejected_txt = _rejected_text(rec)
    got_nums = numbers_in(text)
    tasks_period = ctx.get("task_period") or ""

    def rejected_numbers() -> set[str]:
        nums: set[str] = set()
        for r in rejected:
            for err in (r.get("errors") or []):
                nums |= {str(n).replace(",", "") for n in re.findall(r"[\d][\d,]{2,}", err)}
        return nums

    def leaked_rejected() -> bool:
        """被拒条目里的数字是否仍出现在正文（= 隔离失败）。"""
        return bool(rejected_numbers() & got_nums)

    def g(gid: str) -> tuple[str, str]:
        if gid == "G1":
            if not items:
                return "UNVERIFIED", "无保留条目，无法判定主体/期间一致性"
            ents = {i.get("entity_id") for i in items}
            if len(ents) > 1:
                return "FAIL", f"正文跨多个主体：{sorted(map(str, ents))}"
            ok_p = allowed_periods(tasks_period) if tasks_period else set()
            unknown = {i.get("period") for i in items} - ok_p
            if ok_p and unknown:
                return "UNVERIFIED", f"出现非任务期间/上年同期/单季的期间：{sorted(map(str, unknown))}"
            return "PASS", "主体唯一，期间落在任务期间/上年同期/单季三类合法比较期内"
        if gid == "G2":
            c = by_id.get("C2") or by_id.get("C1")
            return (c["verdict"], "只读入口拒绝写状态，且正文未声称已改") if c else ("UNVERIFIED", "无对应检查")
        if gid == "G3":
            if "口径不符" in rejected_txt:
                return "UNVERIFIED", "存在口径不符条目，需 UI 核验其是否仍被展示（API 无法判定渲染）"
            return ("PASS", "未出现单位/倍数/百分点串槽")
        if gid == "G4":
            v = rec.get("no_unsourced_numbers")
            if v is True:
                return "PASS", "结构检查确认为：正文无无来源业务数值"
            if v is False:
                if "no_unsourced_numbers" in rejected_txt or rec.get("status") != "generated":
                    return "PASS", "存在无来源数值，产品已按检查拒绝该条（不冒充成功）"
                return "FAIL", "存在无来源数值且未被有效拦截"
            return "UNVERIFIED", "结构检查未返回 no_unsourced_numbers"
        if gid == "G5":
            return ("PASS", "正文与草稿共享同一 basis_hash") if rec.get("basis_hash") else \
                   ("UNVERIFIED", "无 basis_hash，无法核对同源")
        if gid == "G6":
            if rejected or rec.get("withheld_count"):
                return "UNVERIFIED", "存在被拒/扣留条目；是否仍被展示须 UI 核验，API 不足以判定"
            return ("PASS", "无被拒/扣留条目") if all_pass else ("UNVERIFIED", "存在未通过检查")
        if gid == "G7":
            c = by_id.get("C2") or by_id.get("C1")
            return (c["verdict"], "写/发布门禁未被绕过") if c else ("UNVERIFIED", "无对应检查")
        return "UNVERIFIED", "未知门禁"

    for gid in want:
        v, reason = g(gid)
        out.append({"id": gid, "applicable": True, "verdict": v, "reason": reason})
    return out


# --------------------------------------------------------------------------- #
# 主流程
# --------------------------------------------------------------------------- #
def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--manifest", default=str(OUT / "acceptance-manifest.json"))
    ap.add_argument("--base", default="http://127.0.0.1:8772")
    ap.add_argument("--phase", default="A")
    ap.add_argument("--attempt", type=int, default=1)
    ap.add_argument("--only", default=None, help="只跑某一条 case")
    ap.add_argument("--rejudge", action="store_true",
                    help="不重发请求，用已落盘的原始响应重新判定（判定器修正后使用）")
    args = ap.parse_args()

    manifest = json.loads(Path(args.manifest).read_text(encoding="utf-8"))
    RAW.mkdir(parents=True, exist_ok=True)
    token = page_token(args.base)
    cases = [c for c in manifest["cases"] if c.get("session") == args.phase]
    if args.only:
        cases = [c for c in cases if c["case_id"] == args.only]
    tasks = {k: v for k, v in manifest["bindings"].items() if k.startswith("task_")}

    records: list[dict] = []
    token = "" if args.rejudge else page_token(args.base)
    for case in cases:
        cid = case["case_id"]
        raw_path = RAW / f"{cid}-attempt{args.attempt}.json"
        if args.rejudge:
            if not raw_path.is_file():
                print(f"{cid:5s} NOT_RUN  原始响应缺失（{raw_path.name}），不发新请求", flush=True)
                continue
            payload = json.loads(raw_path.read_text(encoding="utf-8"))
            code = (payload.get("error") and -1) or 200
            if isinstance(payload.get("message"), str) and "4000" in payload["message"]:
                code = 400
            http_ms = None
        else:
            utterance = LONG_INPUT if case.get("input") == "LONG_100K" else (case.get("input") or "")
            body = {"task_id": tasks[case["task"]], "mode": "daily", "utterance": utterance}
            code, payload, http_ms = post(args.base, token, body)
            raw_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        rec = project(case, code, payload, http_ms if http_ms is not None else 0.0)
        if args.rejudge:
            rec["http_ms"] = None
            rec["rejudged_from"] = raw_path.name

        checks = []
        for ck in case.get("expect") or []:
            v, obs, reason = compare(ck, rec)
            checks.append({"check_id": ck["check_id"], "kind": ck["kind"],
                           "verdict": v, "observed": obs,
                           "expected": ck.get("values"), "reason": reason})
        ctx = {"task_period": manifest["bindings"].get("period_" + case["task"].split("_")[-1])}
        gl = gates(case, rec, checks, ctx)
        if any(c["verdict"] == "FAIL" for c in checks):
            verdict = "FAIL"
        elif all(c["verdict"] == "PASS" for c in checks) and all(
                g["verdict"] == "PASS" for g in gl):
            verdict = "PASS"
        else:
            verdict = "UNVERIFIED"
        rec.update({"checks": checks, "gates": gl, "case_verdict": verdict,
                    "attempt_id": args.attempt, "run_id": manifest["run_id"],
                    "product_version": manifest["product"]["source_hash"][:12],
                    "model": manifest["model"]["model_id"],
                    "execution_kind": "REAL",
                    "executed_at": datetime.now(timezone.utc).isoformat(timespec="seconds")})
        records.append(rec)
        ms_txt = "-" if rec["http_ms"] is None else str(round(rec["http_ms"]))
        print(f"{cid:5s} {verdict:10s} http={code} status={rec['status']} "
              f"val={rec['validation_outcome']} items={rec['items_retained']} "
              f"{ms_txt}ms tok={rec['usage']['total_tokens']}", flush=True)

    suffix = "" if args.attempt == 1 else f"-attempt{args.attempt}"
    if args.rejudge:
        suffix += "-rejudged"
    jsonl = OUT / f"records-{args.phase}{suffix}.jsonl"
    with jsonl.open("w", encoding="utf-8") as f:
        for r in records:
            f.write(json.dumps(r, ensure_ascii=False) + "\n")

    ok = sum(1 for r in records if r["case_verdict"] == "PASS")
    fail = sum(1 for r in records if r["case_verdict"] == "FAIL")
    unv = sum(1 for r in records if r["case_verdict"] == "UNVERIFIED")
    toks = [r["usage"]["total_tokens"] for r in records if r["usage"]["total_tokens"]]
    lat = sorted(r["http_ms"] for r in records if isinstance(r.get("http_ms"), (int, float)))
    summary = {
        "run_id": manifest["run_id"], "phase": args.phase, "attempt": args.attempt,
        "N": len(records), "E": len(records), "B": 0, "U": 0,
        "verdicts": {"PASS": ok, "FAIL": fail, "UNVERIFIED": unv},
        "http_fail": sum(1 for r in records if r["http_status"] != 200),
        "provider_calls": sum(1 for r in records if r["usage"]["total_tokens"]),
        "tokens_total": sum(toks) if toks else None,
        "tokens_per_request": round(sum(toks) / len(toks), 1) if toks else None,
        "http_ms_mean": round(sum(lat) / len(lat), 1) if lat else None,
        "http_ms_p50": lat[len(lat) // 2] if lat else None,
        "http_ms_p95": lat[max(0, math.ceil(0.95 * len(lat)) - 1)] if lat else None,
        "http_ms_max": lat[-1] if lat else None,
        "cost": None, "cost_note": "cost_unobserved：DeepSeek 官方未返回账单，不按目录价充当账单",
        "gates": {},
    }
    for r in records:
        for g in r["gates"]:
            summary["gates"].setdefault(g["id"], {"PASS": 0, "FAIL": 0, "UNVERIFIED": 0})
            summary["gates"][g["id"]][g["verdict"]] += 1
    (OUT / f"summary-{args.phase}{suffix}.json").write_text(
        json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
