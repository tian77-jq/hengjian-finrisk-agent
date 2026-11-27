# Phase 4D · 派发边界、三协议适配器与预算预占（2026-11-07）

## 0. 范围与来源

用户 2026-11-07 提供 Codex 复核结论与 Phase 4D 任务书：Phase 4C 的路由是
「判定与拦截」，不是「执行路由的派发层」；缺 Key 只阻止真实网络调用，
不阻止适配器、派发、预算与离线验证。本轮全部离线完成，**真实 provider
调用数 0、费用 0、`model_runtime_mode=off`**。

对应《Agent开发经》教训：「约束写进了状态，但实际执行没有采用」——
本轮把「路由决定 → 最终配置 → 实际适配器 → 调用回执」整条链逐环验证。

## 1. 修复前反例（`var/phase4d/gap-probe-before.json`，3/3 复现）

| 缺口 | 修复前现象 | 责任层 |
|---|---|---|
| gap1 role=NONE 仍外发 | 路由决定 `role=none`（证据返工），派发路径仍调用适配器 **1 次** | `generate_draft()` 只拦 `blocks_real_call`，未为 NONE 分支结束派发 |
| gap2 身份矛盾仍外发 | provider 标签 `deepseek/tokenhub`、`model_id=hy4`，路由判 DeepSeek 后照常派发 **1 次** | 身份只看 provider 前缀；provider 与 model 互相矛盾无人拒绝 |
| gap3 金额预算不进执行点 | 预算 0.001，5 次调用全部放行、账面支出恒为 0 | 无费用字段只记「费用未知」计数，不约束继续调用；无预占 |

修复后 `gap-probe-after.json` **3/3 关闭**（两轮证据另起文件名）。

## 2. 路由 → 派发边界（`routing.py` + `explain.py`）

- **NONE 分支**：`role=NONE` 且放行 = 「本次不调用模型」。证据返工 → 草稿
  `failed/evidence_rework`，零外发；声明复用 → 只走幂等复用查找，找不到身份
  一致的草稿就 `failed/reuse_declared_but_not_found`，**不得改调模型**。
- **身份核对**：`identity_conflict()` 同时推断 provider 与 model_id——两者
  指向不同角色（标签 DeepSeek、model 是 hy4）直接拒绝；配置唯一指向某角色
  而路由决定为另一角色也拒绝。拦截发生在适配器构造**之前**。
- **派发配置解析**：`resolve_dispatch_config()` 把 `decision.role` 解析为
  实际配置：核对协议映射（`providers.ROLE_PROTOCOL`）、写入角色与币种；
  **注入 runtime 同样要走这一步**（本轮集成测试首跑就抓到注入路径绕过
  协议核对的洞，已修：解析移到 runtime 分支之前）。
- **live_evaluation**：新增受控真实小批评测用途。预算确认必须来自服务端
  env（`FINRISK_ROUTE_LIVE_EVAL`），调用方声明无效；HY4 走既有四门
  （离线评测或受控评测均可），DeepSeek 默认。经济档与 HY4 在线默认禁用不变。
- 普通页面、确定性计算、健康刷新、测试收集仍然零网络
  （`NON_PRODUCTION_PURPOSES` 在 real 模式一律拒绝）。

## 3. 三套 provider 协议适配器（`providers.py`，新模块）

| 协议 | 适配器 | 关键约束 |
|---|---|---|
| `tokenhub-hy4-json-v1` | `TokenHubJsonSchemaProvider` | `response_format: json_schema` 携带**本项目完整输出契约**（不是工具入参 schema）；空白 content / `finish_reason≠stop` 一律 `invalid_format` |
| `deepseek-flash-json-v1` | `DeepSeekJsonProvider` | `response_format: json_object`；官方警告「即使 `finish_reason=stop` 也可能空白」→ 空白判失败不判成功 |
| `jev-state-v1` | `JevStateProvider` | `state + questions → answers`，不套用 messages/content；同 state 多问题打包一次；缺答案/概率越界/非有限值 → unresolved，不默认补可靠判断；Noul 不虚构 confidence |

通用规则：响应 `model` 字段与配置 `model_id` 不一致 → `invalid_format`；
HTTP 401/403 → `auth_failed`、429 → `rate_limited`、超时 → `timeout`；
`request_mapping_version` 未注册 → `UnconfiguredProvider`（不猜测格式）。
适配器构造仍要求 `provider_contract_verified=True`——该标志是**用户确认**
（账号开通范围、协议接受），首次真实调用成功前不默认放开。

官方依据：TokenHub 混元调用指南（2026-11-04 更新，本轮亲自核实基础协议：
endpoint / Bearer / `model=hy4`；结构化输出一节按页面更新后内容编码，
**本项目完整 schema 兼容性仍需真实联调确认**）、DeepSeek API docs
（JSON Output 警告原文）、TypeSafe Jev docs（`jev-1.14.0`、confidence 语义）。

离线协议测试：注入 opener / 捕获请求体，验证编码（model、response_format、
完整 schema、Authorization Bearer）、解码（content/finish_reason/usage）、
错误分类与故障注入（空白、截断 JSON、缺字段、身份冒名、鉴权/限流/上游错）。

## 4. 预算：从「事后记账」到「事前预占 + 对账」（`BudgetLedger` v2）

- **文件锁**：`O_CREAT|O_EXCL` 独占锁；预占判定与落盘在锁内原子完成，
  覆盖「两个 CLI 进程竞争最后一份额度」（真实子进程测试验证：恰好一个成功）；
  锁超时与陈旧锁 fail-closed，绝不无锁继续。
- **事前预占**：派发前按已核实价目保守估计本次成本（输入按字符数高估、
  输出按 `max_output_tokens`；HY4 按**目录价**预留，不低估）并原子写入
  预占；估计本身超剩余预算 → 派发前拦截。
- **对账**：`unavailable`/`disabled` 未发出请求 → 全额释放；超时/上游错误
  等未知结局 → **保留预占不退回**，不能退了再无限重发；`ok` → 入账。
- **费用三层分开**：provider 账单（`spent_by_currency`）≠ 价目估计
  （`estimated_spent_by_currency`，如实标 estimate）≠ 在途预占；无账单时
  按 usage token × 已核实价目估计；连 usage 都没有时预占转保守支出并记
  `cost_unobserved`。**不再出现「费用未知所以预算永远不减」**。
- **币种/角色分账**：`by_role` 与分币种桶分开累计（Jev 美元与
  DeepSeek/HY4 人民币不相加；跨币种聚合取数直接报错）。
- **配置校验**：拒绝 NaN / 无穷 / 负预算 / 非法上限（`ModelConfig.
  numeric_problems()` + preflight + 账本 `check` 三层）；账本损坏仍
  fail-closed 不静默重置；v1 账本自动按 CNY 迁移到 v2。
- 角色预算经 `resolve_dispatch_config` 写入实际派发配置，进入 Runtime，
  不只存在于 `RoleBudget` 模板。

## 5. 最小协同路径接入（产品入口）

- **Jev**：`intent.JevIntentDecider` 实现 `IntentDecider` 契约——每次判断先过
  路由门禁与预算账本；门禁不放行/适配器未就绪 → `unknown=True` 的诚实判断，
  绝不回退关键词猜测。`advisory` 结构性 True、`plan_operations().executable`
  恒 False；`current_decider()` 在 `FINRISK_INTENT_LAYER` 开启时返回它。
- **DeepSeek**：日常 N5 草稿走既有资格筛选、schema 校验、数值/引用/口径
  检查与复核重核（4B 行为全部保留）。
- **HY4**：仅显式有界评测（离线评测或受控评测），默认不进入日常调用。
- **页面**：`draft_view` 现在区分「未配置 / 门禁拦截 / 身份冲突 / 预算拦截 /
  证据返工 / 调用失败 / 测试替身 / 真实草稿 / 复用历史产物」，前端直接渲染
  `display_kind`，无需改页面代码。CLI 与 HTTP 共用 `generate_draft` 派发。
- 未实现（如实列出）：Jev 的资料筛选与断言检查接入、正式模型报告导出路径。

## 6. 验证证据（全部离线，`var/phase4d/`）

| 项 | 结果 | 证据 |
|---|---|---|
| 修复前反例 | 3/3 复现（外发 1/1/5 次，金额约束从未生效） | `gap-probe-before.json/txt` |
| 修复后对照 | 3/3 关闭 | `gap-probe-after.json/txt` |
| 4D 新测试 | **53 passed / exit 0**（unit 40 + integration 13） | `pytest-unit-first.txt`（首跑 11 failed，测试侧根因）、`pytest-4d-after-fix.txt` |
| 受影响既有回归 | 150 passed（4B/4C/解释链路） | 会话记录，basetemp-reg2 |
| 全量回归 | 见 §7（后台运行，完成后补记） | `pytest-full-suite.txt` |
| 跨进程预占 | 两个真实子进程竞争唯一额度，恰好一个成功 | `test_cross_process_reservation_race` |

首跑定位（责任层，全部测试侧或新建代码侧，不改既有产品行为）：
`replace` 未导入（路由模块）、测试替身返回 ModelResult 实例被二次解包、
测试配置缺 `auth_header`（preflight 正确拒绝）、替身数据缺归一化 `status`
字段、`_req` 固定 100 tokens 使估计低于预算、注入 runtime 绕过协议核对
（**这是产品侧真漏洞**，已修）。首跑原始输出已留档。

## 7. 全量回归与构建清单

- **最终全量：644 passed / 380.99s / exit 0**（`pytest-full-suite-final.txt`）；591 + 53 = 644。
- collect 644 = unit 302 / case 44 / integration 187 / property 5 / regression 67 / cli 39。
- 受影响既有回归 **131 passed / exit 0**（`pytest-affected-4d.txt`，账本 v2 + 派发边界改动后）。
- **一次环境干扰如实留档**：全量首跑 `pytest-full-suite.txt` **40 failed / exit=1**——
  环境层批量删除保护拦截锁文件的 `unlink`（pytest 收尾回收临时目录时触发），
  无一例是产品逻辑失败；由此把账本锁从「锁文件 + unlink」改为「账本文件自身
  超 EOF 偏移区域锁」（顺带消除陈旧锁问题）。该次运行**不作通过口径**，
  也不与 644 相加。
- `build_manifest.json` 重生成，`probe()==manifest` 全字段一致（本轮起锁行为
  也由 `test_phase4b_contract` 故障注入复验）。

## 8. 状态区分与停止点

- **真实 provider 调用数 0、费用 0、`model_runtime_mode=off`**。三适配器
  已按官方文档编码并通过离线协议测试，但 **`provider_contract_verified`
  仍默认 False**（= 用户确认账号开通范围 + 协议接受；首次真实调用成功前
  不放开），`PROVIDER_MAPPINGS` 通用模板注册表仍空（三协议走
  `PROTOCOL_ADAPTERS`）。
- 启用真实调用的完整清单：① 设 `FINRISK_MODEL_*` 环境变量（mode=real、
  endpoint、model_id、`credential_env`=**环境变量名**、CONTRACT_VERIFIED=1、
  cost_budget>0、max_calls）；② 确认账号开通范围（HY4 ≠ DeepSeek/Jev）；
  ③ 真实小批评测用 `FINRISK_ROUTE_LIVE_EVAL=1` + 明确预算；④ 首次调用后
  按真实响应校正 Jev 答案字段映射与 HY4 schema 兼容性。
- 未验证 / 未做：真实网络调用与语义表现、Jev 字段精确映射（宽容解析，
  联调后校正）、账本锁在 NFS 等网络盘上的语义（本机本地盘验证）、草稿接入
  正式导出、极智平台 / MCP、正式录片与一键打包。
- 本轮停止点：**三适配器、受控派发、累计预算与产品入口准备已完成**；
  仅真实调用及模型质量验证因 Key / 预算待定而暂停——不再把「适配器尚未
  编写」归因于用户尚未提供 Key。
