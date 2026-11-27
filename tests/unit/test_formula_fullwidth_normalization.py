"""公式借用常数的全角/半角归一化（EVAL-048 BC-017）。

真实回归来源：DeepSeek 真实调用（2026-11-15）在自然语言入口返回
`计算按原公式（current - prior_direct）/ prior_direct * 100 基于…`。库里已登记
计算的公式是半角 `(current - prior_direct) / prior_direct * 100`。

修复前 `_FORMULA_RUN` 不含全角括号，整条表达式被切成 `current - prior_direct`
与 `/ prior_direct * 100` 两段残片：
- 前半段与登记公式不等 → 报「公式未准确引用本条已选计算」；
- 后半段未被掩码 → 常数 `100` 落到 `classify_numbers`，报「出现无来源业务数值」。

一个根因产生两条错误。这组用例锁住三件事：
1. 全角括号 + 全角运算符的**同一个**表达式必须被识别并逐字比对通过；
2. 归一化只折算运算符/括号，**改动过的表达式仍然失败**（不放宽边界）；
3. 未被本条引用的计算，其公式仍然不能被借用。
"""
from __future__ import annotations

from types import SimpleNamespace

from finrisk import explainprompt

CTX = SimpleNamespace(
    calc_formulas={"CAL-A": "(current - prior_direct) / prior_direct * 100"},
    calc_ids={"CAL-A"},
    metric_codes={},
)


def _mask(text, ref_ids=("CAL-A",)):
    return explainprompt._mask_referenced_formulas(text, set(ref_ids), CTX)


def test_fullwidth_parentheses_and_operators_match_registered_formula():
    text = "计算按原公式（current - prior_direct）/ prior_direct * 100 基于两期已确认事实得出。"
    masked, errors = _mask(text)
    assert errors == [], f"全角表达式被误判：{errors}"
    assert "100" not in masked, f"百分比常数未被掩码：{masked!r}"
    assert "基于两期已确认事实得出" in masked, "公式之外的叙述被误删"


def test_halfwidth_expression_still_matches():
    text = "计算按原公式 (current - prior_direct) / prior_direct * 100 得出。"
    masked, errors = _mask(text)
    assert errors == []
    assert "100" not in masked


def test_changed_constant_is_still_a_failure():
    text = "计算按原公式（current - prior_direct）/ prior_direct * 101 得出。"
    _, errors = _mask(text)
    assert errors, "改动过的常数必须仍然失败，不得因归一化放宽"


def test_changed_expression_is_still_a_failure():
    text = "计算按原公式（current - prior_direct - 3）/ prior_direct * 100 得出。"
    _, errors = _mask(text)
    assert errors, "扩展过的表达式必须仍然失败"


def test_unreferenced_calculation_cannot_be_borrowed():
    text = "计算按原公式（current - prior_direct）/ prior_direct * 100 得出。"
    _, errors = _mask(text, ref_ids=("CAL-B",))
    assert errors, "未被本条引用的计算，其公式不得被借用"


def test_normalize_formula_only_touches_operators():
    assert explainprompt._normalize_formula("（a－b）／c×100") == "(a-b)/c*100"
    # 数字与标识符字符不变，长度语义不变
    assert explainprompt._normalize_formula("current - prior_direct") == "current-prior_direct"
