# Phase 4I：失败归因、手动范围与有界真实核验

日期：2026-11-08　分支：`work/phase4e-protocol-readiness`　业务范围：`dev/finrisk/`

本轮不重建初赛基线，不改 `Submission/` 交付结构，不扩平台/MCP/录片；只把
I1（上游故障与语义澄清分诊）、I2（工作台手动范围）、I3（有界真实核验）做实际
实现并验收，然后冻结源码、复算身份、按小提交收口。

## 1. I1：最小诊断契约

### 1.1 契约形状

每次调用返回的 `IntentDecision` 带只读 `triage_diagnostic`，不经共享 `last_error`，
不拼最近一条历史回执：

```json
{"source": "provider", "status": "upstream_error", "http_status": 451,
 "model_identity": "typesafe/jev/jev-1.14.0", "request_id": "REQ-JEV-…",
 "test_double": false, "safe_message": "自动理解服务本次不可用；…"}
```

- `source` 取值：`provider` / `config` / `policy` / `semantic` / `context` / `ok`；
- `http_status` 只在真的捕获到 HTTP 响应时写入（`HTTPError.code` 或成功响应的
  `status/getcode`），超时、本地关闭、未派发保持 `None`，不从中文文案反推；
- `test_double` 由 `ModelRuntime` 从适配器声明逐条写入回执，合成替身一律为真；
- 同一份诊断贯通 `IntentDecision.as_dict` → `actions.decide_intent` →
  `assistance` envelope → CLI JSON → HTTP JSON → 页面文案，页面不另造一套。

### 1.2 分类边界

| 触发 | source / status | 是否外发 |
| --- | --- | --- |
| 角色 off / 缺凭据 / 适配器不完整 | `config` / `disabled` 等 | 否 |
| 401·451 / 429 / 超时 / 非 JSON | `provider` / `auth_failed`·`upstream_error`·`rate_limited`·`timeout`·`invalid_format` | 是（1 次） |
| 路由门禁 / 调用上限 / 取消 | `policy` | 视情形，门禁拦截时否 |
| 上游有效但目标/深度不明确 | `semantic` | 是（1 次） |
| 截断、degraded、依据变化 | `context` | 视情形 |

用户可见文案随之分源（示例为本轮实测字符串）：
- provider：`自动理解服务本次不可用；可手动选择范围后使用日常解释或深入分析…`
- config：`本地自动理解配置不可用或未启用，本次未发起该调用…`
- semantic：`当前表述不足以可靠判断目标；请点名指标或本次列表中的序号…`

### 1.3 修后验收（离线合成 + 真实入口 + 自动浏览器）

`.git-local/wb-phase4i-after-fix-20261108T110921/independent-result.json`：

- 9 类输入 × 服务 / CLI 模块入口 / HTTP POST = **27 例**，全部断言通过；
- 4 类 Chrome 场景（451 / off / semantic_unknown / 合法 READ）实际点击控件；
- 每例测量 `JevStateProvider.invoke` 次数与生成 runtime 尝试数：故障类生成尝试
  恒 0，off/缺配置提供者调用 0，其余受控输入 1；
- 9 张业务表快照前后一致，`draft` 均为 `null`；
- 诊断在返回 JSON 中递归出现 6 条路径（`.triage_diagnostic`、`.intent.triage_diagnostic`、
  `.intent.decision.triage_diagnostic` 及各自 `http_status`），页面 DOM 显示
  “本次状态来源：自动理解服务故障（HTTP 451）· 离线替身”；
- 三类文案互不相同，`fail-closed` 未变。

## 2. I2：手动范围控件

复用既有 `scope` 责任层，不写第二套路由：`assistance.prepare_response(..., scope)`、
`_explicit_resolved`、`scope.resolve_scope`、HTTP `scope` 参数同源。

页面行为：
- `auto` 模式禁用手选，并提示切换显式方式（不静默选择来源）；
- `daily` / `deep` 可选“全部当前事实”或“选择具体事实”，提交真实 `fact_id`；
- refs 空选在客户端直接拦截，不发请求；服务端仍独立校验（空 refs / 未知 / 跨任务
  → `unresolved`，不默认整任务）；
- 切换任务清空旧选择；失败保留本次选择；刷新后默认范围可见；
- 展示服务端返回的 `resolved_scope`（请求/依赖/排除分列）与本次手选的期间、单位；
- 不展示或计算发布资格，不把模型草稿接入正式报告。

### 2.1 修后验收（离线合成）

`.git-local/phase4i-i2-20261108T112507/i2-result.json`：8 个服务用例、3 个 CLI 入口
用例、1 个 HTTP 用例、4 个自动浏览器场景，全部通过，`exit 0`，
`source_hash` 前后一致：

| 用例 | 断言要点 |
| --- | --- |
| daily 单选 | `requested_refs` 恰为所选 1 项；只派发 `deepseek-flash` 1 次；草稿 `reuse_count=0`；落盘 `assignment.resolved_scope` 与响应一致 |
| deep 双选 | 恰 2 项；只派发 `hy4` 1 次；模型输入事实 ⊆ 请求 ∪ 依赖 |
| all 明示 | 请求集合等于当前清单全部对象 |
| refs 空 / 未知 / 跨任务 | `unresolved` + `semantic/scope_unresolved`；外发 0；业务表不变 |
| 同请求复用 | 第二次外发 0，`reused=true`、`reuse_count=1`，列表回读一致 |
| 依据变化 | 生成期间新增修订 → `stale`、`items=[]`，内容不挂载 |
| 浏览器 | 手选 2 项 → POST → 落盘草稿 → 刷新列表可见 → 独立 CLI 回读 `generated`；空选被拦；切换任务清空；失败保留选择 |

本轮另修一个真实显示缺陷：`/api/facts` 的 `period` 是 `{start,end,type}` 对象，
原前端按字符串拼接会渲染成 `[object Object]`。改为 `factPeriodText/factUnitText`
统一格式化（提交身份仍是 `fact_id`），并把该点写成静态回归断言。

## 3. I3：有界真实核验

授权口径：只经 `tools/run_with_key.py --from-vault` 读本机 Windows 凭据后端，
Key 值不进 argv/脚本/日志/仓库；不打印前缀/长度/哈希；不扫描真实 Key。

### 3.1 Jev（上限 7，实际 7）

- **协议探针 1 次**：`model-probe --live` → `status=ok`，input 341 / output 23 tokens，
  账本估计 USD 0.00001432；上一轮（4H）的 HTTP 451 未再出现。
- **受限判断 6 次**（期望在调用前冻结于 `frozen-expectations.json`）：
  单项、第二项、第一+第三项、只保留一项并排除其他、指代不清、越权复核。
  结果：4 条“指向具体对象”的用例全部返回 `needs_clarification`，`target_scope` 为
  `null`；原因是意图候选置信度 0.73 < 未标定的 0.80 门限（provider 分布集中度 0.64
  仅记录，不当正确率）。指代不清按预期澄清；越权复核 `plan.executable=false`。
  结构化命中 **0/4**。
- 硬停止：7 次用满后不再发起 Jev 调用；0.80 阈值未调整，未用 DeepSeek 顶替。

### 3.2 DeepSeek（上限 2，实际 2）

隔离公开样例工作区，`deepseek/direct` + `deepseek-flash`：

1. 第一次：HTTP 200，`finish_reason=length`；completion 4096 全部为 reasoning
   tokens（思考模式开启），上游把输出预算耗尽 → 产品判 `invalid_format`，不采纳。
2. 第二次（关闭思考模式、新隔离任务）：HTTP 200，结构校验通过；
   `no_unsourced_numbers` 判失败（模型在叙述中写了 `2025`/`9`/`1` 等日期数字）
   → `invalid_model_output`，草稿 `items=[]`，未采纳。

两次均在预算门限内、无重试、无跨模型升级；费用 observe 未观测，不估账单。

### 3.3 HY4（上限 2，实际 0）

未发起：既有保护性门禁为 `thinking=disabled` + 输出预算，且项目内两次样本已记录
`json_schema` 叠加思考模式返回空白 content。本轮不解除该门禁、不把“未调用”
写成“已通过”。

### 3.4 一次非计划外发（如实登记）

I2 验收脚本最初用真实子进程跑 CLI，子进程不继承进程内传输替身，导致 1 次请求
携带**运行时随机哨兵**（非用户真实 Key）打到 `api.deepseek.com`，返回 HTTP 401，
未生成、无费用。证据与影响见
`.git-local/phase4i-i2-verify-20261108T1130/INCIDENT-unplanned-401.md`。
修复方式是 CLI 入口改用 runpy + 进程内替身；修复后各轮真实外发 0。

## 4. 测试与身份

- 定向回归（含新增 12 例 I1/I2 与既有 4H 成对用例）：**92 / 0 / 0 / 0 / 30.166s**
  （`var/pytest-4i/i2-directed.xml`）。
- 本轮首次全量（`var/pytest-4i/full/`）：**871 / 1 失败 / 0 错误 / 0 跳过 / 362.927s**。
  失败为真实回归：I1 改动把 off 模式理由改成不含“未成功/不确定”，违反既有
  Phase 4E 契约 → 已恢复如实表述。
- 复跑中另见一处**偶发误判**：`test_real_mode_full_chain...` 用整包 JSON 搜 "600"，
  而新诊断携带的随机十六进制 `request_id` 偶尔含该三位数字。断言改为只扫描
  可能回显原话的文本字段（排除 id/hash/version 类键），业务约束未放宽。
- 最终全量：见 §6。

## 5. 未验证项（不得写成已完成）

语义支持、人工复核、正式纳入均为 0 / not_verified / pending；0.80 阈值未标定；
Jev 受限判断的真实结构化命中 0/4；HY4 真实通道未在本轮调用；UI 在途取消未实现；
F-02（预算迁移锁子进程并发竞态）根因仍 UNVERIFIED；平台、赛事语料、录片未推进。

## 6. 最终冻结

- 最终全量：**871 / 0 失败 / 0 错误 / 0 跳过 / 346.933s / exit 0**
  （`var/pytest-4i/full2/junit-phase4i-full-final.xml`，全新 `--basetemp`）。
  本轮首次全量（871 / 1 失败）与中途偶发误判均原样留档在 `var/pytest-4i/full/`、
  `var/pytest-4i/i2-directed2.xml`，不与最终通过数相加。
- `source_hash=e3e065b06d5bf27656a6f5b3394fbc96438fb5488b14bd98e22969ec9d8b5e27`
  （运行前后一致）。
- `build_manifest.json` 已用 `python -m finrisk.cli manifest` 重建：
  `manifest.source_hash == probe()`，`docs_hash=51750ef3e765f75fb5ef6a2595527dd2a952f201ae8b30bd34abed780caced20`，
  默认 `model_runtime_mode=off`、`real_call_verified=false`（真实调用属人工授权测试，
  不因此把默认运行态改成 real）。
- 本轮真实外发合计 9 次：Jev 7（1 探针 + 6 判断）、DeepSeek 2；HY4 0；
  自动重试 0、跨模型升级 0；另有 1 次非计划 401 已单列（§3.4），不计入能力证据。

## 7. 变更文件

```
src/finrisk/triage.py                 新增：诊断构造与来源常量
src/finrisk/modeladapter.py           ModelResult/ModelCallRecord 增 http_status；
                                      test_double 逐条留痕
src/finrisk/providers.py              HTTPError.code / 成功响应状态写入
src/finrisk/intent.py                 IntentDecision.triage_diagnostic；_unknown 带诊断
src/finrisk/actions.py                decide_intent 返回同一诊断
src/finrisk/assistance.py             分源文案、scope 校验、诊断透传
src/finrisk/web/static/index.html     N5 范围控件
src/finrisk/web/static/app.js         范围选择/提交/展示；期间与单位格式化
src/finrisk/web/static/app.css        范围控件样式
tests/integration/test_phase4i_triage_and_scope.py   新增 12 例离线正反例
tests/integration/test_phase4e_intent_entry.py       收窄“原话数字”断言的扫描范围
```

## 8. 勘误（Phase 4J · J0 追加，不改写上文原文）

本节由 Codex 独立复验（`.git-local/review-phase4i-20261108/REVIEW.md`）触发，
逐条经源码与原始回执复核后追加。上文相关段落保留原样，仅在此纠正归属与口径。

**勘误 1：I3 那四条范围用例走的不是当前产品入口。**
`run_i3_jev.py` 调 `run_with_key --entry intent-decide` → `cli._intent_decide`
→ `actions.decide_intent(...)` 未传 `include_depth` / `registry`，默认
`include_depth=False`、`registry=None`，因此根本不构造 `referable_registry`，
`build_jev_questions` 也不会生成任何 `q_target_*`（目标选择）问题。
原始回执的 `scope_registry=[]`、`scope_registry_hash=""`、`target_scope={}`
与源码行为一致。**没有把「第一项、第二项分别是什么」交给模型，就不能用
这四次结果评价产品的对象识别能力。**

**勘误 2：不能把四条失败记成「结构化命中 0/4」，也不能只归因阈值。**
上文 §3.1「结构化命中 0/4」与「原因是 0.73 < 0.80」证据不足：
- 目标选择问题从未发出，分母本身不成立；
- 回执里还有 `q_needs_clarification` 的语义结果，不能只保留阈值一个原因；
- 0.73 是意图候选置信度，不是对象选择准确率；
- 这四条真实调用**继续保留**，作为「legacy 入口在无清单条件下的行为记录」，
  不删除、不洗成通过，但**不计入产品目标质量分母**。

**勘误 3：DeepSeek 第二次被拦的实际文本不是 `2025/9/1`。**
上文 §3.2 第 2 条与 §4 的描述不准确。原始拒绝输出里的表达是
`2025年同期`、`1-9月`、`2026年第三季度（7-9月）`；而完整写法 `2025/9/1`
现有正则本来就会当元数据放行。即真实问题是**期间表达覆盖不足**，
不是「日期被逐个拆错」。

**勘误 4：I3 样例的业务链深度。**
`i3-jev.db` / `i3-daily*.db` 的事实由 `tests/fixtures` 直接创建，
`calculations=0`。这是「给定事实条件下的调用验证」，**不是** PDF 抽取 →
T3 确定性计算 → 产品编排的完整 F1–F7 链路，不能据此声称业务链已通。

**勘误 5：进程形态与分母不得混算。**
- I2 修复后的 CLI 验收用 `runpy` 在**同进程**执行，不是带独立运输替身的
  真实 CLI 子进程；二者证据分开登记。
- 历史全量 871（本报告 §6）、Codex 独立回归 74（其 `pytest.xml`）、
  I1 的 27 例入口 + 4 例浏览器，是四次不同运行的产物，**不相加**。

**勘误 6：期间元数据校验存在双向缺陷（新发现，见 Phase 4J J2）。**
现行 `numrefs._DATE` 命中即整体排除在业务数字扫描之外，既不认
`2025年同期` / `1-9月` / `2026年第三季度（7-9月）`（误拦），
又对 `2099年9月30日`、日历非法的 `2099年99月99日` 一律放行（漏拦）。
该缺陷位于**解释草稿校验层**，正式发布仍受原有人工门禁约束；
已登记为 Phase 4J 的 J2 责任层任务，不在本报告范围内声称已修。

**未改动项**：§6 的 871/0/0/0、`source_hash`、`manifest` 命中关系均为
该次运行的真实记录，本次勘误不改变这些数字的历史含义。
