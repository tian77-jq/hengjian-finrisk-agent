# 正式核验报告：TSK-727eb3fb541b34a3

- 快照 `SNP-f0043af3162432de`，任务版本 v3，内容摘要 `c3adedb9c375bda3`
- 生成时间 2026-11-06T17:05:08
- 报告期 2026-01-01 ~ 2026-09-30（q3）
- 文档 `DOC-6892720aad5ccc84` sha256:`442abf9f2b92f22a66b645ee40661b6f` variant 1 parse=ok
- 纳入结论依赖的复核来源：**test**
  - 其中包含由自动化脚本驱动的测试复核事件，**不构成真实人工验收**。

## 一、纳入的结论

### 1. `M-ASSET-GROWTH`

资产总额较上年末增长 5.9665%（按期末 16476080 与上年末 15548388 重算，非披露增幅）

- 引用：`calc:CAL-c6062bf38b68ebf6`、`evidence:EV-2fdd1fc2d8eb01e0`、`fact:FCT-a0385ef1b3932667` r1、`fact:FCT-c0474ddea91def8b` r1
- 依据摘要 `8ae2194ceb8356a3`
- 适用复核 `RVW-ba72b0c196453ff8`（第 1 次，test，reviewer=drill-script，接受）

| 事实修订 | 页 | 列标题：原文片段 |
|---|---|---|
| `FCT-a0385ef1b3932667` r1 | 2 | 2026年9月30日：`资产总额|16,476,080|15,548,388|5.97` |
| `FCT-c0474ddea91def8b` r1 | 2 | 2025年12月31日：`资产总额|16,476,080|15,548,388|5.97` |

## 二、排除项与原因

- `CLM-2653f6da70c8db90`（M-OCF-PROFIT）：已被 CLM-e400a01cf098464f 替代
- `CLM-e400a01cf098464f`（M-OCF-PROFIT）：事实修订 FCT-cd125eef1f4de01f#2 与已抽取原文不一致；缺少有效复核（未复核或已过期）
- `CLM-f3da7c0d4c3ca9d9`（M-REVENUE-YOY）：依据变化后未再复核；缺少有效复核（未复核或已过期）

## 三、计算明细

| 规格 | 状态 | 结果 | 说明 |
|---|---|---|---|
| SPEC-001 | applied/失效 | 2.8633 | CAL-e8811b33bad9c657 |
| SPEC-001 | applied | 2.3626 | CAL-8d6ae7e43443a2ae |
| SPEC-002A | applied/失效 | 296.00 | CAL-5551cb647ba2ef97 |
| SPEC-002A | applied | 16034.00 | CAL-5becc37f69a5460a |
| SPEC-002B | applied/失效 | 0.3986 | CAL-42ee741a324e1886 |
| SPEC-002B | applied | 17.8156 | CAL-58a9a8de05ad4d26 |
| SPEC-003 | applied | 5.9665 | CAL-c6062bf38b68ebf6 |
| SPEC-004 | applied | 8.0182 | CAL-785b5bd47f0eb830 |
| SPEC-005 | applied | 199641.73 | CAL-5be2b26bd2465abb |

## 四、能力限制

- 单份季报、单一公司、本地 CLI 复核入口；未接模型，结论均为确定性核验结果。
- 抽取只覆盖列明的字段；PDF 文本层缺失/加密/对象流的输入不支持，缺口如实列出。
- reviewer 只是审计标签，不构成身份认证；本地单用户，没有多租户隔离。
- 算术与披露一致性核对只证明其覆盖的结构、算术与引用条件，不构成舞弊认定或行业判断。

