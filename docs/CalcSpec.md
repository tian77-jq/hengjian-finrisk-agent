# CalcSpec.md（计算规范 v1）

> 所有金额、比率、增长率、差额**只**由 `finrisk/calc/engine.py` 产生。
> 模型不参与任何数值计算；模型输出只能引用 `calc_id` 或 `(fact_id, revision_no)`。

---

## 1. 数值表示

- 一律使用 `decimal.Decimal`；**禁止 float 进入计算路径**（`numbers.py` 只接受 str/int/Decimal，收到 float 直接拒绝）。
- 全局精度：`getcontext().prec = 28`；量化使用 `ROUND_HALF_UP`。
- 存库：`normalized_value` 与 `result` 均存 **Decimal 字符串**，不用 REAL。

---

## 2. 数值规范化（`numbers.py::parse_disclosed`）

支持形态：整数、千分位、小数、括号负数、尾随负号、百分比、百分点、脚注标记。

| 输入 | 结果 | 说明 |
|---|---|---|
| `215,653` | `Decimal("215653")` | 千分位 |
| `(55,795)` | `Decimal("-55795")` | 括号=负 |
| `55,795-` | `Decimal("-55795")` | 尾随负号 |
| `8.02%` | `8.02`, unit=`PCT` | 百分比 |
| `0.59 个百分点` | `0.59`, unit=`PP` | 百分点，**不得与 PCT 相加** |
| `0.79` | `Decimal("0.79")` | 每股金额 |
| `73 310 ,` | `73310`，`repaired=True` | 千分位被打散（表格抽取典型产物） |
| `10 61 .` | `10.61`，`repaired=True` | 小数点被打散 |
| `1 2 3 4` | **拒绝**，`AmbiguousNumber` | 无法唯一还原，不得猜 |

**修复规则（严格）**：仅当空格分隔后的分组长度满足千分位（首组 1–3 位、其后每组 3 位）或小数位分组唯一可判时才修复，
并置 `repaired=True`、`ambiguity_flags += ["repaired_thousands"|"repaired_decimal"]`。
**禁止**用"删掉所有空格"作为通用手段（会把相邻单元格/脚注粘成新数值）。
任何 `repaired=True` 的事实，按 `requires_confirmation` 规则进入人工确认，不得直接进计算。

脚注：仅当脚注标记被 `<sup>` 包裹或以空白分隔时剥离（`0.79 ²` → `0.79`）；
紧贴数字且无分隔（如 `0.792`）视为歧义，拒绝。

---

## 3. 单位与倍率

| UnitCode | 含义 | 倍率（对元） | 可与谁运算 |
|---|---|---|---|
| `CNY` | 元 | 1 | 金额类互换 |
| `CNY_THOUSAND` | 千元 | 10³ | 金额类互换 |
| `CNY_MM` | 百万元 | 10⁶ | 金额类互换 |
| `CNY_100MM` | 亿元 | 10⁸ | 金额类互换 |
| `CNY_PER_SHARE` | 元/股 | — | **仅**每股类 |
| `PCT` | 百分比 | — | 仅比率类 |
| `PP` | 百分点 | — | 仅百分点差值 |
| `TIMES` | 倍数 | — | 仅倍数 |

规则：
- 金额互换通过倍率精确换算（Decimal，不丢精度）；换算后**记录源单位与目标单位**。
- `CNY_PER_SHARE` 与任何金额**不可**相加/相除得金额；`PCT` 与 `PP` 不可互相加减。
- 单位未知 → `unit_unknown` → 事实 `ambiguous`，不进计算。

---

## 4. 容差模型（替代"固定 0.01"）

```python
Tolerance(kind, value, comparison, basis, source)
```

| kind | 适用 | 公式 | 边界与符号 |
|---|---|---|---|
| `half_unit` | 与**披露值**比较（披露已按小数位舍入） | `0.5 × 10^(-decimals)` | `abs(diff) < value`；差值**恰等于**半单位判为不一致（HALF_UP 下最大误差严格小于半单位） |
| `absolute` | 明确业务口径（如"分"级） | 常量，须写明来源 | `<` 或 `<=` 由 spec 指定 |
| `relative` | 大额比例型 | `|expected| × rate` | 需同时给绝对下限，避免接近 0 时失效 |
| `derived_propagated` | 由**舍入后的比率**反算的值 | `δ = |current| × (δ_y/100) / (1 + y/100)²`，`δ_y = 0.5×10^(-decimals_y)` | 用于判断"推导值与直接披露值的差异是否在推导误差内"，**不是**披露差错判定 |
| `undefined` | 暂无依据 | `None` | **禁止**自动判通过；必须转人工或标 `tolerance_undefined` |

**明确不做**：不把"每股金额绝对差 0.01 元"设为通用阈值。每股金额的比较按 `half_unit(decimals=2)` 处理，
且只在"同一主体、同一期间、同一口径"下比较。

---

## 5. 状态与原因

`status`：`applied / skipped / not_supported / blocked / failed`
`reason`：`zero_denominator / negative_base / missing_input / incomparable / unit_mismatch / currency_mismatch / period_mismatch / insufficient_sample / out_of_scope / tolerance_undefined`

- **`negative_base` 是公式级状态**，不是通用规则：
  - `SPEC-003 增长率`：分母 ≤ 0 → `not_supported`（负基数下增长率无经济含义，首版不计算）。
  - `SPEC-001 现金流/净利润`：分母 < 0 → `not_supported`（比值为负不解释为"现金含量"）；分母 = 0 → `zero_denominator`。
  - **不同 spec 可以给出不同判定**，这正是"公式级"的含义。
- 任何 `not_supported` 都必须在报告里写明"本版支持范围"，不得静默跳过。

---

## 6. 计算规格（首版 6 条）

### SPEC-001 `ocf_to_profit` v1
- 输入：`ocf`（金额，期间累计）、`profit`（金额，期间累计），同主体/期间/单位/币种
- 公式：`ocf / profit`，单位 `TIMES`，精度 4，HALF_UP
- 条件：`profit > 0`；`profit == 0` → `zero_denominator`；`profit < 0` → `not_supported(negative_base)`
- 边界：银行经营现金流波动大，该比值**仅作观察指标**，不构成风险结论

### SPEC-002 `nonrecurring_gap` v1
- 输入：`profit`、`profit_deducted`（同口径期间累计）
- 输出两条：`gap = profit - profit_deducted`（金额）；`ratio = gap / profit × 100`（`PCT`，4 位）
- 条件：`profit > 0`

### SPEC-003 `growth_recalc` v1
- 输入：`end`（时点）、`begin`（时点，早于 end），同主体/单位/币种
- 公式：`(end - begin) / begin × 100`，`PCT`，4 位
- 条件：`begin > 0`；`begin == 0` → `zero_denominator`；`begin < 0` → `not_supported(negative_base)`

### SPEC-004 `yoy_check_disclosed` v1
- 输入：`current`、`prior_direct`（**原文直接披露的上年同期**）、`disclosed_yoy`（`PCT`）
- 公式：`yoy_calc = (current - prior_direct) / prior_direct × 100`
- 判定：`|yoy_calc - disclosed_yoy| < half_unit(disclosed_yoy 的小数位)`
- 输出：`applied` + `consistent=true/false`；`false` → `blocked(consistency)`，进 N6 人工
- **禁止**用推导值替代 `prior_direct`

### SPEC-005 `derive_prior_estimate` v1
- 输入：`current`、`disclosed_yoy`
- 公式：`prior_est = current / (1 + yoy/100)`
- 输出：`status=applied`，`derived_from_calc=calc_id`，`tolerance=derived_propagated`
- **标注**：该值只能标为"由舍入同比推导的估算值"，不得标为已核实的上期数据

### SPEC-006 `compare_derived_vs_direct` v1
- 输入：`derived`（SPEC-005 结果）、`prior_direct`（事实修订）
- 输出：`within_bound` / `beyond_bound`
- 语义：`beyond_bound` **不表示披露有错**，只表示"用舍入同比反推不精确"，应优先使用直接披露值

---

## 7. 样例实测核对（交通银行 2026Q3，只读确认）

| 项 | 值 | 来源 |
|---|---|---|
| 1—9 月营业收入（2026） | 215,653 百万元 | 第 12 页 合并利润表 |
| 1—9 月营业收入（2025，**直接披露**） | 199,645 百万元 | 第 12 页 合并利润表 |
| 披露同比 | 8.02% | 第 2 页 主要会计数据 |
| 由 8.02% 反算上期 | 199,641.73 | SPEC-005 结果（推导值） |
| 直接值 vs 推导值差 | 3.27 | 在传播容差 δ≈9.24 之内 |
| 资产总额 期末/年初 | 16,476,080 / 15,548,388 | 第 2 页；第 9 页合并资产负债表同值 |
| 资产增速 重算 vs 披露 | 5.9665% vs 5.97% | 差 0.0035 < 0.005（half_unit） |

**银行业适用性**：上述比率仅用于工程链路验证。银行与一般工商业的资产负债结构、现金流口径差异极大，
在定义并验证银行业适用阈值之前，**不得**把这些比率作为风险判断依据。

---

## 8. 未定义项（诚实标注）

| 项 | 状态 |
|---|---|
| 不同行业风险阈值 | 未定义，Phase 1 不产出风险结论 |
| 每股金额跨期比较容差 | 仅 `half_unit(2)`；跨期可比性未验证 |
| 数据缺口的量化影响 | 未建模，只列清单 |
| 舍入策略的业务依据 | 采用 HALF_UP；与披露方舍入策略是否一致未验证 |
