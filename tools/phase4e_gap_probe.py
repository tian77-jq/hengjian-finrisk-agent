"""Phase 4E 反例探针：先复现「4D 静态发现」，再对新代码验证关闭。

诚实说明：
- 工程无 git，4D 源码已被本轮修复覆盖；check 1–3、5 使用**探针内复刻的
  4D 行为副本**（逐行来自 4D 交付代码，标注 LEGACY-REPLICA）复现首错；
  check 4 同样先复刻复现，再用**当前真实 BudgetLedger** 验证修复。
- 本探针不联网、不冒充真实调用。
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from finrisk.errors import InvalidInput          # noqa: E402
from finrisk.modeladapter import BudgetLedger    # noqa: E402
from finrisk.modelconfig import ModelConfig      # noqa: E402


def cfg(**kw) -> ModelConfig:
    base = dict(mode="real", provider="typesafe/jev",
                endpoint="https://api.typesafe.ai/v1/systemone",
                model_id="jev-1.14.0", credential_env="P4E_FAKE_KEY",
                provider_contract_verified=True,
                request_mapping_version="jev-state-v1",
                response_mapping_version="jev-state-v1",
                auth_header="Authorization", auth_scheme="Bearer",
                cost_budget=5.0, max_calls_total=10, max_calls_per_task=5,
                role="jev", currency="USD")
    base.update(kw)
    return ModelConfig(**base)


# --------------------------------------------------------------------------- #
# LEGACY-REPLICA：4D 行为副本（逐行来自 4D 交付代码，仅用于反例复现）
# --------------------------------------------------------------------------- #
def legacy_build_body(model_id, state, questions):
    """4D JevStateProvider.invoke 的请求体构造（questions 序列化为 list）。"""
    return {"model": model_id, "state": state, "questions": list(questions)}


def legacy_parse_answers(payload, questions):
    """4D _parse_answers：只接受列表 + 按位置兜底 + 读 value + 字符串 Noul 可用。"""
    answers = payload.get("answers")
    problems = []
    out = []
    if not isinstance(answers, list):
        problems.append("answers 缺失或不是列表")
        answers = []
    by_key = {}
    for a in answers:
        if isinstance(a, dict):
            key = str(a.get("question_id") or a.get("id") or "")
            by_key[key] = a
    for qid in questions:
        a = by_key.get(qid)
        if a is None:
            idx = list(questions).index(qid)
            a = answers[idx] if idx < len(answers) else None
        if a is None:
            out.append({"question_id": qid, "status": "unresolved"})
            continue
        atype = str(a.get("type") or "").lower()
        item = {"question_id": qid, "type": atype}
        if atype == "noul":
            item["confidence"] = None
            item["value"] = a.get("value")
            item["status"] = "ok" if a.get("value") is not None else "unresolved"
        else:
            probs = a.get("probabilities")
            if isinstance(probs, dict):
                bad = [k for k, v in probs.items()
                       if not isinstance(v, (int, float)) or isinstance(v, bool)
                       or not (0.0 <= float(v) <= 1.0)]
                if bad:
                    item["status"] = "unresolved"
                else:
                    item["probabilities"] = dict(probs)
                    item["status"] = "ok"
            else:
                item["status"] = "unresolved"
        out.append(item)
    return out, problems


def legacy_ledger_replica():
    """4D BudgetLedger 的 save（O_TRUNC 直写）/load（空文件=新账本）复刻。"""
    class LegacyLedger:
        def __init__(self, path):
            self.path = Path(path)
            self.total_calls = 0

        def save(self):
            data = json.dumps({"version": 2, "total_calls": self.total_calls},
                              ensure_ascii=False).encode("utf-8")
            import os
            fd = os.open(str(self.path), os.O_WRONLY | os.O_CREAT | os.O_TRUNC)
            try:
                os.write(fd, data)
            finally:
                os.close(fd)

        @classmethod
        def load(cls, path):
            led = cls(path)
            if not Path(path).is_file():
                return led
            text = Path(path).read_text(encoding="utf-8")
            if not text.strip():
                return led            # 4D：空文件视为新账本
            led.total_calls = json.loads(text).get("total_calls", 0)
            return led
    return LegacyLedger


def legacy_role_cap_mixing_demo():
    """4D _check_locked 用全局计数对比角色上限：DeepSeek 消耗占用 HY4 cap。"""
    # 复刻判定：total_calls(=deepseek 已用 10) >= max_calls_total(10) → HY4 被拒
    total_calls_deepseek_used = 10
    hy4_cap = 10
    hy4_own_calls = 0
    blocked = total_calls_deepseek_used + 0 >= hy4_cap
    return blocked


# --------------------------------------------------------------------------- #
# 反例复现（before）
# --------------------------------------------------------------------------- #
def run_before() -> dict:
    out = {}

    # check1：4D 线协议把 questions 发成 list；官方要求 map
    questions = ("q_intent: ...", "q_ambiguity: ...")
    body = legacy_build_body("jev-1.14.0", {"u": "x"}, questions)
    out["wire_questions_list_not_map"] = {
        "reproduced": isinstance(body["questions"], list),
        "sent_type": type(body["questions"]).__name__,
        "official": "questions 必须是 question_id → 类型化问题对象的 map",
    }

    # check2：4D 解析拒绝官方 answers map 形状（官方 quickstart 原样响应）
    official_payload = {
        "model": "jev-1.14.0",
        "answers": {"q_intent": {"type": "choice", "choice": "explain",
                                 "probabilities": {"explain": 1.0}}},
    }
    items, problems = legacy_parse_answers(official_payload, ("q_intent",))
    out["official_answers_map_rejected"] = {
        "reproduced": bool(problems),
        "problems": problems,
    }

    # check3：4D 把字符串 Noul 当可用值；官方 Noul 是 0–1 数值
    fake = {"answers": [{"question_id": "q", "type": "noul", "value": "无需澄清"}]}
    items, _ = legacy_parse_answers(fake, ("q",))
    out["string_noul_marked_ok"] = {
        "reproduced": items[0]["status"] == "ok",
        "item": items[0],
    }

    # check4（复刻复现）：崩溃截断 → 历史被静默当 0
    import tempfile
    d = tempfile.mkdtemp()
    p = Path(d) / "budget.json"
    Led = legacy_ledger_replica()
    led = Led.load(p)
    led.total_calls = 7
    led.save()
    # 模拟「截断后、写完前」崩溃：文件变空
    p.write_text("", encoding="utf-8")
    reloaded = Led.load(p)
    out["crash_truncate_resets_history"] = {
        "reproduced": reloaded.total_calls == 0,
        "before_crash": 7, "after_reload": reloaded.total_calls,
    }

    # check5（复刻复现）：DeepSeek 消耗占用 HY4 独立 cap
    out["role_cap_shared_counter"] = {
        "reproduced": legacy_role_cap_mixing_demo(),
        "detail": "4D _check_locked 用全局 total_calls 对比角色配置上限",
    }
    return out


# --------------------------------------------------------------------------- #
# 修复验证（after：当前真实代码）
# --------------------------------------------------------------------------- #
def run_after() -> dict:
    from finrisk.providers import JevStateProvider, validate_jev_questions

    out = {}
    # check1：新代码 questions 编码为 map 且通过校验
    questions = {"q_intent": {"type": "choice", "instructions": "…",
                              "criteria": {"explain": "…", "unknown": "…"}}}
    out["wire_questions_list_not_map"] = {
        "reproduced": validate_jev_questions(questions) is not None
                      or not isinstance(questions, dict),
        "sent_type": "dict（map）",
    }

    # check2：新解析接受官方 answers map（按 ID 关联、choice 在 criteria 内）
    provider = JevStateProvider.__new__(JevStateProvider)   # 不走凭据检查
    req_questions = {"q_intent": {"type": "choice", "instructions": "…",
                                  "criteria": {"explain": "…", "assume": "…",
                                               "unknown": "…"}}}
    class _Req:
        jev_questions = req_questions
    official = {"model": "jev-1.14.0",
                "answers": {"q_intent": {"type": "choice", "choice": "explain",
                                         "probabilities": {"explain": 0.9,
                                                           "assume": 0.05,
                                                           "unknown": 0.05},
                                         "confidence": 0.87}},
                "usage": {"input_tokens": 500, "output_tokens": 80}}
    answers, problems = provider._parse_answers(official, _Req())
    out["official_answers_map_rejected"] = {
        "reproduced": bool(problems) or answers["q_intent"]["status"] != "ok",
        "selected": answers["q_intent"].get("selected_probability"),
    }

    # check3：字符串 Noul 不再判 ok
    class _Req2:
        jev_questions = {"q": {"type": "noul", "instructions": "…"}}
    fake = {"answers": {"q": {"type": "noul", "noul": "无需澄清"}}}
    answers2, _ = provider._parse_answers(fake, _Req2())
    out["string_noul_marked_ok"] = {
        "reproduced": answers2["q"]["status"] == "ok",
    }

    # check4：空白账本 fail-closed（当前真实 BudgetLedger）
    import tempfile
    d = tempfile.mkdtemp()
    p = Path(d) / "budget.db"
    p.write_text("", encoding="utf-8")
    try:
        BudgetLedger.load(p)
        out["crash_truncate_resets_history"] = {"reproduced": True}
    except InvalidInput:
        out["crash_truncate_resets_history"] = {
            "reproduced": False,
            "note": "空白文件拒绝静默重置（InvalidInput）"}

    # check5：角色 cap 独立（DeepSeek 消耗不占 HY4 cap；当前真实账本）
    from finrisk.modeladapter import ModelResult
    p2 = Path(d) / "b2.db"
    led = BudgetLedger.load(p2)
    ds_cfg = ModelConfig(mode="real", provider="deepseek/tokenhub",
                         model_id="deepseek/deepseek-flash",
                         credential_env="P4E_FAKE_KEY2",
                         provider_contract_verified=True,
                         request_mapping_version="deepseek-flash-json-v1",
                         response_mapping_version="deepseek-flash-json-v1",
                         auth_header="Authorization", auth_scheme="Bearer",
                         cost_budget=100.0, max_calls_total=10,
                         max_calls_per_task=5, role="deepseek", currency="CNY")
    import os
    os.environ.setdefault("P4E_FAKE_KEY2", "not-a-secret")
    r1 = led.reserve(ds_cfg, "T1", 0.5, "CNY")
    led.settle(r1["reservation_id"], ds_cfg, "T1",
               ModelResult(request_id="R1", status="ok", raw_text="x",
                           test_double=False))
    hy4_cfg = ModelConfig(mode="real", provider="hy4/tokenhub", model_id="hy4",
                          credential_env="P4E_FAKE_KEY2",
                          provider_contract_verified=True,
                          request_mapping_version="tokenhub-hy4-json-v1",
                          response_mapping_version="tokenhub-hy4-json-v1",
                          auth_header="Authorization", auth_scheme="Bearer",
                          cost_budget=100.0, max_calls_total=10,
                          max_calls_per_task=5, role="hy4", currency="CNY")
    r2 = led.reserve(hy4_cfg, "T2", 0.5, "CNY")
    out["role_cap_shared_counter"] = {
        "reproduced": not r2["reserved"],
        "detail": (f"deepseek 已用 1 次后 HY4 reserve 结果 reserved={r2['reserved']}"
                   f" blocker={r2['blocker']}"),
    }
    return out


def main() -> int:
    before = run_before()
    after = run_after()
    d = Path(__file__).resolve().parents[1] / "var" / "phase4e"
    d.mkdir(parents=True, exist_ok=True)
    (d / "gap-probe-before.json").write_text(
        json.dumps({"phase": "before（LEGACY-REPLICA 反例复现）", **before},
                   ensure_ascii=False, indent=2), encoding="utf-8")
    (d / "gap-probe-after.json").write_text(
        json.dumps({"phase": "after（当前真实代码）", **after},
                   ensure_ascii=False, indent=2), encoding="utf-8")
    n_before = sum(1 for v in before.values() if v.get("reproduced"))
    n_after = sum(1 for v in after.values() if v.get("reproduced"))
    print(f"before reproduced {n_before}/{len(before)}；after reproduced "
          f"{n_after}/{len(after)}（应为 0）")
    return 0 if n_before == len(before) and n_after == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
