# Phase 4C · 三模型分工与成本门禁（2026-11-07）

> **本轮用户约束（11:39）**：Codex 生成的 `WORKBUDDY_THREE_MODEL_PROMPT_2026-11-07.md` 是**交给 WorkBuddy 执行的任务书**，不是让 WorkBuddy 给它写校准报告；要继续执行，并结合 Codex 建议、HY4 与自身判断把三者结合好。**核心矛盾：HY4 单价高，后期大量调试、提问、测试承担不起，必须先把分工按成本定死。**
> **本轮定位**：按任务书继续推进的**第一刀**——先把成本门禁做成服务端代码并接进真实入口，再谈三套 provider 适配器。理由：一旦 Key 到位，先有刹车才不会一脚踩出不可控账单。
> **诚实边界**：本轮全部为离线实现与离线验证，真实 provider 调用 **0 次**、费用 **0**；`PROVIDER_MAPPINGS` 仍为空，`model_runtime_mode=off`。

---

## 1. 先把账算清楚（官方价目，2026-11-07 独立核实）

来源：`var/threemodel/official-docs-verification.json`，腾讯云《混元调用指南》/《模型价格》（更新 2026-11-05）、DeepSeek《模型 & 价格》、TypeSafe《Models》。**价目以实际调用时官方页为准，本文只用于预算量级估算。**

| 模型 / 参数 | 输入（每百万 token） | 输出（每百万 token） | 缓存命中输入 | 币种 |
|---|---|---|---|---|
| HY4 `hy4` 目录价 | 6 | 18 | 0.3 | CNY |
| HY4 五折（至 2026-12-31 23:59:59） | 3 | 9 | 0.3 | CNY |
| DeepSeek `deepseek/deepseek-flash` 空闲 | 1 | 4 | 0.02 | CNY |
| DeepSeek 高峰（工作日 9–12、14–18） | 2 | 8 | 0.04 | CNY |
| Jev `jev-1.14.0` | 0.042 | **免费** | — | USD |

**单次 N5 解释的量级估算**（假设输入 4000 token、输出 800 token；未实测、不保证命中缓存）：

| 路径 | 单次 | 1000 次在线解释 |
|---|---|---|
| DeepSeek 空闲 | ≈ 0.0072 元 | ≈ 7.2 元 |
| DeepSeek 高峰 | ≈ 0.0144 元 | ≈ 14.4 元 |
| HY4 五折 | ≈ 0.0192 元 | ≈ 19.2 元 |
| HY4 恢复目录价 | ≈ 0.0384 元 | ≈ 38.4 元 |
| Jev 一次打包 4 个判断（输入约 2000 token） | ≈ $0.000084（输出免费） | 约合人民币分位；汇率仅为量级说明，**不用于结算** |

**结论：单价差只有 2.7–5.3 倍，真正烧钱的是乘数。** 如果每次请求串联三个模型、每轮 prompt 微调都重跑评测集、复杂任务还直接升级 HY4，调用次数会放大 20–60 倍：1000 次任务 × 20 ≈ 2 万次 HY4，五折约 384 元、恢复原价约 768 元，且每改一次提示词就重来一遍。所以成本控制的主战场是**「HY4 是否出现在在线路径和每一轮调试里」**，而不是把提示词写短一点。

---

## 2. 三角色分工（相对 Codex 任务书收紧了 6 处）

| # | Codex 任务书 §三/§五 | 本轮收紧 | 理由 |
|---|---|---|---|
| 1 | `balanced` 允许把复杂解释升级到 HY4，也允许复杂任务直接走 HY4 | **所有在线策略 HY4 调用数 = 0**；复杂度信号只观测、写入 `gates`，不升级 | 在线路径一旦开口，调试期每次都会撞上 |
| 2 | `hy4_baseline` 是可配置的对照策略之一 | 只在**离线评测**用途、且同时满足 6 道门才放行；硬上限 20 次 + 独立预算 | 对照实验容易批量跑，必须独立封顶 |
| 3 | 「不要为每条确定性单测调用付费模型」 | **所有非生产用途**（test / regression / browser_drill / health / config_read）在 `real` 模式一律拒绝；`development` 策略同样拒绝 | 用户明确说后期大量调试、提问、测试 |
| 4 | Jev 分别做意图、候选筛选、生成后断言判断 | 同一 `state` 的多个判断**打包进一次** Jev 请求（官方：state 只 ingest 一次、questions 并行、输出免费） | 按问题逐个调用是纯浪费 |
| 5 | 「出现可修复语义疑点时可升级 HY4」 | 证据不足 / 引用失效 / 计算 blocked / 错主体期间 → **回取证、质检或澄清**，不升级模型补造答案 | 任务书 §三 C 已有此要求，本轮把它做成代码门禁而非提示词 |
| 6 | 按 provider 记录预算 | 按**角色 + 币种**独立设限（Jev USD、DeepSeek/HY4 CNY），**不无单位相加**；HY4 单独极小 cap | 汇率未确认时相加会得出假预算 |

### 分工矩阵

| 场景 | 角色 | 是否外发 | 说明 |
|---|---|---|---|
| 普通页面操作、确定性计算、导出/发布门禁 | `NONE` | 否 | 代码处理，不调用模型 |
| 意图判断、混合子任务、候选适用性、断言支持度 | `JEV` | 仅产品入口 `real` | 一次请求打包多问题；`confidence` 是分布集中度，**不等于正确率**，阈值按风险与自有开发集校准 |
| 证据齐备的日常 N5 解释草稿 | `DEEPSEEK` | 仅产品入口 `real` | 默认生成角色；固定前缀可命中缓存、优先空闲时段、限 `max_output_tokens` |
| 证据不足 / 引用失效 / 计算被阻断 / 主体期间错 | `NONE` | 否 | `evidence_rework`，回取证/质检/澄清 |
| 测试 / 回归 / 浏览器演练 / 健康刷新 / 配置读取 | `NONE` | 否 | `real` 一律拒绝，调试期零成本 |
| 草稿幂等复用命中 | `NONE` | 否 | 不重复付费，也不伪造「本次真实调用成功」 |
| 有界离线对照基准 | `HY4` | 仅 6 道门全开 | 同一份原始依据 + 明确问题；分歧按断言展示，不按「HY4 说了算」定真值 |

**一个 Agent 不变**：三者共用同一套事实、计算、证据快照、输出契约与复核门禁；不建三个自治 Agent，不要求每题串行经过三个模型，不把模型间一致升级为事实支持或人工接受。

---

## 3. 策略与门禁（实现位置）

| 策略 | 在线 HY4 | 真实调用 | 用途 |
|---|---|---|---|
| `economy`（默认） | 0 | 仅产品入口 | 日常 |
| `balanced` | 0 | 仅产品入口 | 允许更多 Jev 判断问题，仍不碰 HY4 |
| `hy4_baseline` | 仅离线评测、≤20 次 | 需 6 道门全开 | 受控对照 |
| `development` | 0 | **全部拒绝** | 开发/调试/回归 |

`decide_route()` 的判定顺序即责任层：① 非生产用途 / 全局开关 / development → 拒绝；② 复用命中 → `NONE`；③ 证据不合格 → 返工，不升级；④ 纯判断 → `JEV` 打包；⑤ HY4 六道门（策略、显式声明、离线用途、预算已确认、未超独立上限、配置层开关）；⑥ 默认 `DEEPSEEK`。

**它不是提示词提醒，也不是独立模块**：`explain.generate_draft()` 在构造适配器与 `ModelRequest` **之前**调用它；`preflight` 未通过时本来就不会外发、无需重复拦截，`preflight` 齐全（真要花钱）时由成本门禁把关。决策写入草稿 `route` 字段并在 `draft_view()` 显示「成本/资格门禁拦截（未发起模型调用、费用 0）」。CLI / HTTP / 页面共用该路径，任何包装层都绕不过。

**默认配置 `provider="hy4/tokenhub"` 是已提交路线标识**；因此一个 preflight 齐全但未显式切换到 DeepSeek 的真实配置会被门禁拦下——这是设计而非故障：想启用在线生成，必须显式换角色配置并确认预算。

同时补上 Phase 4B 唯一残留：`record_review()` 现在在**服务端**校验 `decision` 枚举（`accept/question/reject`）。此前只有 CLI 的 argparse `choices`，HTTP `/api/explain/review` 会直接透传任意字符串。

---

## 4. 配置模板（只给环境变量名，不贴密钥）

`routing.ROLE_CONFIG_TEMPLATE` 与 `build_role_config()` 提供三角色配置模板，字段来自已核实官方文档；**默认 `mode=off`、`provider_contract_verified=False`、`cost_budget=0`**，不隐式外发。它们是配置，不是请求/响应映射，`PROVIDER_MAPPINGS` 仍为空。

| 变量 | 作用 | 默认 |
|---|---|---|
| `FINRISK_ROUTE_STRATEGY` | 策略名（未知值 → `development`，fail-closed） | `economy` |
| `FINRISK_ROUTE_ALLOW_REAL` | 真实调用总开关 | `1` |
| `FINRISK_ROUTE_HY4_ENABLED` | 仅在 `hy4_baseline` 下才生效的显式开关 | 关 |
| `FINRISK_ROUTE_HY4_MAX_CALLS` | 离线对照硬上限 | `20` |
| `FINRISK_ROUTE_HY4_BUDGET_CNY` | HY4 预算；`0` = 未确认 → 不允许调用 | `0` |
| `FINRISK_ROUTE_DEEPSEEK_MAX_CALLS` / `_BUDGET_CNY` | 日常生成上限 / 预算 | `200` / `0` |
| `FINRISK_ROUTE_JEV_BUDGET_USD` | Jev 美元预算（与人民币不相加） | `0` |
| 凭据**名** | `TYPESAFE_API_KEY`、`FINRISK_TOKENHUB_API_KEY`、`DEEPSEEK_API_KEY` | 只存名字 |

同一 TokenHub 站点可能用一个 Key 访问 HY4 与 DeepSeek 原厂直供模型，但**必须逐型号确认开通范围**；已有 HY4/TokenHub 权限不能推断 DeepSeek / Jev 已开通。不同渠道的 `model` 参数必须逐字符写进配置与账本：`deepseek-v4-pro` 在官方直连是空闲 4.5/13.5、高峰 9/27，而 TokenHub 无 `deepseek/` 前缀的同名参数是 12/24。

---

## 5. 验证与证据（全部离线）

| 项 | 结果 | 证据 |
|---|---|---|
| 新增测试首跑 | **5 failed**（均为测试断言/场景缺陷，首跑原样留档） | `var/threemodel/pytest-4c-first-run.txt` |
| 修复后定向 | **37 passed / exit 0** | `var/threemodel/pytest-4c-after-fix.txt` |
| 全量回归 | 见 `var/threemodel/pytest-4c-full-suite.txt`（文档定稿后回填） | 同上 |
| 官方资料核实 | 7 个入口已核实 / 8 个未打开 | `var/threemodel/official-docs-verification.json` |
| 原文完整性 | 固定块 1–11、7 节、sha256 一致 | `var/threemodel/prompt-integrity.json` |

首跑 5 例失败的责任层**都在测试侧**，产品行为正确：① 放行时 `gates` 是「已满足的门禁清单」而非空；② 关掉 `explicit_hy4` 且 provider 为 DeepSeek 时系统本就不请求 HY4，不该期待被拦；③ 环境变量**名**含 `API_KEY` 字样合规，禁止的是密钥**值**。

关键正反例：默认在线策略零 HY4、默认已提交 HY4 路线在 `real` 下被拦、5 类非生产用途不外发、`development` 拒绝、off/stub 不受影响、证据不合格返工、复用命中不调用、复杂度只观测、HY4 六道门缺一即拒、策略名不能绕过配置层开关、Jev 4 个判断打包成 1 次请求、角色币种隔离、未知策略 fail-closed、配置模板 off/无预算/无密钥值；集成层验证 **preflight 齐全的真实入口在构造适配器前被拦**（`call=None`、`items=[]`、账本文件未生成）、HTTP 式非法 decision 被服务端拒绝、合法 decision 仍可记录。

---

## 6. 状态区分与停止点

**已实现并离线实测**：三角色/四策略/六道门 `routing.py`、真实入口成本门禁、角色配置模板、`decision` 枚举服务端校验、37 例正反例与故障注入、全量回归（见上）。

**未做 / 未验证**：三套 provider 的真实请求编码与响应解析、`PROVIDER_MAPPINGS` 注册、真实鉴权与真实生成、模型语义评测与人工独立验收、`BudgetLedger` 跨进程并发写与原子预占、细粒度失效闭包、HTTP 锁与取消可达性、草稿接入正式导出。真实调用数 **0**、费用 **0**。

**阻塞点（较 4A/4B 已收窄）**：官方协议文档已核实；仍缺 ① 本机凭据的安全来源（只需环境变量名）；② 消费预算边界与真实调用授权、调用数上限；③ 账号实际开通范围（HY4 ≠ DeepSeek/Jev 已开通）；④ HY4 结构化输出的官方文档依据；⑤ 真实模型语义表现与人工独立验收。

**下一步**：在预算与凭据明确前，可继续做不依赖 Key 的三套适配器 + 离线 HTTP 替身验证（永久 `test_double`）、路由记录接入调用日志、评测集与留出集。真实小批联调只在上述条件明确后按 `development → economy` 逐档放开，且始终走同一 `BudgetLedger`。

---

`build_manifest.json` 在源码与 docs 定稿后重生成；本文**不写死 `docs_hash`**，避免报告自身改变哈希造成自指追逐。
