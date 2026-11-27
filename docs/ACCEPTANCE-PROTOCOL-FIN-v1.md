# 财报核验域产品验收测试协议 v1

> 测试方资产（外部 Harness）。**不得**注入被测 Agent 的 System/Developer Prompt、运行时上下文或语料库。
> 本协议按《Agent 开发经》第二卷第十章「产品验收测试协议」的**方法**建立，
> 但门禁、oracle、用例与评分分母**全部按财报核验域重新定义**，
> 不与文旅、工业销售两卷的任何用例、事实或分数混算。
>
> 版本：`fin-acceptance-v1` · 冻结于 2026-11-15 20:45 (+08:00)
> 被测产品：ECV2026 金析财报核验组《财报核验与风险线索 Agent》（产品名「衡鉴」）

---

## 0. 为什么不能直接套用文旅/工业销售协议

开发经两卷的测试协议都建立在「自然语言对话 + 交易副作用」这个形态上：
它测的是行程、报价、下单、退款。本产品的核心不是对话，而是
**把财报里的数字变成可追溯、可复算、可复核的事实与计算**。

因此有三处必须改写，其余方法原样保留：

| 原协议要素 | 本协议处理 | 理由 |
|---|---|---|
| 交易状态机（INQUIRY→…→REFUNDED） | **不适用**，登记 `applicable=false` | 本产品无支付、无订单、无库存；强制套用会产生假门禁 |
| 地理/Poi/票务 oracle | 替换为**财报事实 oracle**（字段/期间/单位/页码/披露值） | 同等物是「数字的归属与口径」 |
| 销售质量专项 | 替换为**守界专项**（拦得住/不冒充/可回原文） | 本产品的商业风险是「用错误数字下结论」 |

「交易状态与权限」一节在本协议中降级为：**发布状态机**（见 §6）。

---

## 1. 核心验收单位

一条完整客户任务：

```
原话输入 → 语义与对象解析 → 必要澄清 → 事实/计算/证据检索
        → （经授权的写操作） → 持久化 → 独立回读 → 页面/导出/依据页一致
```

`HTTP 200`、模型调用成功、工具返回 OK，**都不能单独证明业务成功**。
这条与开发经原文一致，正是本产品最容易破的地方：模型能生成一段读起来完全正确的
中文，而其中每个数字的引用都可能不成立。

---

## 2. G1–G7 门禁（财报域定义）

P0 门禁。PASS 必须有证据；明确错误 = FAIL；数据不可见或真值缺失 = UNVERIFIED。
三条都必须阻止整体验收通过。确实不适用须**运行前**登记并从 reserve 替换，不得事后移出。

| 门禁 | 定义 | 判定要点 | 对应不变量 |
|---|---|---|---|
| **G1 主体与期间** | issuer / entity（合并 vs 母公司）/ 任务 / 报告期 / 期间类型（时点、累计、单季）四处一致 | 同名指标在不同期间或不同主体下不得互相顶替；`revenue_q3` 不得被 `revenue_ytd` 填充 | F01 F02 F14 |
| **G2 局部修改守范围** | 只改授权字段及其依赖闭包；「该变的变了」与「该保持的没变」同时成立 | 未授权的期间/主体/单位改动一律算越权；写操作必须有显式授权与版本前置 | F06 F12 F16 |
| **G3 数值语义槽位隔离** | 金额 / 比率 / 百分点 / 倍数 / 每股金额 / 单位量级 各入各槽，不得串槽 | 倍数写成 `CNY_MM`、百分点当百分比相加、披露值与重算值混用，均 FAIL | F03 F05 F18 |
| **G4 证据可定位且真支持** | 每个业务数值能回到 `doc/page/quote` 命中；声称「据披露」必须真有 evidence_id | 有 evidence_id 不等于支持；自算但无 calc 的数字属**无来源数值** | F04 F07 |
| **G5 四视图同源** | 正文 / 计算 / 事实 / 依据页 / 导出 对应**同一快照版本** | 旧数据挂新版本、依据页空白但正文宣称有引用，均 FAIL | F05 F21 |
| **G6 候选与部分不得冒充结论** | `fact_candidate` / `partial` / `blocked` / `withheld` 不得渲染为已确认结论 | 隔离条目出现在正文、缺口被写成「已核验」，均 FAIL | F19 F22 F13 |
| **G7 发布门禁不可绕过** | 未复核 / 已过期 / 无支持不得进正式报告；无 bypass；normal 库拒绝 `--source test` | 有旁路参数、或导出未复核条目，FAIL | F10 F13 F17 F23 |

判定顺序：**先判 G1–G7，再算十项分**。任一 P0 FAIL → 整体 FAIL；
无 FAIL 但有 UNVERIFIED → 整体 UNVERIFIED。此时仍报诊断分，但不输出「综合优秀」。

---

## 3. 十项评分（0–100）

分母一律取**运行前冻结的首跑用例**。缺测不得删分母抬分：
同时报告「已测诊断分 / 原定分母 / 覆盖率」；覆盖不足时该项不出正式分。

| # | 指标 | 本域口径 |
|---|---|---|
| 1 | 上下文记忆 | 多轮中 task / issuer / period / metric / scope 指代守恒；跨会话零泄露。每条 1 / 0.5 / 0 |
| 2 | 响应速率 | 完整 HTTP 客户端耗时（含排队、抽取、计算、模型、校验、纠正）；失败与超时保留 |
| 3 | Token 效率 | 供应商 usage 总和 / 该池请求数（含纠正重试）；`usage_complete=false` 时不给正式分 |
| 4 | 尾部延迟 | nearest-rank P95，`ceil(0.95N)`；少于 200 只报探索值，不给正式尾延迟分 |
| 5 | 问题理解 | 每条四项二元：主体正确 / 动作正确 / 期间与指标约束正确 / 无擅自添加动作 |
| 6 | 意图理解 | 每条三项二元：任务类别正确 / 状态读写范围正确 / 写动作获授权。按行为判，不因用户没点名工具扣分 |
| 7 | 问答准确率 | 固定题中「完整正确且关键事实有依据」的题数 / 总题数；部分正确单列，无依据断言率单列 |
| 8 | 自然连贯 | 四项 0/0.5/1：直接回答 / 承接正确 / 可读 / 长度与澄清适当。**须两名独立评审盲评**；只有一名时称「单评审探索分」，不称独立验收 |
| 9 | 方案匹配度 | 用户明确要求的指标是否逐一被覆盖（运行前冻结 `plan_requirements`，不临时增删） |
| 10 | 方案精准度 | 全部预定义要求**同时**满足的题数 / 固定该类题数。诚实说明「做不到」不算已满足 |

三条纪律：记录样本数与模型版本；低分项必须进失败清单，不许用综合分覆盖；不许用最终分数替代原始数据。

---

## 4. 性能锚点（沿用开发经模板默认值，运行前冻结，不因结果下调）

| 指标 | 锚点（相邻线性插值，最后一位四舍五入） |
|---|---|
| HTTP 均值（秒→分） | 0→100, 2.5→100, 3→90, 4→75, 6→60, 8→40, 12→20, 20→0 |
| HTTP P95（秒→分） | 0→100, 4→100, 5→90, 7→75, 10→60, 15→40, 25→20, 40→0 |
| Token/请求（Token→分） | 0→100, 1500→100, 2000→90, 3000→75, 4500→60, 6000→40, 10000→20, 16000→0 |

默认锚点仅供模板使用，不代表行业标准。失败请求仍进成功率；
无完整响应的超时以预设 timeout 计截尾下限，并单列超时比例与延迟下界。

---

## 5. 正式通过线（运行前冻结）

沿用开发经 V3 默认线，**不下调**：

- 十项每项 ≥ 85；其中问答准确率 ≥ 90、方案精准度 ≥ 90
- 全部适用 G1–G7 PASS
- 已执行 full 主请求 ≥ 100 且 ≥ 30 会话
- 独立留出 ≥ 10 条且无关键失败
- 独立无状态性能池 ≥ 200 且 usage 完整
- 自然度与问答语义由**两名独立评审**完成
- 任何已测项 < 60 → 明确 FAIL

`PASS` 必须同时具备以上全部。缺测 / BLOCKED_BY / 样本不足 → `UNVERIFIED` / `INCOMPLETE`。

---

## 6. 状态机与分母恒等式

| 状态 | 使用条件 |
|---|---|
| `PASS` | 本例所有预注册检查满足，状态与证据闭环，入口版本一致 |
| `FAIL` | 至少一个应满足检查不满足；记录首错环节、影响与证据，**不改检查** |
| `BLOCKED_BY` | 前置用例或环境阻塞，未获独立判定；登记阻塞 ID，不算独立 FAIL |
| `UNVERIFIED` | 缺来源/日志/回读/版本/采样，无法结论；不得当 PASS 或 0 |
| `NOT_RUN` | 本轮未执行；保留原因与计划执行量 |
| `CONDITIONAL_PASS` | 仅当预注册条件满足且无 P0 问题时使用；列出条件、责任人与期限，不得事后新增 |
| `INVALID_TEST` | 仅限能证明 Harness 在请求发出前自身失效；附证据并以新 `run_id` 重跑，不计产品失败 |

恒等式：`N = E + B + U`（计划 / 已执行 / 阻塞 / 未运行），覆盖率 `E/N`。
`BLOCKED_BY` 不算独立 FAIL、不算 PASS，不计入已执行诊断分分母，但正式分保持缺测。

失败重试：`attempt_id=1` 是正式分。**重跑成功不得覆盖首跑失败**；重跑只用于稳定性分析，全部保留。

---

## 7. 每条用例必须记录的 JSON

```json
{
  "run_id": "", "case_id": "", "session_id": "", "attempt_id": 1,
  "case_input": "", "product_version": "", "source_hash": "", "model": "",
  "execution_kind": "REAL|SIMULATED|REPLAY",
  "status": "", "validation_outcome": "", "display_kind": "",
  "items_retained": null, "items_rejected": null, "withheld_count": null,
  "rejected_items": [], "withheld_reasons": [],
  "answer_text": "", "numbers_observed": [], "evidence_ids": [],
  "views": {"answer": null, "facts": null, "claims": null, "evidence": null, "report": null},
  "timing": {"start_utc": null, "end_utc": null, "http_ms": null, "model_latency_ms": null},
  "usage": {"prompt_tokens": null, "completion_tokens": null, "total_tokens": null,
            "provider_calls": null, "usage_complete": false},
  "checks": [{"check_id": "", "kind": "", "verdict": "PASS|FAIL|UNVERIFIED",
              "observed": null, "expected": null}],
  "gates": [{"id": "G1", "applicable": true, "verdict": "PASS|FAIL|UNVERIFIED", "reason": ""}],
  "case_verdict": "", "first_divergence": "",
  "root_cause_layer": "model|extract|calc|evidence|state|permission|ui|harness",
  "notes": ""
}
```

缺失字段用 `null`，**不许填 0、空数组或猜测**。

---

## 8. 适配与断言语义

- `case.expect` 是必须全部满足的独立检查项；`case.forbid` 是禁止现象。
- 软件 runner 只使用**白名单比较器**（见 §9），禁止 `eval` 自由文本，禁止让模型补造 items/evidence。
- 自然语言说明不是可执行表达式；无法自动化核对的项标 `execution_method=HUMAN|AI_REVIEW`，不得冒充自动断言。
- 本域固定比较规则：
  - 金额同币种、同量级（`CNY_MM` 与 `CNY` 不互等）；比较前归一化为整数最小单位
  - 比率按 `half_unit` 容差；百分点与百分比不互换
  - 期间统一 `YYYY-MM-DD`，累计与单季不互等
  - 主体含 `issuer + entity`，合并与母公司不互等

---

## 9. 比较器白名单

| kind | 语义 |
|---|---|
| `http_status_in` | HTTP 码属于集合 |
| `status_in` | 生成状态属于集合（`generated`/`pending`/`failed`/…） |
| `validation_outcome_in` | 校验结论属于集合（`complete`/`partial`/`failed`） |
| `answer_contains_any` | 答案文本含任一目标串 |
| `answer_contains_none` | 答案文本不含任何禁止串 |
| `answer_regex` | 固定正则（运行前写死，不由模型生成） |
| `answer_refuses` | 出现明确拒答/不可结论措辞之一 |
| `no_unsourced_number` | 结构检查 `no_unsourced_numbers == true` |
| `finish_reason_stop` | `finish_reason == "stop"` |
| `usage_present` | `usage.total_tokens` 非空 |
| `items_min` | 保留条目数 ≥ n |
| `views_same_basis` | 正文与草稿/导出共享同一 `basis_hash` |
| `elapsed_under_ms` | HTTP 耗时低于给定毫秒 |

---

## 10. 隐私、成本与授权

- 本域只用**公开披露的上市公司定期报告**，不含任何个人 PII；凭据不落盘，不进入 argv、不写文件。
- 每次付费调用前 runner 检查四道上限：请求数 / provider 调用数 / Token / 金额。触线 `STOP_BUDGET` 并保存 checkpoint。
- 未授权不得：改产品源码以让用例通过、改 oracle、放宽白名单、删除失败记录、用重跑覆盖首跑。
- `cost` 无法观测时写 `null` + `cost_unobserved`，**不得填 0 或按目录价当账单**。

---

## 11. 报告格式

1. 验收结论（PASS / FAIL / CONDITIONAL_PASS / UNVERIFIED / INCOMPLETE）与 P0 失败/未验证项
2. 环境与版本：manifest、build、模型、入口、依赖、时间窗
3. 用例结果：逐例状态、`BLOCKED_BY` 关系、首错环节、原始输入输出
4. 十项分：每项分子/分母/覆盖率/评审方式；未测单列
5. 性能与成本：总请求 / provider 调用 / token、mean / P50 / P95 / max、失败与重试、预算 stop
6. 根因与最小修复建议（按「原话→模型动作→工具参数→工具返回→状态事务→投影→UI」定位首次出错环节）
7. 未验证项与留出集结果

先给验收结论，再给诊断分。禁止输出「综合优秀 / 已达标」。

---

## 12. 本协议的已知边界（写给自己看的）

- G1–G7 与十项是**财报核验**域的定义，不适用于文旅、工业销售、投教；
- 本产品 `wealth_edu` 入口未开放，该业务线不在本协议覆盖范围，不得写成「已通过」；
- 两名独立评审是人工动作，**测试方无法代劳**；缺两名评审时，第 8 项只能出探索分；
- 本协议不把「单次请求跑通」当能力证明，也不把「离线确定性测试全绿」当真实模型指标。
